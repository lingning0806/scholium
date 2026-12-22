"""Shared pure logic for detecting and parsing printed Table of Contents pages.

Used by both native PDF extraction (pdf_extractor.py), OCR TOC reconstruction
(ocr_toc.py), and reflow page-role classification (reflow.py) without creating
circular imports or mutating PageData schemas.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from app.schemas.bookpack import TocDocument, TocNode

TOC_HEADER_RE = re.compile(
    r"^(?:目\s*[录次]|table\s+of\s+contents|contents|inhaltsverzeichnis|inhalt|"
    r"sommaire|table\s+des\s+mati[eè]res|verzeichnis|[íi]ndice|indice)\s*[:：]?$",
    re.IGNORECASE,
)
_TOC_LINE_TAIL_PAGE_RE = re.compile(
    r"^(.+?)(?:[\s.\-·…•_＿]{2,}|\s+)(\d{1,4})\s*$"
)
_TOC_LINE_TAIL_ROMAN_RE = re.compile(
    r"^(.+?)(?:([\s.\-·…•_＿]{2,})|\s+)([ivxlcdmIVXLCDM]{1,7})\s*$"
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
    r"notes|endnotes|bibliography|references|index|appendix|glossary|vorwort|einleitung|"
    r"register|verzeichnis|bibliographie|personenregister|sachregister|"
    r"前言|序言|导论|引言|结语|结论|致谢|注释|参考文献|索引|附录)\b",
    re.IGNORECASE,
)
_LIKELY_MISREAD_PAGE_TAIL_RE = re.compile(r",\s*[A-Za-z0-9|!]{1,6}\s*$")
_STANDALONE_TOC_START_RE = re.compile(
    r"^(?:part|book|chapter|teil|buch|note\s+on\s+sources|preface|foreword|introduction|"
    r"conclusion|notes|endnotes|bibliography|references|index|appendix|vorwort|einleitung|"
    r"register|bibliographie|personenregister|sachregister|verzeichnis|editorischer\s+bericht|"
    r"erkl[äa]rende\s+anmerkungen|stellenkonkordanzen|"
    r"\d{1,3}\s+\S|第\s*[一二三四五六七八九十\d]+\s*[章篇节编部卷])",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"[。！？；.!?;]\s*$")
_LEADER_ONLY_RE = re.compile(r"^[\s.\-·…•_＿]+$")
_DOT_LEADER_RE = re.compile(r"(?:\.\s*){2,}|…{1,}|·{2,}|_{2,}|＿{2,}")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_SHORT_ABBR_TITLE_RE = re.compile(r"^[A-Za-z]{1,6}\.?\s*(?:\d{1,3}|[IVXLCDM]{1,4})?$")

_ROMAN_VALUES = (
    ("m", 1000), ("cm", 900), ("d", 500), ("cd", 400),
    ("c", 100), ("xc", 90), ("l", 50), ("xl", 40),
    ("x", 10), ("ix", 9), ("v", 5), ("iv", 4), ("i", 1),
)
_ROMAN_CHAR_MAP = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


@dataclass(frozen=True)
class TocLine:
    """Normalized [0, 1] text line used by printed TOC detection and parsing."""

    text: str
    bbox: tuple[float, float, float, float]


def _int_to_roman(n: int) -> str:
    parts: list[str] = []
    rem = n
    for sym, val in _ROMAN_VALUES:
        while rem >= val:
            parts.append(sym)
            rem -= val
    return "".join(parts)


def parse_roman_numeral(raw: str) -> int | None:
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


def normalize_for_match(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower(), flags=re.UNICODE)


def _x_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    inter = min(a[2], b[2]) - max(a[0], b[0])
    if inter <= 0:
        return 0.0
    min_w = max(1e-4, min(a[2] - a[0], b[2] - b[0]))
    return inter / min_w


def _has_tail_page_marker(text: str) -> bool:
    t = text.strip()
    if _PURE_NUM_RE.fullmatch(t):
        return True
    if parse_roman_numeral(t) is not None:
        return True
    if _TOC_LINE_TAIL_PAGE_RE.match(t):
        return True
    rm = _TOC_LINE_TAIL_ROMAN_RE.match(t)
    if rm and parse_roman_numeral(rm.group(3)) is not None:
        return True
    return False


def merge_horizontal_toc_bands(lines: Sequence[TocLine]) -> list[tuple[str, float, float]]:
    """Group lines sharing the same vertical band (e.g. left title + right page number).

    Uses median line height + min(h, ref_h) tolerance, prevents merging horizontally
    overlapping lines (which happens with bloated old-OCR bboxes), and splits
    side-by-side double-column TOC rows when the left segment already ends with a page number.
    """
    valid = [ln for ln in lines if ln.text and ln.text.strip()]
    if not valid:
        return []

    heights = sorted(max(0.004, ln.bbox[3] - ln.bbox[1]) for ln in valid)
    raw_med = heights[len(heights) // 2]
    med_h = max(0.008, min(0.035, raw_med))

    # Sort primarily by vertical midpoint so tall OCR boxes stay in visual order
    sorted_lines = sorted(
        valid,
        key=lambda ln: ((ln.bbox[1] + ln.bbox[3]) / 2.0, ln.bbox[0]),
    )
    bands: list[list[TocLine]] = []
    for line in sorted_lines:
        y_mid = (line.bbox[1] + line.bbox[3]) / 2.0
        h = max(0.005, line.bbox[3] - line.bbox[1])
        best_idx = -1
        best_dist = float("inf")
        for idx, band in enumerate(bands):
            if any(_x_overlap_ratio(line.bbox, m.bbox) >= 0.35 for m in band):
                continue
            ref_mid = sum((m.bbox[1] + m.bbox[3]) / 2.0 for m in band) / len(band)
            ref_h = min(max(0.005, m.bbox[3] - m.bbox[1]) for m in band)
            tol = max(med_h * 0.60, min(h, ref_h) * 0.65)
            dist = abs(y_mid - ref_mid)
            if dist <= tol and dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx >= 0:
            bands[best_idx].append(line)
        else:
            bands.append([line])

    # Sort bands visually by mean vertical midpoint
    bands.sort(key=lambda b: sum((m.bbox[1] + m.bbox[3]) / 2.0 for m in b) / len(b))

    rows: list[tuple[str, float, float]] = []
    for band in bands:
        band.sort(key=lambda ln: ln.bbox[0])
        sub_groups: list[list[TocLine]] = [[band[0]]]
        for nxt in band[1:]:
            prev_group = sub_groups[-1]
            prev = prev_group[-1]
            gap = nxt.bbox[0] - prev.bbox[2]
            prev_joined = " ".join(m.text.strip() for m in prev_group)
            nxt_txt = nxt.text.strip()
            nxt_is_tail_only = (
                bool(_PURE_NUM_RE.fullmatch(nxt_txt))
                or parse_roman_numeral(nxt_txt) is not None
                or bool(_LEADER_ONLY_RE.fullmatch(nxt_txt))
            )
            if (
                gap > 0.08
                and not nxt_is_tail_only
                and _has_tail_page_marker(prev_joined)
                and not _PURE_NUM_RE.fullmatch(prev_joined)
                and parse_roman_numeral(prev_joined) is None
            ):
                sub_groups.append([nxt])
            else:
                prev_group.append(nxt)

        for grp in sub_groups:
            joined = " ".join(ln.text.strip() for ln in grp if ln.text.strip())
            if joined:
                x0 = float(grp[0].bbox[0])
                y_mid = float(sum((ln.bbox[1] + ln.bbox[3]) / 2.0 for ln in grp) / len(grp))
                rows.append((joined, x0, y_mid))
    return rows


def _passes_headerless_toc_guard(
    entries: list[tuple[str, int, float, Literal["arabic", "roman"]]],
    dot_leader_hits: int,
) -> bool:
    """Reject false-positive headerless tables/abbreviation lists (e.g. 'Abbr 4..7')."""
    if len(entries) < 4:
        return False

    # Require substantive titles, not just short abbreviation codes
    substantive = 0
    for title, _, _, _ in entries:
        t = title.strip()
        if _SHORT_ABBR_TITLE_RE.fullmatch(t):
            continue
        if len(t) >= 8 or " " in t or _CJK_CHAR_RE.search(t):
            substantive += 1
    if substantive < 2:
        return False

    if dot_leader_hits >= 2:
        return True

    # Otherwise check page-number monotonicity within each numbering stream
    def _mono_ratio(nums: list[int]) -> float:
        if len(nums) < 2:
            return 1.0
        ok = sum(1 for a, b in zip(nums, nums[1:]) if b >= a)
        return ok / (len(nums) - 1)

    arabic_nums = [pg for _, pg, _, k in entries if k == "arabic"]
    roman_nums = [pg for _, pg, _, k in entries if k == "roman"]
    if len(arabic_nums) >= 2 and _mono_ratio(arabic_nums) >= 0.70:
        return True
    if len(roman_nums) >= 3 and _mono_ratio(roman_nums) >= 0.70:
        return True
    return False


def parse_printed_toc_page(
    lines: Sequence[TocLine],
) -> tuple[bool, list[tuple[str, int, float, Literal["arabic", "roman"]]]]:
    """Detect whether a page is a printed TOC page and extract (title, printed_page, x0, kind)."""
    rows = merge_horizontal_toc_bands(lines)
    has_header = False
    dot_leader_hits = 0
    entries: list[tuple[str, int, float, Literal["arabic", "roman"]]] = []
    pending: tuple[str, float, float] | None = None

    for text, x0, y0 in rows:
        clean = re.sub(r"\s+", " ", text).strip()
        if not clean:
            continue
        if TOC_HEADER_RE.match(clean):
            has_header = True
            pending = None
            continue
        # Ignore isolated page numbers in header/footer strips (covers y~0.88 folios)
        if (_PURE_NUM_RE.match(clean) or parse_roman_numeral(clean) is not None) and (
            y0 <= 0.10 or y0 >= 0.85
        ):
            continue
        if _DOT_LEADER_RE.search(clean):
            dot_leader_hits += 1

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
            roman_val = parse_roman_numeral(roman_raw)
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
                if not has_leader and roman_raw == "I" and re.search(r"[A-Za-z]$", title):
                    continue
                entries.append((title, roman_val, entry_x0, "roman"))
                continue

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

    if has_header and len(entries) >= 2:
        is_toc = True
    elif not has_header:
        is_toc = _passes_headerless_toc_guard(entries, dot_leader_hits)
    else:
        is_toc = False
    return is_toc, entries


def assign_indent_levels(
    entries: list[tuple[str, int, float]],
    detect_heading_level_fn: Callable[[str], int | None] | None = None,
) -> list[tuple[int, str, int]]:
    """Combine scholarly numbering rules with adaptive horizontal indentation clustering.

    Uses a 0.016 normalized gap threshold with cluster centroids so compact academic
    indents (e.g. 0.122 / 0.151 / 0.179) preserve all 3 hierarchy levels.
    """
    if not entries:
        return []
    xs = sorted(x for _, _, x in entries)
    clusters: list[list[float]] = []
    for x in xs:
        if not clusters or (x - clusters[-1][-1]) > 0.016:
            clusters.append([x])
        else:
            clusters[-1].append(x)
    buckets = [sum(c) / len(c) for c in clusters]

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
            explicit = detect_heading_level_fn(title) if detect_heading_level_fn else None
            if explicit is not None:
                lvl = max(explicit, indent_lvl) if (x0 - base_x) > 0.018 else explicit
            else:
                lvl = indent_lvl
        out.append((lvl, title[:80], printed_pg))
    return out


def _pick_best_offset(
    folio_votes: Counter[int],
    title_votes: Counter[int],
) -> tuple[int, int]:
    """Select offset maximizing weighted votes (title hits weighted 2x), breaking ties by title hits."""
    all_keys = set(folio_votes) | set(title_votes)
    if not all_keys:
        return 0, 0
    best = max(
        all_keys,
        key=lambda off: (folio_votes[off] + title_votes[off] * 2, title_votes[off], -abs(off)),
    )
    total_votes = folio_votes[best] + title_votes[best]
    return best, total_votes


def _extract_title_match_candidates(entries: list[tuple[int, str, int]], limit: int = 12) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for _, title, printed_pg in entries:
        norm = normalize_for_match(title)
        # Skip short ambiguous words like "Text" or "Part" for offset anchor voting
        if len(norm) < 4:
            continue
        out.append((norm, printed_pg))
        if len(out) >= limit:
            break
    return out


def estimate_arabic_offset(
    pages_by_num: dict[int, Sequence[TocLine]],
    toc_pages: set[int],
    entries: list[tuple[int, str, int]],
    page_count: int,
) -> tuple[int, int]:
    """Estimate PDF page = arabic printed page + offset; returns (offset, vote_count)."""
    folio_votes: Counter[int] = Counter()
    title_votes: Counter[int] = Counter()
    max_toc_page = max(toc_pages) if toc_pages else 0

    for pnum, lines in pages_by_num.items():
        if pnum in toc_pages or pnum <= max_toc_page:
            continue
        for ln in lines:
            y0, y1 = ln.bbox[1], ln.bbox[3]
            if y0 > 0.12 and y1 < 0.85:
                continue
            txt = ln.text.strip()
            if _PURE_NUM_RE.fullmatch(txt):
                printed = int(txt)
                cand_off = pnum - printed
                if -5 <= cand_off <= max(80, page_count):
                    folio_votes[cand_off] += 1

    # Match early informative TOC entry titles against top half of body pages
    sample_entries = _extract_title_match_candidates(entries, limit=12)
    for norm_title, printed_pg in sample_entries:
        for pnum, lines in pages_by_num.items():
            if pnum in toc_pages or pnum <= max_toc_page:
                continue
            top_lines = [ln for ln in lines if ln.bbox[1] <= 0.55 and ln.text.strip()]
            norm_lines = [normalize_for_match(ln.text) for ln in top_lines]
            norm_joined = normalize_for_match(" ".join(ln.text for ln in top_lines[:6]))
            # Match either a single top line or a wrapped title across first few lines
            hit = any(
                norm_title in lt or (len(lt) >= 6 and lt in norm_title and len(lt) >= len(norm_title) * 0.55)
                for lt in norm_lines
            ) or (len(norm_title) >= 8 and norm_title in norm_joined)
            if hit:
                cand_off = pnum - printed_pg
                if -5 <= cand_off <= max(80, page_count):
                    title_votes[cand_off] += 1

    if folio_votes or title_votes:
        return _pick_best_offset(folio_votes, title_votes)

    if entries and max_toc_page > 0 and entries[0][2] <= max_toc_page:
        return max_toc_page, 0
    return 0, 0


def estimate_roman_offset(
    pages_by_num: dict[int, Sequence[TocLine]],
    toc_pages: set[int],
    roman_entries: list[tuple[int, str, int]],
    first_body_pdf_page: int | None,
    page_count: int,
) -> tuple[int, int]:
    """Estimate PDF page = roman printed page + offset for front matter; returns (offset, vote_count)."""
    if not roman_entries:
        return 0, 0
    upper_bound = (
        first_body_pdf_page
        if first_body_pdf_page is not None and first_body_pdf_page > 1
        else min(page_count, max(40, max(pg for _, _, pg in roman_entries) + 15))
    )
    folio_votes: Counter[int] = Counter()
    title_votes: Counter[int] = Counter()

    for pnum, lines in pages_by_num.items():
        if pnum in toc_pages or pnum > upper_bound:
            continue
        for ln in lines:
            y0, y1 = ln.bbox[1], ln.bbox[3]
            if y0 > 0.12 and y1 < 0.85:
                continue
            val = parse_roman_numeral(ln.text.strip())
            if val is not None:
                cand_off = pnum - val
                if -2 <= cand_off <= upper_bound:
                    folio_votes[cand_off] += 1

    for norm_title, roman_pg in _extract_title_match_candidates(roman_entries, limit=8):
        for pnum, lines in pages_by_num.items():
            if pnum in toc_pages or pnum > upper_bound:
                continue
            top_text = " ".join(ln.text for ln in lines if ln.bbox[1] <= 0.45)
            if norm_title in normalize_for_match(top_text):
                cand_off = pnum - roman_pg
                if -2 <= cand_off <= upper_bound:
                    title_votes[cand_off] += 1

    if folio_votes or title_votes:
        return _pick_best_offset(folio_votes, title_votes)

    if first_body_pdf_page is not None and first_body_pdf_page > 1:
        max_roman = max(pg for _, _, pg in roman_entries)
        return max(0, first_body_pdf_page - max_roman - 1), 0
    return 0, 0


def build_printed_toc_from_pages(
    pages_by_num: dict[int, Sequence[TocLine]],
    page_count: int,
    *,
    doc_slot: str = "primary",
    detect_heading_level_fn: Callable[[str], int | None] | None = None,
    build_toc_tree_fn: Callable[[list, int], list[TocNode]],
    scan_limit: int = 25,
    require_verified_offset: bool = False,
) -> tuple[TocDocument, int, bool]:
    """Parse printed TOC pages from normalized TocLine mapping and build a nested TocDocument.

    Returns (toc_doc, arabic_offset, verified).
    """
    if page_count <= 0 or not pages_by_num:
        return TocDocument(doc_slot=doc_slot, nodes=[]), 0, False

    toc_pages: set[int] = set()
    raw_entries_with_kind: list[tuple[str, int, float, Literal["arabic", "roman"]]] = []
    for pnum in sorted(pages_by_num):
        if pnum > scan_limit:
            continue
        is_toc, page_entries = parse_printed_toc_page(pages_by_num[pnum])
        if is_toc:
            toc_pages.add(pnum)
            raw_entries_with_kind.extend(page_entries)

    if len(raw_entries_with_kind) < 2:
        return TocDocument(doc_slot=doc_slot, nodes=[]), 0, False

    raw_base = [(t, pg, x0) for t, pg, x0, _ in raw_entries_with_kind]
    leveled_all = assign_indent_levels(raw_base, detect_heading_level_fn=detect_heading_level_fn)
    kinds = [kind for _, _, _, kind in raw_entries_with_kind]

    arabic_leveled = [item for item, k in zip(leveled_all, kinds) if k == "arabic"]
    roman_leveled = [item for item, k in zip(leveled_all, kinds) if k == "roman"]

    arabic_offset, arabic_votes = (
        estimate_arabic_offset(pages_by_num, toc_pages, arabic_leveled, page_count)
        if arabic_leveled
        else (0, 0)
    )
    first_body_pdf: int | None = None
    if arabic_leveled:
        first_body_pdf = max(1, min(page_count, arabic_leveled[0][2] + arabic_offset))

    roman_offset, roman_votes = estimate_roman_offset(
        pages_by_num, toc_pages, roman_leveled, first_body_pdf, page_count
    )

    verified = (arabic_votes >= 2) if arabic_leveled else (roman_votes >= 1)
    if require_verified_offset and not verified:
        return TocDocument(doc_slot=doc_slot, nodes=[]), arabic_offset, False

    mapped_rows: list[list] = []
    prev_pdf_page = 1
    body_floor = max(1, (max(toc_pages) + 1) if toc_pages else 1)
    for (lvl, title, printed_pg), kind in zip(leveled_all, kinds):
        if kind == "roman":
            pdf_page = printed_pg + roman_offset
            max_roman_pdf = (
                max(1, first_body_pdf - 1)
                if first_body_pdf is not None and first_body_pdf > 1
                else page_count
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

    nodes = build_toc_tree_fn(mapped_rows, page_count)
    return TocDocument(doc_slot=doc_slot, nodes=nodes), arabic_offset, verified
