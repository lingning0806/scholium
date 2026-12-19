"""Automatic TOC reconstruction for scan-only PDFs from OCR pages and aligned editions."""
from __future__ import annotations

import logging
import re
import statistics
from typing import Literal

from pydantic import BaseModel

from app.ingest.pdf_extractor import _build_toc_tree, _detect_heading_level
from app.ingest.segments import build_segments_document
from app.ingest.toc_filter import effective_toc, flatten_toc_nodes
from app.pipelines.ocr_archive import engine_slot, recognize_page
from app.pipelines.page_ocr import PageOcr, cached_page_numbers, engines, read_cached
from app.schemas.bookpack import BookManifest, TocDocument, TocNode
from app.storage.pack_store import PackStore, utc_now_iso

logger = logging.getLogger(__name__)

_TOC_HEADER_RE = re.compile(
    r"^(?:目\s*[录次]|table\s+of\s+contents|contents|inhaltsverzeichnis|inhalt|sommaire|table\s+des\s+mati[eè]res|verzeichnis)\s*[:：]?$",
    re.IGNORECASE,
)
_TOC_LINE_TAIL_PAGE_RE = re.compile(
    r"^(.+?)(?:[\s.\-·…•_＿]{2,}|\s+)(\d{1,4})\s*$"
)
_PURE_NUM_RE = re.compile(r"^\d{1,4}$")
_ROMAN_NUM_RE = re.compile(r"^[ivxlcdmIVXLCDM]+$")
_PART_HEADING_RE = re.compile(
    r"^(?:part|book|teil|buch)\s+(?:[ivxlcdm|!1]+|\d+)(?=\s|$)|^第\s*[一二三四五六七八九十\d]+\s*[编部卷]",
    re.IGNORECASE,
)
_ARABIC_CHAPTER_RE = re.compile(r"^\d{1,3}\s+\S")
_TOP_LEVEL_MATTER_RE = re.compile(
    r"^(?:note\s+on\s+sources|preface|foreword|introduction|conclusion|acknowledg(?:e)?ments|"
    r"notes|endnotes|bibliography|references|index|appendix|glossary|"
    r"前言|序言|导论|引言|结语|结论|致谢|注释|参考文献|索引|附录)\b",
    re.IGNORECASE,
)
_LIKELY_MISREAD_PAGE_TAIL_RE = re.compile(r",\s*[A-Za-z0-9|!]{1,6}\s*$")
_STANDALONE_TOC_START_RE = re.compile(
    r"^(?:part|book|chapter|teil|buch|note\s+on\s+sources|preface|foreword|introduction|"
    r"conclusion|notes|endnotes|bibliography|references|index|appendix|\d{1,3}\s+\S|第\s*[一二三四五六七八九十\d]+\s*[章篇节编部卷])",
    re.IGNORECASE,
)
_TOC_LINE_TAIL_ROMAN_RE = re.compile(
    r"^(.+?)(?:([\s.\-·…•_＿]{2,})|\s+)([ivxlcdmIVXLCDM]{1,7})\s*$"
)
_SENTENCE_END_RE = re.compile(r"[。！？；.!?;]\s*$")
_LEADER_ONLY_RE = re.compile(r"^[\s.\-·…•_＿]+$")

_ROMAN_VALUES = (("m", 1000), ("cm", 900), ("d", 500), ("cd", 400), ("c", 100), ("xc", 90), ("l", 50), ("xl", 40), ("x", 10), ("ix", 9), ("v", 5), ("iv", 4), ("i", 1))
_ROMAN_CHAR_MAP = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _int_to_roman(n: int) -> str:
    parts: list[str] = []
    rem = n
    for sym, val in _ROMAN_VALUES:
        while rem >= val:
            parts.append(sym)
            rem -= val
    return "".join(parts)


