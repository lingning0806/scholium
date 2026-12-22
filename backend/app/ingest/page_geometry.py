"""Lightweight read-only PDF horizontal rule detector (vector drawings + raster projection).

Uses only PyMuPDF and the Python standard library; does not mutate pages.json or any
page integrity digest.
"""
from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from threading import Lock

import pymupdf as fitz

logger = logging.getLogger(__name__)

_DARK_THR = 170
_DARK_TRANS = bytes(1 if i < _DARK_THR else 0 for i in range(256))
_DARK_NEEDLE = b"\x01\x01\x01\x01\x01\x01"
_RULE_CACHE_MAX = 512
_RULE_CACHE_LOCK = Lock()
_RULE_CACHE: OrderedDict[tuple[str, int, int, int], tuple[tuple[float, float, float], ...]] = OrderedDict()


def _detect_page_rules(doc: fitz.Document, page_num: int) -> tuple[tuple[float, float, float], ...]:
    if not doc.is_pdf or page_num < 1 or page_num > doc.page_count:
        return ()
    page = doc.load_page(page_num - 1)
    rect = page.rect
    w, h = float(rect.width), float(rect.height)
    if w <= 0 or h <= 0:
        return ()
    # Path A: vector thin horizontal lines / rectangles
    rules = _detect_vector_rules(page, w, h)
    if rules:
        return tuple(rules)
    # Path B: rasterized grayscale projection (only when page carries embedded images)
    if page.get_images(full=False):
        return tuple(_detect_raster_rules(page))
    return ()


def _cache_get(key: tuple[str, int, int, int]) -> tuple[tuple[float, float, float], ...] | None:
    with _RULE_CACHE_LOCK:
        hit = _RULE_CACHE.get(key)
        if hit is not None:
            _RULE_CACHE.move_to_end(key)
        return hit


def _cache_put(key: tuple[str, int, int, int], value: tuple[tuple[float, float, float], ...]) -> None:
    with _RULE_CACHE_LOCK:
        _RULE_CACHE[key] = value
        _RULE_CACHE.move_to_end(key)
        while len(_RULE_CACHE) > _RULE_CACHE_MAX:
            _RULE_CACHE.popitem(last=False)


def _detect_rules_cached(
    path_str: str,
    mtime_ns: int,
    size_bytes: int,
    page_num: int,
) -> tuple[tuple[float, float, float], ...]:
    key = (path_str, mtime_ns, size_bytes, page_num)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    try:
        doc = fitz.open(path_str)
    except Exception as exc:
        logger.debug("page_geometry failed to open %s: %s", path_str, exc)
        return ()
    try:
        result = _detect_page_rules(doc, page_num)
        _cache_put(key, result)
        return result
    except Exception as exc:
        logger.debug("page_geometry failed on %s p.%d: %s", path_str, page_num, exc)
        return ()
    finally:
        doc.close()


def _merge_rule_segments(
    segs: list[tuple[float, float, float]],
    y_tol: float = 0.008,
) -> list[tuple[float, float, float]]:
    if not segs:
        return []
    ordered = sorted(segs, key=lambda r: (r[0], r[1]))
    merged: list[tuple[float, float, float]] = [ordered[0]]
    for y_mid, x0, x1 in ordered[1:]:
        py, px0, px1 = merged[-1]
        if abs(y_mid - py) <= y_tol and x0 <= px1 + 0.015 and px0 <= x1 + 0.015:
            merged[-1] = ((py + y_mid) / 2.0, min(px0, x0), max(px1, x1))
        else:
            merged.append((y_mid, x0, x1))
    merged.sort(key=lambda r: r[0])
    return merged


def _detect_vector_rules(page: fitz.Page, w: float, h: float) -> list[tuple[float, float, float]]:
    min_width = w * 0.06
    out: list[tuple[float, float, float]] = []
    for d in page.get_drawings():
        r = d.get("rect")
        if r is not None:
            rw = float(r.width)
            rh = float(r.height)
            ym = (float(r.y0) + float(r.y1)) / 2.0 / h
            if rw >= min_width and rh <= 4.0 and 0.10 <= ym <= 0.88:
                out.append((round(ym, 4), round(max(0.0, float(r.x0) / w), 4), round(min(1.0, float(r.x1) / w), 4)))
                continue
        for item in d.get("items") or ():
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) <= 2.0 and abs(p2.x - p1.x) >= min_width:
                    ym = ((p1.y + p2.y) / 2.0) / h
                    if 0.10 <= ym <= 0.88:
                        out.append(
                            (
                                round(ym, 4),
                                round(max(0.0, min(p1.x, p2.x) / w), 4),
                                round(min(1.0, max(p1.x, p2.x) / w), 4),
                            )
                        )
    return _merge_rule_segments(out)


