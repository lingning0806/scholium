"""Automatic TOC reconstruction for scan-only PDFs from OCR pages and aligned editions."""
from __future__ import annotations

import logging
import re
import statistics
from typing import Literal

from pydantic import BaseModel

from app.ingest.pdf_extractor import _build_toc_tree, _detect_heading_level, assign_chapter_ids
from app.ingest.printed_toc import (
    TOC_HEADER_RE as _TOC_HEADER_RE,
    TocLine,
    _PURE_NUM_RE,
    _ROMAN_NUM_RE,
    _SENTENCE_END_RE,
    assign_indent_levels as _shared_assign_indent_levels,
    build_printed_toc_from_pages,
    estimate_arabic_offset as _shared_estimate_arabic_offset,
    estimate_roman_offset as _shared_estimate_roman_offset,
    merge_horizontal_toc_bands as _shared_merge_horizontal_toc_bands,
    normalize_for_match as _normalize_for_match,
    parse_printed_toc_page as _shared_parse_printed_toc_page,
    parse_roman_numeral as _parse_roman_numeral,
)
from app.ingest.segments import build_segments_document
from app.ingest.toc_filter import effective_toc, flatten_toc_nodes
from app.pipelines.ocr_archive import engine_slot, recognize_page
from app.pipelines.page_ocr import PageOcr, cached_page_numbers, engines, read_cached
from app.schemas.bookpack import BookManifest, TocDocument, TocNode
from app.storage.pack_store import PackStore, utc_now_iso

logger = logging.getLogger(__name__)


class OcrTocResult(BaseModel):
    toc: TocDocument
    source: Literal[
        "ocr_toc_pages",
        "ocr_headings",
        "projected_from_pivot",
        "pdf_outline",
        "heuristic",
        "empty",
    ] = "empty"
    ocr_scanned_pages: int = 0
    page_offset: int = 0
    message: str = ""


def _pick_ocr_engine_and_lang(
    tesseract_bin: str,
    doc_language: str,
    requested_engine: str | None = None,
    requested_language: str | None = None,
) -> tuple[Literal["vision", "tesseract"], str] | None:
    avail = engines(tesseract_bin)
    req_eng = (requested_engine or "").strip().lower()
    req_lang = (requested_language or "").strip()

    if req_eng == "vision" and avail.get("vision"):
        return "vision", req_lang or "auto"
    if req_eng == "tesseract" and avail.get("tesseract"):
        tess = avail["tesseract"]
        lang = req_lang if req_lang in tess else _default_tess_lang(tess, doc_language)
        return "tesseract", lang

    if "auto" in avail.get("vision", []):
        return "vision", req_lang or "auto"
    if tess := avail.get("tesseract"):
        lang = req_lang if req_lang in tess else _default_tess_lang(tess, doc_language)
        return "tesseract", lang
    return None


def _default_tess_lang(available: list[str], doc_language: str) -> str:
    prefix = (doc_language or "").lower().split("-")[0]
    want = (
        "deu"
        if prefix == "de"
        else "fra"
        if prefix == "fr"
        else "chi_sim"
        if prefix == "zh"
        else "eng"
    )
    return (
        want
        if want in available
        else next((item for item in available if item.startswith(want)), available[0])
    )


def _to_toc_lines(record: PageOcr) -> list[TocLine]:
    return [
        TocLine(
            text=ln.text,
            bbox=(float(ln.bbox[0]), float(ln.bbox[1]), float(ln.bbox[2]), float(ln.bbox[3])),
        )
        for ln in record.lines
    ]


def _merge_horizontal_toc_bands(record: PageOcr) -> list[tuple[str, float, float]]:
    """Group OCR lines that share the same vertical band (e.g. left title + right page number)."""
    return _shared_merge_horizontal_toc_bands(_to_toc_lines(record))


def _parse_toc_entries_with_kind(
    record: PageOcr,
) -> tuple[bool, list[tuple[str, int, float, Literal["arabic", "roman"]]]]:
    """Detect whether a page is a printed TOC page and extract (title, printed_page, x0, kind)."""
    return _shared_parse_printed_toc_page(_to_toc_lines(record))


def _parse_toc_entries_on_page(record: PageOcr) -> tuple[bool, list[tuple[str, int, float]]]:
    """Detect whether a page is a printed TOC page and extract arabic (title, printed_page, x0)."""
    is_toc, entries = _parse_toc_entries_with_kind(record)
    arabic_entries = [(title, pg, x0) for title, pg, x0, kind in entries if kind == "arabic"]
    return is_toc, arabic_entries