def _parse_roman_numeral(raw: str) -> int | None:
    s = (raw or "").strip().lower()
    if not s or not _ROMAN_NUM_RE.fullmatch(s):
        return None
    total = 0
    prev = 0
    for ch in reversed(s):
        val = _ROMAN_CHAR_MAP[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    if not (1 <= total <= 100):
        return None
    return total if _int_to_roman(total) == s else None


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


def _merge_horizontal_toc_bands(record: PageOcr) -> list[tuple[str, float, float]]:
    """Group OCR lines that share the same vertical band (e.g. left title + right page number)."""
    sorted_lines = sorted(record.lines, key=lambda ln: ((ln.bbox[1] + ln.bbox[3]) / 2.0, ln.bbox[0]))
    bands: list[list] = []
    for line in sorted_lines:
        txt = line.text.strip()
        if not txt:
            continue
        y_mid = (line.bbox[1] + line.bbox[3]) / 2.0
        h = max(0.005, line.bbox[3] - line.bbox[1])
        placed = False
        for band in bands:
            ref = band[0]
            ref_mid = (ref.bbox[1] + ref.bbox[3]) / 2.0
            ref_h = max(0.005, ref.bbox[3] - ref.bbox[1])
            if abs(y_mid - ref_mid) <= max(h, ref_h) * 0.65:
                band.append(line)
                placed = True
                break
        if not placed:
            bands.append([line])

    rows: list[tuple[str, float, float]] = []
    for band in bands:
        band.sort(key=lambda ln: ln.bbox[0])
        joined = " ".join(ln.text.strip() for ln in band if ln.text.strip())
        if joined:
            x0 = float(band[0].bbox[0])
            y0 = float(min(ln.bbox[1] for ln in band))
            rows.append((joined, x0, y0))
    return rows


def _parse_toc_entries_with_kind(
    record: PageOcr,
) -> tuple[bool, list[tuple[str, int, float, Literal["arabic", "roman"]]]]:
    """Detect whether a page is a printed TOC page and extract (title, printed_page, x0, kind)."""
    rows = _merge_horizontal_toc_bands(record)
    has_header = False
    entries: list[tuple[str, int, float, Literal["arabic", "roman"]]] = []
    pending: tuple[str, float, float] | None = None

    for text, x0, y0 in rows:
        clean = re.sub(r"\s+", " ", text).strip()
        if not clean:
            continue
        if _TOC_HEADER_RE.match(clean):
            has_header = True
            pending = None
            continue
        # Ignore isolated page numbers or running headers in footer/header strips
        if (_PURE_NUM_RE.match(clean) or _parse_roman_numeral(clean) is not None) and (
            y0 <= 0.10 or y0 >= 0.88
        ):
            continue
        m = _TOC_LINE_TAIL_PAGE_RE.match(clean)
        if m:
            title = re.sub(r"[\s.\-·…•_＿,，:：]+$", "", m.group(1)).strip()
            printed_page = int(m.group(2))
            entry_x0 = x0
            if (
                pending is not None
                and (y0 - pending[2]) <= 0.048
                and not _STANDALONE_TOC_START_RE.match(title)
            ):
                title = f"{pending[0]} {title}".strip()
                entry_x0 = pending[1]
            pending = None
            if not title or len(title) < 2 or len(title) > 120:
                continue
            if _PURE_NUM_RE.match(title) or _LEADER_ONLY_RE.match(title) or _ROMAN_NUM_RE.match(title):
                continue
            if printed_page <= 0 or printed_page > 2500:
                continue
            entries.append((title, printed_page, entry_x0, "arabic"))
            continue

        rm = _TOC_LINE_TAIL_ROMAN_RE.match(clean)
        if rm:
            has_leader = rm.group(2) is not None
            title = re.sub(r"[\s.\-·…•_＿,，:：]+$", "", rm.group(1)).strip()
            roman_raw = rm.group(3)
            roman_val = _parse_roman_numeral(roman_raw)
            if roman_val is not None:
                entry_x0 = x0
                if (
                    pending is not None
                    and (y0 - pending[2]) <= 0.048
                    and not _STANDALONE_TOC_START_RE.match(title)
                ):
                    title = f"{pending[0]} {title}".strip()
                    entry_x0 = pending[1]
                pending = None
                if not title or len(title) < 2 or len(title) > (120 if has_leader else 70):
                    continue
                if _PURE_NUM_RE.match(title) or _LEADER_ONLY_RE.match(title) or _ROMAN_NUM_RE.match(title):
                    continue
                if not has_leader and _SENTENCE_END_RE.search(title):
                    continue
                # Single-space trailing capital "I" without leaders is often pronoun / Part I ambiguity
                if not has_leader and roman_raw == "I" and re.search(r"[A-Za-z]$", title):
                    continue
                entries.append((title, roman_val, entry_x0, "roman"))
                continue

        # Potential wrapped line prefix (skip lines ending with punctuation or misread ", SIS" tails)
        if (
            2 <= len(clean) <= 85
            and not _SENTENCE_END_RE.search(clean)
            and not _LIKELY_MISREAD_PAGE_TAIL_RE.search(clean)
            and not _PURE_NUM_RE.match(clean)
            and not _LEADER_ONLY_RE.match(clean)
        ):
            pending = (clean, x0, y0)
        else:
            pending = None

    is_toc = (has_header and len(entries) >= 2) or len(entries) >= 4
    return is_toc, entries


def _parse_toc_entries_on_page(record: PageOcr) -> tuple[bool, list[tuple[str, int, float]]]:
    """Detect whether a page is a printed TOC page and extract arabic (title, printed_page, x0)."""
    is_toc, entries = _parse_toc_entries_with_kind(record)
    arabic_entries = [(title, pg, x0) for title, pg, x0, kind in entries if kind == "arabic"]
    return is_toc, arabic_entries


def _is_printed_toc_page(record: PageOcr) -> bool:
    is_toc, _ = _parse_toc_entries_on_page(record)
    return is_toc


def _assign_indent_levels(entries: list[tuple[str, int, float]]) -> list[tuple[int, str, int]]:
    """Combine scholarly numbering rules with horizontal indentation buckets."""
    if not entries:
        return []
    xs = sorted(x for _, _, x in entries)
    buckets: list[float] = []
    for x in xs:
        if not buckets or (x - buckets[-1]) > 0.035:
            buckets.append(x)

    has_part_level = any(_PART_HEADING_RE.match(title) for title, _, _ in entries)
    base_x = buckets[0]
    out: list[tuple[int, str, int]] = []
    for title, printed_pg, x0 in entries:
        if has_part_level:
            if _PART_HEADING_RE.match(title) or _TOP_LEVEL_MATTER_RE.match(title):
                lvl = 1
            elif _ARABIC_CHAPTER_RE.match(title):
                lvl = 2
            else:
                nearest_idx = min(range(len(buckets)), key=lambda i: abs(buckets[i] - x0))
                lvl = max(2, min(3, 1 + nearest_idx))
        else:
            nearest_idx = min(range(len(buckets)), key=lambda i: abs(buckets[i] - x0))
            indent_lvl = min(3, 1 + nearest_idx)
            explicit = _detect_heading_level(title)
            if explicit is not None:
                lvl = max(explicit, indent_lvl) if (x0 - base_x) > 0.035 else explicit
            else:
                lvl = indent_lvl
        out.append((lvl, title[:80], printed_pg))
    return out


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower(), flags=re.UNICODE)