def _detect_raster_rules(page: fitz.Page) -> list[tuple[float, float, float]]:
    """Detect thin dark horizontal divider lines on scanned pages via 72-DPI grayscale projection."""
    pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY, alpha=False)
    w, h = pix.width, pix.height
    if w < 100 or h < 100:
        return []
    samples = pix.samples  # bytes-like, length w * h (stride == w for grayscale alpha=False)
    stride = pix.stride
    y_start = int(h * 0.12)
    y_end = int(h * 0.88)
    x_start = int(w * 0.05)
    x_end = int(w * 0.95)
    min_run = max(24, int(w * 0.07))

    # 1. Collect per-row dark horizontal runs allowing 1px anti-aliasing gap
    row_hits: list[tuple[int, int, int]] = []  # (y, x0, x1)
    for y in range(y_start, y_end):
        row_off = y * stride
        seg = samples[row_off + x_start : row_off + x_end].translate(_DARK_TRANS)
        # Fast C-level reject: skip rows without a >=6px dark run or enough dark pixels
        if _DARK_NEEDLE not in seg or seg.count(1) < min_run:
            continue
        run_start = -1
        last_dark = -1
        gap = 0
        for idx, val in enumerate(seg):
            if val:
                if run_start == -1:
                    run_start = idx
                last_dark = idx
                gap = 0
            elif run_start != -1:
                gap += 1
                if gap > 1:
                    if last_dark - run_start + 1 >= min_run:
                        row_hits.append((y, x_start + run_start, x_start + last_dark))
                    run_start = -1
                    last_dark = -1
                    gap = 0
        if run_start != -1 and last_dark - run_start + 1 >= min_run:
            row_hits.append((y, x_start + run_start, x_start + last_dark))

    if not row_hits:
        return []

    # 2. Cluster vertically adjacent runs of similar horizontal span into candidate bands
    bands: list[list[tuple[int, int, int]]] = []
    for y, x0, x1 in row_hits:
        placed = False
        for band in bands:
            ly, lx0, lx1 = band[-1]
            if y - ly <= 2 and min(x1, lx1) - max(x0, lx0) >= min_run * 0.6:
                band.append((y, x0, x1))
                placed = True
                break
        if not placed:
            bands.append([(y, x0, x1)])

    # 3. Thickness (1..5px) + above/below whitespace guard (<3% dark density)
    rules: list[tuple[float, float, float]] = []
    for band in bands:
        y0 = min(item[0] for item in band)
        y1 = max(item[0] for item in band)
        thickness = y1 - y0 + 1
        if thickness > 5:
            continue
        x0 = min(item[1] for item in band)
        x1 = max(item[2] for item in band)
        span_w = x1 - x0 + 1
        if span_w < min_run:
            continue

        # Check vertical whitespace 3..8px above and below the line segment
        above_y0 = max(0, y0 - 8)
        above_y1 = max(0, y0 - 3)
        below_y0 = min(h, y1 + 4)
        below_y1 = min(h, y1 + 9)
        if above_y1 <= above_y0 or below_y1 <= below_y0:
            continue

        def _dark_density(ry0: int, ry1: int) -> float:
            dark = 0
            total = (ry1 - ry0) * span_w
            for ry in range(ry0, ry1):
                ro = ry * stride
                dark += samples[ro + x0 : ro + x1 + 1].translate(_DARK_TRANS).count(1)
            return dark / max(1, total)

        if _dark_density(above_y0, above_y1) < 0.03 and _dark_density(below_y0, below_y1) < 0.03:
            ym = ((y0 + y1) / 2.0) / h
            rules.append((round(ym, 4), round(x0 / w, 4), round(x1 / w, 4)))

    return _merge_rule_segments(rules, y_tol=0.01)


def detect_horizontal_rules_batch(
    pdf_path: Path | str | None,
    page_nums: Iterable[int],
) -> dict[int, list[tuple[float, float, float]]]:
    """Detect horizontal divider lines for multiple pages while opening the PDF at most once."""
    ordered = list(dict.fromkeys(p for p in page_nums if p >= 1))
    if not ordered:
        return {}
    if not pdf_path:
        return {p: [] for p in ordered}
    try:
        p = Path(pdf_path)
        st = p.stat()
        if not p.is_file():
            return {pg: [] for pg in ordered}
    except OSError:
        return {pg: [] for pg in ordered}

    path_str = str(p)
    out: dict[int, list[tuple[float, float, float]]] = {}
    missing: list[int] = []
    for pg in ordered:
        cached = _cache_get((path_str, st.st_mtime_ns, st.st_size, pg))
        if cached is not None:
            out[pg] = list(cached)
        else:
            missing.append(pg)

    if missing:
        try:
            doc = fitz.open(path_str)
        except Exception as exc:
            logger.debug("page_geometry failed to open %s: %s", path_str, exc)
            for pg in missing:
                out[pg] = []
            return out
        try:
            for pg in missing:
                try:
                    res = _detect_page_rules(doc, pg)
                    _cache_put((path_str, st.st_mtime_ns, st.st_size, pg), res)
                    out[pg] = list(res)
                except Exception as exc:
                    logger.debug("page_geometry failed on %s p.%d: %s", path_str, pg, exc)
                    out[pg] = []
        finally:
            doc.close()

    return out


def detect_horizontal_rules(
    pdf_path: Path | str | None,
    page_num: int,
) -> list[tuple[float, float, float]]:
    """Return normalized horizontal divider lines [(y_mid, x0, x1), ...] for a PDF page."""
    if not pdf_path or page_num < 1:
        return []
    try:
        p = Path(pdf_path)
        st = p.stat()
        if not p.is_file():
            return []
        return list(_detect_rules_cached(str(p), st.st_mtime_ns, st.st_size, page_num))
    except OSError:
        return []