def _is_printed_toc_page(record: PageOcr) -> bool:
    is_toc, _ = _parse_toc_entries_on_page(record)
    return is_toc


def _assign_indent_levels(entries: list[tuple[str, int, float]]) -> list[tuple[int, str, int]]:
    """Combine scholarly numbering rules with adaptive horizontal indentation buckets."""
    return _shared_assign_indent_levels(entries, detect_heading_level_fn=_detect_heading_level)


def estimate_page_offset(
    ocr_pages: dict[int, PageOcr],
    toc_pages: set[int],
    entries: list[tuple[int, str, int]],
    page_count: int,
) -> int:
    """Estimate PDF page = printed page + offset using headers/footers and title anchors."""
    pages_by_num = {pnum: _to_toc_lines(rec) for pnum, rec in ocr_pages.items()}
    off, _ = _shared_estimate_arabic_offset(pages_by_num, toc_pages, entries, page_count)
    return off


def estimate_roman_offset(
    ocr_pages: dict[int, PageOcr],
    toc_pages: set[int],
    roman_entries: list[tuple[int, str, int]],
    first_body_pdf_page: int | None,
    page_count: int,
) -> int:
    """Estimate PDF page = roman printed page + offset for front-matter entries."""
    pages_by_num = {pnum: _to_toc_lines(rec) for pnum, rec in ocr_pages.items()}
    off, _ = _shared_estimate_roman_offset(
        pages_by_num, toc_pages, roman_entries, first_body_pdf_page, page_count
    )
    return off


def extract_toc_from_ocr_pages(
    ocr_root,
    sha256: str,
    page_count: int,
    *,
    doc_slot: str = "primary",
    scan_limit: int = 30,
) -> tuple[TocDocument, int]:
    """Strategy A: Parse printed TOC pages from cached front-matter OCR pages (arabic + roman)."""
    if not sha256 or page_count <= 0:
        return TocDocument(doc_slot=doc_slot, nodes=[]), 0

    cached_nums = cached_page_numbers(ocr_root, sha256, page_count)
    pages_by_num: dict[int, list[TocLine]] = {}
    for pnum in cached_nums:
        if rec := read_cached(ocr_root, sha256, pnum):
            pages_by_num[pnum] = _to_toc_lines(rec)

    toc_doc, arabic_offset, _ = build_printed_toc_from_pages(
        pages_by_num,
        page_count,
        doc_slot=doc_slot,
        detect_heading_level_fn=_detect_heading_level,
        build_toc_tree_fn=_build_toc_tree,
        scan_limit=scan_limit,
        require_verified_offset=False,
    )
    return toc_doc, arabic_offset


def extract_toc_from_ocr_headings(
    ocr_root,
    sha256: str,
    page_count: int,
    *,
    doc_slot: str = "primary",
) -> TocDocument:
    """Strategy B: Aggregate scholarly/large-font headings across all cached OCR pages."""
    if not sha256 or page_count <= 0:
        return TocDocument(doc_slot=doc_slot, nodes=[])

    cached_nums = cached_page_numbers(ocr_root, sha256, page_count)
    if not cached_nums:
        return TocDocument(doc_slot=doc_slot, nodes=[])

    ocr_pages: dict[int, PageOcr] = {}
    all_heights: list[float] = []
    running_freq: dict[str, set[int]] = {}

    for pnum in cached_nums:
        rec = read_cached(ocr_root, sha256, pnum)
        if not rec:
            continue
        ocr_pages[pnum] = rec
        for ln in rec.lines:
            h = max(0.0, ln.bbox[3] - ln.bbox[1])
            if h > 0:
                all_heights.append(h)
            if ln.bbox[1] <= 0.12 or ln.bbox[3] >= 0.88:
                key = _normalize_for_match(re.sub(r"\d+", "", ln.text))
                if len(key) >= 3:
                    running_freq.setdefault(key, set()).add(pnum)

    if not ocr_pages:
        return TocDocument(doc_slot=doc_slot, nodes=[])

    body_h = statistics.median(all_heights) if all_heights else 0.02
    repeated_headers = {k for k, pages in running_freq.items() if len(pages) >= 3}

    headings: list[list] = []
    seen_per_page: set[tuple[int, str]] = set()
    for pnum in sorted(ocr_pages):
        rec = ocr_pages[pnum]
        if _is_printed_toc_page(rec):
            continue
        lines = sorted(rec.lines, key=lambda ln: (ln.bbox[1], ln.bbox[0]))
        for idx, ln in enumerate(lines):
            y0, y1 = ln.bbox[1], ln.bbox[3]
            if y0 < 0.06 or y1 > 0.88:
                continue
            text = re.sub(r"\s+", " ", ln.text).strip()
            if len(text) < 2 or len(text) > 80:
                continue
            if _PURE_NUM_RE.match(text) or _SENTENCE_END_RE.search(text):
                continue
            norm_no_digits = _normalize_for_match(re.sub(r"\d+", "", text))
            if norm_no_digits in repeated_headers:
                continue
            if _TOC_HEADER_RE.match(text):
                continue

            lvl = _detect_heading_level(text)
            h = ln.bbox[3] - ln.bbox[1]
            prev_gap = (y0 - lines[idx - 1].bbox[3]) if idx > 0 else 0.05
            large_font = h >= body_h * 1.28 and prev_gap >= body_h * 0.6
            if lvl is not None or large_font:
                eff_lvl = lvl or 1
                sig = (pnum, text)
                if sig not in seen_per_page:
                    seen_per_page.add(sig)
                    headings.append([eff_lvl, text[:80], pnum])

    if len(headings) < 2:
        return TocDocument(doc_slot=doc_slot, nodes=[])
    nodes = _build_toc_tree(headings, page_count)
    return TocDocument(doc_slot=doc_slot, nodes=nodes)