def estimate_page_offset(
    ocr_pages: dict[int, PageOcr],
    toc_pages: set[int],
    entries: list[tuple[int, str, int]],
    page_count: int,
) -> int:
    """Estimate PDF page = printed page + offset using headers/footers and title anchors."""
    offsets: list[int] = []
    max_toc_page = max(toc_pages) if toc_pages else 0

    # 1. Running header/footer arabic page numbers after TOC pages
    for pnum, rec in ocr_pages.items():
        if pnum in toc_pages or pnum <= max_toc_page:
            continue
        for ln in rec.lines:
            y0, y1 = ln.bbox[1], ln.bbox[3]
            if y0 > 0.12 and y1 < 0.88:
                continue
            txt = ln.text.strip()
            if _PURE_NUM_RE.fullmatch(txt):
                printed = int(txt)
                cand_off = pnum - printed
                if -5 <= cand_off <= max(80, page_count):
                    offsets.append(cand_off)

    # 2. Match early TOC entry titles against top half of cached body OCR pages
    sample_entries = entries[:5]
    for _, title, printed_pg in sample_entries:
        norm_title = _normalize_for_match(title)
        if len(norm_title) < 3:
            continue
        for pnum, rec in ocr_pages.items():
            if pnum in toc_pages or pnum <= max_toc_page:
                continue
            top_lines = [
                _normalize_for_match(ln.text)
                for ln in rec.lines
                if ln.bbox[1] <= 0.50
            ]
            if any(norm_title in lt or (len(lt) >= 4 and lt in norm_title) for lt in top_lines):
                cand_off = pnum - printed_pg
                if -5 <= cand_off <= max(80, page_count):
                    offsets.extend([cand_off, cand_off])  # title hit gets double weight

    if offsets:
        return int(round(statistics.median(offsets)))

    # 3. Fallback when body pages haven't been OCR'd yet
    if entries and max_toc_page > 0 and entries[0][2] <= max_toc_page:
        return max_toc_page
    return 0