def project_toc_from_aligned_edition(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    target_edition_id: str,
) -> TocDocument | None:
    """Strategy C: Project chapter boundaries onto a textless edition via alignment links."""
    _, target_res = store.resolve_edition(book_id, target_edition_id)
    target_page_count = max(1, target_res.doc.page_count)
    pivot_id = manifest.alignment_pivot_id

    donor_id: str | None = None
    donor_toc: TocDocument | None = None
    alignment = None
    target_is_pivot = target_edition_id == pivot_id

    if not target_is_pivot:
        candidate_toc, _ = effective_toc(
            store.get_toc(book_id, slot=pivot_id),
            store.resolve_edition(book_id, pivot_id)[1].doc.page_count,
        )
        candidate_align = store.get_edition_alignment(book_id, target_edition_id)
        if candidate_toc.nodes and candidate_align.segment_links:
            donor_id = pivot_id
            donor_toc = candidate_toc
            alignment = candidate_align
    else:
        for entry in manifest.editions:
            candidate_toc, _ = effective_toc(
                store.get_toc(book_id, slot=entry.edition_id),
                entry.doc.page_count,
            )
            candidate_align = store.get_edition_alignment(book_id, entry.edition_id)
            if candidate_toc.nodes and candidate_align.segment_links:
                donor_id = entry.edition_id
                donor_toc = candidate_toc
                alignment = candidate_align
                break

    if not donor_id or donor_toc is None or alignment is None:
        return None

    donor_segs = store.get_segments(book_id, donor_id)
    target_segs = store.get_segments(book_id, target_edition_id)
    if donor_segs is None or target_segs is None:
        return None

    donor_by_id = {s.segment_id: s for s in donor_segs.segments}
    target_by_id = {s.segment_id: s for s in target_segs.segments}

    # Build map donor_segment_id -> first mapped target page_num
    def _seg_pages(seg) -> list[int]:
        return [f.page_num for f in getattr(seg, "fragments", []) if f.page_num >= 1]

    donor_to_target_page: dict[str, int] = {}
    for lnk in alignment.segment_links:
        d_ids = lnk.edition_segment_ids if target_is_pivot else lnk.pivot_segment_ids
        t_ids = lnk.pivot_segment_ids if target_is_pivot else lnk.edition_segment_ids
        t_pages = [
            pg
            for tid in t_ids
            if tid in target_by_id
            for pg in _seg_pages(target_by_id[tid])
        ]
        if not t_pages:
            continue
        t_first = min(t_pages)
        for did in d_ids:
            if did not in donor_to_target_page or t_first < donor_to_target_page[did]:
                donor_to_target_page[did] = t_first

    if not donor_to_target_page:
        return None

    donor_page_count = max(1, store.resolve_edition(book_id, donor_id)[1].doc.page_count)
    flat_donor = flatten_toc_nodes(donor_toc.nodes)
    mapped_pages: list[int | None] = []

    for node in flat_donor:
        cand_pages: list[int] = []
        for seg in donor_segs.segments:
            s_pages = _seg_pages(seg)
            if not s_pages:
                continue
            if any(node.start_page <= sp <= node.end_page for sp in s_pages) and seg.segment_id in donor_to_target_page:
                cand_pages.append(donor_to_target_page[seg.segment_id])
        mapped_pages.append(min(cand_pages) if cand_pages else None)

    if not any(p is not None for p in mapped_pages):
        return None

    # Interpolate gaps monotonically
    resolved_pages: list[int] = []
    for idx, node in enumerate(flat_donor):
        if mapped_pages[idx] is not None:
            pg = mapped_pages[idx] or 1
        else:
            prev_idx = next((j for j in range(idx - 1, -1, -1) if mapped_pages[j] is not None), None)
            next_idx = next((j for j in range(idx + 1, len(flat_donor)) if mapped_pages[j] is not None), None)
            if prev_idx is not None and next_idx is not None:
                p_start = flat_donor[prev_idx].start_page
                p_end = flat_donor[next_idx].start_page
                ratio = (
                    (node.start_page - p_start) / max(1, p_end - p_start)
                    if p_end > p_start
                    else 0.5
                )
                pg = round(
                    (mapped_pages[prev_idx] or 1)
                    + ratio * ((mapped_pages[next_idx] or target_page_count) - (mapped_pages[prev_idx] or 1))
                )
            else:
                pg = round((node.start_page / donor_page_count) * target_page_count)
        pg = max(1, min(target_page_count, pg))
        if resolved_pages and pg < resolved_pages[-1]:
            pg = resolved_pages[-1]
        resolved_pages.append(pg)

    rows = [[n.level, n.title, pg] for n, pg in zip(flat_donor, resolved_pages)]
    nodes = _build_toc_tree(rows, target_page_count)
    if not nodes:
        return None
    return TocDocument(doc_slot=target_edition_id, nodes=nodes)


def rebuild_ocr_toc(
    store: PackStore,
    book_id: str,
    edition_id: str = "primary",
    *,
    scan_front_pages: bool = False,
    engine: str | None = None,
    language: str | None = None,
    front_scan_limit: int = 20,
) -> OcrTocResult:
    """Reconstruct TOC for a textless or TOC-less PDF edition via OCR pages / headings / aligned projection."""
    manifest, resolved = store.resolve_edition(book_id, edition_id)
    doc = resolved.doc
    ocr_root = store.ocr_root(book_id, resolved.edition_id)
    scanned_now = 0

    if scan_front_pages and doc.source_type == "pdf":
        picked = _pick_ocr_engine_and_lang(
            store.settings.tesseract_bin, doc.language, engine, language
        )
        if picked is None:
            raise RuntimeError("本机未检测到可用的 OCR 引擎（Vision / Tesseract）。")
        chosen_engine, chosen_lang = picked
        limit = min(doc.page_count, max(1, front_scan_limit))
        found_toc_page = False
        non_toc_after_toc = 0

        if not engine_slot.acquire(blocking=False):
            raise RuntimeError("另有 OCR 任务正在运行，请稍后再试。")
        try:
            toc_pages_seen: set[int] = set()
            toc_entries_seen: list[tuple[int, str, int]] = []
            for pnum in range(1, limit + 1):
                rec = read_cached(ocr_root, doc.sha256, pnum)
                if rec is None:
                    try:
                        rec = recognize_page(
                            store,
                            manifest,
                            pnum,
                            chosen_engine,
                            chosen_lang,
                            edition_id=resolved.edition_id,
                        )
                        scanned_now += 1
                    except Exception as exc:
                        logger.warning("TOC front-page OCR failed at p.%s: %s", pnum, exc)
                        rec = None
                if rec is not None:
                    is_toc_p, p_entries = _parse_toc_entries_with_kind(rec)
                    if is_toc_p:
                        found_toc_page = True
                        non_toc_after_toc = 0
                        toc_pages_seen.add(pnum)
                        toc_entries_seen.extend(
                            (1, t, pg) for t, pg, _, k in p_entries if k == "arabic"
                        )
                    elif found_toc_page:
                        non_toc_after_toc += 1
                        if non_toc_after_toc >= 2:
                            break
            # If TOC pages were found without body offset evidence, sparsely probe up to 3 later pages
            if toc_pages_seen and toc_entries_seen:
                cached_after = {
                    pn: _to_toc_lines(r)
                    for pn in cached_page_numbers(ocr_root, doc.sha256, doc.page_count)
                    if (r := read_cached(ocr_root, doc.sha256, pn)) is not None
                }
                _, votes = _shared_estimate_arabic_offset(
                    cached_after, toc_pages_seen, toc_entries_seen, doc.page_count
                )
                if votes == 0:
                    last_toc = max(toc_pages_seen)
                    probe_limit = min(doc.page_count, max(limit, last_toc + 8))
                    for probe_p in (last_toc + 2, last_toc + 4, last_toc + 6):
                        if probe_p > probe_limit:
                            break
                        if read_cached(ocr_root, doc.sha256, probe_p) is not None:
                            continue
                        try:
                            recognize_page(
                                store,
                                manifest,
                                probe_p,
                                chosen_engine,
                                chosen_lang,
                                edition_id=resolved.edition_id,
                            )
                            scanned_now += 1
                        except Exception as exc:
                            logger.warning("TOC offset probe OCR failed at p.%s: %s", probe_p, exc)
        finally:
            engine_slot.release()

    # Strategy A: printed TOC pages from cached OCR
    toc_doc, offset = extract_toc_from_ocr_pages(
        ocr_root, doc.sha256, doc.page_count, doc_slot=resolved.edition_id
    )
    toc_source: str = "ocr_toc"
    result_source: Literal[
        "ocr_toc_pages", "ocr_headings", "projected_from_pivot", "pdf_outline", "heuristic", "empty"
    ] = "ocr_toc_pages"

    # Strategy B: aggregated headings across cached OCR pages
    if not toc_doc.nodes:
        toc_doc = extract_toc_from_ocr_headings(
            ocr_root, doc.sha256, doc.page_count, doc_slot=resolved.edition_id
        )
        toc_source = "ocr_headings"
        result_source = "ocr_headings"

    # Strategy C: projected from aligned parallel edition
    if not toc_doc.nodes:
        projected = project_toc_from_aligned_edition(
            store, book_id, manifest, resolved.edition_id
        )
        if projected and projected.nodes:
            toc_doc = projected
            toc_source = "projected"
            result_source = "projected_from_pivot"

    if not toc_doc.nodes:
        return OcrTocResult(
            toc=TocDocument(doc_slot=resolved.edition_id, nodes=[]),
            source="empty",
            ocr_scanned_pages=scanned_now,
            page_offset=0,
            message="暂未识别到印刷目录页或足够章节标题，可先扫描前部目录页或完成双语对齐后重试。",
        )

    store.save_toc(book_id, toc_doc, slot=resolved.edition_id)

    # Update manifest toc_source & timestamp
    manifest = store.get_manifest(book_id)
    now = utc_now_iso()
    if resolved.edition_id == "primary":
        manifest.primary_doc.toc_source = toc_source  # type: ignore[assignment]
        manifest.primary_doc.extracted_at = now
    else:
        for entry in manifest.editions:
            if entry.edition_id == resolved.edition_id:
                entry.doc.toc_source = toc_source  # type: ignore[assignment]
                entry.doc.extracted_at = now
                entry.updated_at = now
                break
    manifest.updated_at = now
    store.save_manifest(manifest)

    # Sync pages.json chapter_node_id with the newly saved TOC so stale chapter IDs are never reused
    pages_doc = None
    try:
        pages_doc = store.get_pages(book_id, slot=resolved.edition_id)
        assign_chapter_ids(pages_doc.pages, toc_doc.nodes)
        store.save_pages(book_id, pages_doc, slot=resolved.edition_id)
    except (FileNotFoundError, ValueError) as exc:
        logger.info(
            "生成目录后暂未同步逐页章节归属: book=%s edition=%s (%s)",
            book_id,
            resolved.edition_id,
            exc,
        )
        pages_doc = None

    # Keep segments document revision aligned with updated TOC when body text exists
    prev_segments = store.get_segments(book_id, resolved.edition_id)
    if prev_segments is not None and pages_doc is not None:
        try:
            updated_doc = (
                manifest.primary_doc
                if resolved.edition_id == "primary"
                else next(
                    (e.doc for e in manifest.editions if e.edition_id == resolved.edition_id),
                    doc,
                )
            )
            rebuilt = build_segments_document(
                resolved.edition_id,
                updated_doc,
                pages_doc,
                toc_doc,
                pack_dir=store.pack_dir(book_id),
                ocr_root=ocr_root,
                prev_doc=prev_segments,
            )
            store.save_segments(book_id, rebuilt, resolved.edition_id)
        except ValueError as exc:
            logger.info(
                "生成目录后暂未重建段落（逐页正文尚为空、为旧版索引或待 OCR）: book=%s edition=%s (%s)",
                book_id,
                resolved.edition_id,
                exc,
            )

    return OcrTocResult(
        toc=toc_doc,
        source=result_source,
        ocr_scanned_pages=scanned_now,
        page_offset=offset,
        message=f"已生成 {len(flatten_toc_nodes(toc_doc.nodes))} 条目录。",
    )