def estimate_roman_offset(
    ocr_pages: dict[int, PageOcr],
    toc_pages: set[int],
    roman_entries: list[tuple[int, str, int]],
    first_body_pdf_page: int | None,
    page_count: int,
) -> int:
    """Estimate PDF page = roman printed page + offset for front-matter entries."""
    if not roman_entries:
        return 0
    upper_bound = (
        first_body_pdf_page
        if first_body_pdf_page is not None and first_body_pdf_page > 1
        else min(page_count, max(40, max(pg for _, _, pg in roman_entries) + 15))
    )
    offsets: list[int] = []
    for pnum, rec in ocr_pages.items():
        if pnum in toc_pages or pnum > upper_bound:
            continue
        for ln in rec.lines:
            y0, y1 = ln.bbox[1], ln.bbox[3]
            if y0 > 0.12 and y1 < 0.88:
                continue
            val = _parse_roman_numeral(ln.text.strip())
            if val is not None:
                cand_off = pnum - val
                if -2 <= cand_off <= upper_bound:
                    offsets.append(cand_off)

    # Also try matching early roman TOC entry titles in front-matter pages
    for _, title, roman_pg in roman_entries[:5]:
        norm_title = _normalize_for_match(title)
        if len(norm_title) < 3:
            continue
        for pnum, rec in ocr_pages.items():
            if pnum in toc_pages or pnum > upper_bound:
                continue
            top_text = " ".join(ln.text for ln in rec.lines if ln.bbox[1] <= 0.45)
            if norm_title in _normalize_for_match(top_text):
                cand_off = pnum - roman_pg
                if -2 <= cand_off <= upper_bound:
                    offsets.extend([cand_off, cand_off])

    if offsets:
        return int(round(statistics.median(offsets)))

    if first_body_pdf_page is not None and first_body_pdf_page > 1:
        max_roman = max(pg for _, _, pg in roman_entries)
        return max(0, first_body_pdf_page - max_roman - 1)
    return 0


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
    ocr_pages: dict[int, PageOcr] = {}
    for pnum in cached_nums:
        if rec := read_cached(ocr_root, sha256, pnum):
            ocr_pages[pnum] = rec

    toc_pages: set[int] = set()
    raw_entries_with_kind: list[tuple[str, int, float, Literal["arabic", "roman"]]] = []
    for pnum in sorted(ocr_pages):
        if pnum > scan_limit:
            continue
        is_toc, page_entries = _parse_toc_entries_with_kind(ocr_pages[pnum])
        if is_toc:
            toc_pages.add(pnum)
            raw_entries_with_kind.extend(page_entries)

    if len(raw_entries_with_kind) < 2:
        return TocDocument(doc_slot=doc_slot, nodes=[]), 0

    raw_base = [(t, pg, x0) for t, pg, x0, _ in raw_entries_with_kind]
    leveled_all = _assign_indent_levels(raw_base)
    kinds = [kind for _, _, _, kind in raw_entries_with_kind]

    arabic_leveled = [item for item, k in zip(leveled_all, kinds) if k == "arabic"]
    roman_leveled = [item for item, k in zip(leveled_all, kinds) if k == "roman"]

    arabic_offset = (
        estimate_page_offset(ocr_pages, toc_pages, arabic_leveled, page_count)
        if arabic_leveled
        else 0
    )
    first_body_pdf: int | None = None
    if arabic_leveled:
        first_body_pdf = max(1, min(page_count, arabic_leveled[0][2] + arabic_offset))

    roman_offset = estimate_roman_offset(
        ocr_pages, toc_pages, roman_leveled, first_body_pdf, page_count
    )

    mapped_rows: list[list] = []
    prev_pdf_page = 1
    body_floor = max(1, (max(toc_pages) + 1) if toc_pages else 1)
    for (lvl, title, printed_pg), kind in zip(leveled_all, kinds):
        if kind == "roman":
            pdf_page = printed_pg + roman_offset
            max_roman_pdf = (
                max(1, first_body_pdf - 1) if first_body_pdf is not None and first_body_pdf > 1 else page_count
            )
            pdf_page = max(1, min(max_roman_pdf, pdf_page))
        else:
            pdf_page = max(1, min(page_count, printed_pg + arabic_offset))
            if len(mapped_rows) == 0 and pdf_page < body_floor:
                pdf_page = max(1, min(page_count, pdf_page))
        if len(mapped_rows) > 0 and pdf_page < prev_pdf_page and abs(pdf_page - prev_pdf_page) <= 2:
            pdf_page = prev_pdf_page
        prev_pdf_page = pdf_page
        mapped_rows.append([lvl, title, pdf_page])

    nodes = _build_toc_tree(mapped_rows, page_count)
    return TocDocument(doc_slot=doc_slot, nodes=nodes), arabic_offset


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
                if rec is not None and _is_printed_toc_page(rec):
                    found_toc_page = True
                    non_toc_after_toc = 0
                elif found_toc_page:
                    non_toc_after_toc += 1
                    if non_toc_after_toc >= 2:
                        break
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

    # Keep segments document revision aligned with updated TOC when body text exists
    prev_segments = store.get_segments(book_id, resolved.edition_id)
    if prev_segments is not None:
        try:
            pages_doc = store.get_pages(book_id, slot=resolved.edition_id)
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
