"""Read-only geometric semantic reflow builder for text-layer and OCR PDF pages."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, replace
from typing import Callable, Literal

from app.citation_text import fold_text
from app.ingest.printed_toc import TOC_HEADER_RE, TocLine, parse_printed_toc_page
from app.ingest.reading_order import DOT_LEADER, line_bands, reading_columns
from app.schemas.bookpack import InlineStyleSpan, PageBlock, PageData, ReflowBlock, ReflowPage

PageRole = Literal["body", "copyright", "toc", "abbreviations", "frontmatter_sparse"]

_CJK_OR_PUNCT_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af，。！？；：、（）「」『』〔〕【】《》“”‘’—…·]"
)
_SENTENCE_END_RE = re.compile(r"[。！？.!?…]+(?:[」』”’）)\]]+)?\s*$")
_END_WITH_NOTE_RE = re.compile(
    r"""([。！？.!?…]+)["'”’」』）)\]】]*(?:\s*(?:〔\d{1,3}〕|\[\d{1,3}\]|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|(\d{1,2})))?\s*$"""
)
_ABBREV_END_RE = re.compile(
    r"\b(?:e\.g|i\.e|cf|etc|pp|p|vol|vols|no|nos|ed|eds|trans|rev|enl|ch|sec|fig|art|st|dr|mr|mrs|ms|prof|vs|ca|fl|op|cit|ibid|inc|co|ltd)\.$",
    re.IGNORECASE,
)
_DECIMAL_END_RE = re.compile(r"\d\.\d{1,2}\s*$")
_HYPHEN_CHARS = "-\u00ad\u2010\u2011\u00ac"
_UNICODE_HYPHEN_WORD_END_RE = re.compile(rf"([^\W\d_]+)[{_HYPHEN_CHARS}]$")
_SOFT_HYPHEN_END_RE = re.compile(r"\u00ad$")
_GERMAN_SUSPENDED_CONJ_RE = re.compile(
    r"^(?:und|oder|bzw\.?|sowie|wie|resp\.?|als)(?:\b|$)",
    re.IGNORECASE,
)
_COMPOUND_HYPHEN_PREFIXES = frozenset(
    {
        "two",
        "three",
        "four",
        "self",
        "non",
        "anti",
        "meta",
        "pseudo",
        "quasi",
        "proto",
        "neo",
        "counter",
        "multi",
        "semi",
        "half",
        "well",
        "ill",
        "first",
        "second",
        "third",
        "pre",
        "post",
        "trans",
        # 常见德文硬复合前缀
        "subjekt",
        "objekt",
        "nicht",
        "vor",
        "nach",
        "ur",
        "ost",
        "west",
        "nord",
        "süd",
        "sued",
        "grund",
        "haupt",
        "neben",
        "einzel",
        "gesamt",
        "doppel",
        "halb",
    }
)
_FOOTNOTE_PREFIX_RE = re.compile(
    r"^(?:[*\u2020\u2021\u2460-\u2473]|〔\d+〕|\[\d+\]|\(\d+\)|\d{1,3}[.、\s])"
)
_PAGE_NUMBER_ONLY_RE = re.compile(r"^(?:-?\s*\d{1,4}\s*-?|[ivxlcdm]+)$", re.IGNORECASE)
_ROMAN_OCR_HEADER_RE = re.compile(
    r"^(?:[ivxlcdm]{1,7}|[×x][ivl]{1,4}|[ivx]{1,4}[il1]{1,3}|vili)$",
    re.IGNORECASE,
)

_MARGIN_RE = re.compile(
    r"(?:"
    r"(?:AA|Ak\.?|GA|GW|SW|TWA|HW|KSA|Hua|KrV|KpV|KU)\s*(?:[IVXLCDM]+|\d{1,2})(?:[/.,:\s-]+\d{1,4}[a-z]?)*"
    r"|原\s*\d+(?:\s*[/\-–—]\s*\d+)?"
    r"|[AB]\s*(?:\d{1,4}[ivxlcdm]*|[ivxlcdm]+)(?:\s*/\s*[AB]\s*(?:\d{1,4}[ivxlcdm]*|[ivxlcdm]+))?"
    r"|\d{2,4}[a-e]\d?"
    r"|[ivxlcdm]+"
    r")",
    re.IGNORECASE,
)
_DOTTED_MARGIN_RE = re.compile(r"^\d{1,4}\.$")
_APPARATUS_ENTRY_RE = re.compile(r"(?:^|\s)\d{1,3}(?:[-–—]\d{1,3})?\s+[^\s\]]{1,24}\]")
_APPARATUS_ENTRY_HEAD_RE = re.compile(r"^(\d{1,3})(?:[-–—](\d{1,3}))?\s+[^\]]{1,28}\]")
_APPARATUS_INLINE_SPLIT_RE = re.compile(r"(?<=\S)\s+(?=\d{1,3}(?:[-–—]\d{1,3})?\s+[^\]]{1,28}\])")
_NOTE_RULE_START_RE = re.compile(
    r"^(?:\d{1,3}[.)\s]|\d{1,3}(?:[-–—]\d{1,3})?\s+[^\s\]]{1,24}\]|['\"»«⁰¹²³⁴⁵⁶⁷⁸⁹†*\u2460-\u2473])"
)
_INDENTED_NOTE_START_RE = re.compile(
    r"^(?:['\"’]?\s*(?:\d{1,3}\s*)?[»«“\"])|^(?:[¹²³⁴⁵⁶⁷⁸⁹⁰†*\u2460-\u2473])"
)
_CHAPTER_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇节编部卷]|(?:Chapter|Part|Book|Kapitel|Teil)\s+"
    r"|§|[一二三四五六七八九十]+[、.]|[IVXLCDM]+[.、\s]|\d+(?:\.\d+)*[、.\s])",
    re.IGNORECASE,
)
_NUMBERED_SECTION_RE = re.compile(r"^\d{1,2}\.\d{1,2}(?:\.\d{1,2})?\s+\S")
_INDEPENDENT_HEADING_START_RE = re.compile(
    r"^(?:[IVXLC]{1,5}\.\s+\S|[A-Z]\.\s+\S|\d{1,2}(?:\.\d{1,2})*\.?\s+\S|§\s*\d+)"
)
_EXPLICIT_HEADER_PREFIX_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇节编部卷]"
    r"|(?:Chapter|Part|Book|Kapitel|Teil)\s+(?:One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|[IVXLCDM]+|\d+)\b"
    r"|(?:Preface|Introduction|Conclusion|Acknowledgments|Acknowledgements|Note on Sources)\b"
    r"|导论|引言|序论|前言|导言|致谢|结论|结语)",
    re.IGNORECASE,
)


def _starts_independent_heading(text: str) -> bool:
    """Return True when a heading line starts a new numbered/titled section rather than wrapping the previous one."""
    s = text.strip()
    if not s:
        return False
    return bool(_INDEPENDENT_HEADING_START_RE.match(s) or _EXPLICIT_HEADER_PREFIX_RE.match(s))
_TOC_LINE_END_RE = re.compile(
    r"(?:,\s*(?:\d{1,4}|[ivxlcdm]{1,6}|SIS)|(?:\.\s*){4,}\s*(?:\d+|[ivxlcdm]+)|…{3,}\s*(?:\d+|[ivxlcdm]+)|\s\d{1,4})\s*$",
    re.IGNORECASE,
)
_ABBR_ENTRY_START_RE = re.compile(r"^(?:A/B|[A-Z][A-Za-z./]{0,6})\s+[A-ZÀ-Ö]")
_COPYRIGHT_SIGNALS = (
    "copyright",
    "all rights reserved",
    "isbn",
    "library of congress",
    "cataloging-in-publication",
    "printed in",
    "british library",
    "reproduced, in whole or in part",
    "university press",
)


@dataclass(frozen=True)
class _Line:
    block_id: str
    kind: str
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    sublines: int = 1
    trimmed: bool = False
    numbered_header: bool = False
    source_block_ids: tuple[str, ...] = ()
    inline_styles: tuple[InlineStyleSpan, ...] = ()

    @property
    def all_block_ids(self) -> tuple[str, ...]:
        if self.source_block_ids:
            return self.source_block_ids
        return (self.block_id,) if self.block_id else ()

    @property
    def box(self) -> tuple[float, float, float, float]:
        return self.x0, self.y0, self.x1, self.y1

    @property
    def mid(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def height(self) -> float:
        return max(0.001, (self.y1 - self.y0) / max(1, self.sublines))

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)


def _norm_title(text: str) -> str:
    return re.sub(r"[\s·•\-—–:：()（）\[\]]+", "", text).lower()


def join_hyphenated_text(left: str, right: str) -> tuple[str, int, bool]:
    """Join two physical lines/fragments safely, supporting German umlauts/soft hyphens/suspended compounds."""
    a = left.rstrip()
    b = right.lstrip()
    if not a:
        return b, 0, False
    if not b:
        return a, len(a), False
    # Soft hyphen (U+00AD) is always an invisible break hint -> strip & join directly.
    if _SOFT_HYPHEN_END_RE.search(a) and b[0].isalpha():
        base = a[:-1]
        return base + b, len(base), True
    m = _UNICODE_HYPHEN_WORD_END_RE.search(a)
    if m and b[0].isalpha():
        word = m.group(1)
        # German suspended hyphen compound (e.g., "Vor-" + "und Nachsatz") -> keep hyphen + space.
        if _GERMAN_SUSPENDED_CONJ_RE.match(b):
            return f"{a} {b}", len(a) + 1, False
        prefix = word.lower()
        # Preserve hyphen for acronyms, hard compound prefixes, and capitalized continuations (e.g., Subjekt-Objekt, Kant-Forschung).
        if (
            (len(word) >= 2 and word.isupper())
            or prefix in _COMPOUND_HYPHEN_PREFIXES
            or not b[0].islower()
        ):
            return a + b, len(a), False
        base = a[:-1]
        return base + b, len(base), True
    if _CJK_OR_PUNCT_RE.match(a[-1]) or _CJK_OR_PUNCT_RE.match(b[0]):
        return a + b, len(a), False
    return f"{a} {b}", len(a) + 1, False


def _join_lines(left: str, right: str) -> str:
    merged, _, _ = join_hyphenated_text(left, right)
    return merged


def _join_block_lines(parts: list[str]) -> str:
    merged = parts[0]
    for nxt in parts[1:]:
        merged = _join_lines(merged, nxt)
    return merged


def _ends_sentence(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    if _ABBREV_END_RE.search(s) or _DECIMAL_END_RE.search(s):
        return False
    if _SENTENCE_END_RE.search(s):
        return True
    m = _END_WITH_NOTE_RE.search(s)
    if not m:
        return False
    bare_num = m.group(2)
    if bare_num is not None:
        # Avoid falsely treating "p. 2" or "No. 3" as end-of-sentence superscript.
        before = s[: m.start(2)].rstrip()
        if _ABBREV_END_RE.search(before):
            return False
    return True


def _union_bbox(lines: list[_Line]) -> list[float]:
    return [
        round(min(ln.x0 for ln in lines), 4),
        round(min(ln.y0 for ln in lines), 4),
        round(max(ln.x1 for ln in lines), 4),
        round(max(ln.y1 for ln in lines), 4),
    ]


def _percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return ordered[idx]


def _page_stats(lines: list[_Line]) -> tuple[float, float, float, float, float]:
    main = [ln for ln in lines if ln.y0 > 0.075 and ln.y1 < 0.905] or lines
    upper = [ln for ln in main if ln.y0 < 0.45 and ln.kind != "footnote"]
    heights = [ln.height for ln in main]
    body_h = statistics.median(heights)
    if upper and any(ln.y0 >= 0.45 and _FOOTNOTE_PREFIX_RE.match(ln.text) for ln in main):
        body_h = max(body_h, _percentile([ln.height for ln in upper], 0.35))
    mad_h = statistics.median(abs(h - body_h) for h in heights) if len(heights) > 1 else 0.0
    wide = (
        [ln for ln in main if ln.width >= 0.28 and len(ln.text) >= 8]
        or [ln for ln in main if ln.width >= 0.28]
        or main
    )
    body_x0 = _percentile([ln.x0 for ln in wide], 0.15)
    body_x1 = _percentile([ln.x1 for ln in wide], 0.85)
    gaps = [
        b.y0 - a.y1
        for a, b in zip(main, main[1:])
        if 0 <= b.y0 - a.y1 < body_h * 1.5
    ]
    if not gaps:
        center_gaps = [
            (b.mid - a.mid) - body_h
            for a, b in zip(main, main[1:])
            if 0 < (b.mid - a.mid) < body_h * 2.2
        ]
        line_gap = max(0.002, statistics.median(center_gaps)) if center_gaps else body_h * 0.5
    else:
        line_gap = statistics.median(gaps)
    return body_h, mad_h, body_x0, body_x1, line_gap


def _fit_column_baselines(
    lines: list[_Line],
    body_x0: float,
    body_x1: float,
) -> tuple[Callable[[float], float], Callable[[float], float]]:
    """Fit linear left(y) and right(y) margins via robust Theil-Sen median slope for skewed scans."""
    width = max(0.05, body_x1 - body_x0)
    wide_left = [
        ln
        for ln in lines
        if ln.width >= width * 0.45 and abs(ln.x0 - body_x0) <= 0.022
    ]
    wide_right = [
        ln
        for ln in lines
        if ln.width >= width * 0.45 and abs(ln.x1 - body_x1) <= 0.025
    ]

    def _fit_edge(samples: list[_Line], attr: str, fallback: float) -> Callable[[float], float]:
        if len(samples) < 6:
            return lambda _y: fallback
        ys = [ln.mid for ln in samples]
        if max(ys) - min(ys) < 0.25:
            return lambda _y: fallback
        slopes: list[float] = []
        for i in range(len(samples)):
            yi = samples[i].mid
            xi = getattr(samples[i], attr)
            for j in range(i + 1, len(samples)):
                dy = samples[j].mid - yi
                if abs(dy) < 0.08:
                    continue
                slope = (getattr(samples[j], attr) - xi) / dy
                if abs(slope) <= 0.08:
                    slopes.append(slope)
        if len(slopes) < 4:
            return lambda _y: fallback
        b = statistics.median(slopes)
        a = statistics.median(getattr(ln, attr) - b * ln.mid for ln in samples)
        return lambda y: a + b * y

    return _fit_edge(wide_left, "x0", body_x0), _fit_edge(wide_right, "x1", body_x1)


def _toc_hit(text: str, titles: set[str]) -> bool:
    norm = _norm_title(text)
    return norm in titles or (len(norm) >= 4 and any(norm in t for t in titles))


def _slice_block_styles(
    raw_text: str,
    styles: list[InlineStyleSpan] | None,
    row_slices: list[tuple[int, int]],
) -> list[tuple[InlineStyleSpan, ...]]:
    """Map block-level style spans onto whitespace-folded physical line slices."""
    if not styles:
        return [() for _ in row_slices]
    out: list[tuple[InlineStyleSpan, ...]] = []
    for line_start, line_end in row_slices:
        # Rebuild exact offset map from raw line characters to " ".join(split()) output
        raw_seg = raw_text[line_start:line_end]
        char_map: list[int] = []
        in_ws = False
        started = False
        for rel_i, ch in enumerate(raw_seg):
            if ch.isspace():
                if started and not in_ws:
                    char_map.append(-1)  # placeholder for single space
                in_ws = True
            else:
                started = True
                in_ws = False
                char_map.append(line_start + rel_i)
        while char_map and char_map[-1] == -1:
            char_map.pop()
        if not char_map:
            out.append(())
            continue
        folded_spans: list[InlineStyleSpan] = []
        # Map each raw offset that survives folding
        for sp in styles:
            if sp.end <= line_start or sp.start >= line_end:
                continue
            first_idx: int | None = None
            last_idx: int | None = None
            for fi, orig_pos in enumerate(char_map):
                if orig_pos >= 0 and sp.start <= orig_pos < sp.end:
                    if first_idx is None:
                        first_idx = fi
                    last_idx = fi + 1
            if first_idx is not None and last_idx is not None and last_idx > first_idx:
                folded_spans.append(InlineStyleSpan(start=first_idx, end=last_idx, style=sp.style))
        out.append(tuple(folded_spans))
    return out


def _join_styled_lines(
    items: list[tuple[str, tuple[InlineStyleSpan, ...]]],
) -> tuple[str, list[InlineStyleSpan]]:
    """Join lines using join_hyphenated_text and accurately shift InlineStyleSpan offsets."""
    if not items:
        return "", []
    text, cur_styles = items[0][0], list(items[0][1])
    for nxt_txt, nxt_styles in items[1:]:
        left_r = text.rstrip()
        right_l = nxt_txt.lstrip()
        lead_trim = len(nxt_txt) - len(right_l)
        merged, right_off, hyphen_dropped = join_hyphenated_text(text, nxt_txt)
        left_cap = max(0, len(left_r) - (1 if hyphen_dropped else 0))
        shifted: list[InlineStyleSpan] = []
        for sp in cur_styles:
            s = max(0, min(left_cap, sp.start))
            e = max(s, min(left_cap, sp.end))
            if e > s:
                shifted.append(InlineStyleSpan(start=s, end=e, style=sp.style))
        for sp in nxt_styles:
            s = max(0, sp.start - lead_trim) + right_off
            e = min(len(right_l), max(0, sp.end - lead_trim)) + right_off
            s = max(0, min(len(merged), s))
            e = max(s, min(len(merged), e))
            if e > s:
                shifted.append(InlineStyleSpan(start=s, end=e, style=sp.style))
        text = merged
        cur_styles = shifted
    cur_styles.sort(key=lambda sp: (sp.start, sp.end, sp.style))
    return text, cur_styles


def _to_lines(blocks: list[PageBlock], markers: list[tuple[float, float, str]]) -> list[_Line]:
    raw: list[_Line] = []
    for blk in blocks:
        raw_lines = blk.text.splitlines()
        non_empty: list[tuple[str, int, int]] = []
        cursor = 0
        for ln in raw_lines:
            ln_len = len(ln)
            folded = " ".join(ln.split())
            if folded:
                non_empty.append((folded, cursor, cursor + ln_len))
            cursor += ln_len + 1
        parts = [item[0] for item in non_empty]
        row_spans = [(item[1], item[2]) for item in non_empty]
        if not parts or len(blk.bbox) < 4 or blk.kind == "header_footer":
            continue
        per_row_styles = _slice_block_styles(blk.text, blk.inline_styles, row_spans)
        x0, y0, x1, y1 = blk.bbox[:4]
        step = (y1 - y0) / len(parts)
        start, stop = 0, len(parts)
        has_leader = bool(DOT_LEADER.search(blk.text))
        # Rescue wide merged blocks holding only left line numbers + right manuscript page markers (e.g. "25\n15.")
        if (
            not has_leader
            and len(parts) <= 2
            and (x1 - x0) >= 0.65
            and all(_DOTTED_MARGIN_RE.fullmatch(p) or p.isdecimal() for p in parts)
        ):
            for i, part in enumerate(parts):
                markers.append((y0 + i * step, y0 + (i + 1) * step, part))
            continue
        if not has_leader and len(parts) > 1 and all(_MARGIN_RE.fullmatch(p) for p in parts):
            for i, part in enumerate(parts):
                markers.append((y0 + i * step, y0 + (i + 1) * step, part))
            continue
        while not has_leader and start < stop - 1 and _MARGIN_RE.fullmatch(parts[start]):
            markers.append((y0 + start * step, y0 + (start + 1) * step, parts[start]))
            start += 1
        while not has_leader and stop > start + 1 and _MARGIN_RE.fullmatch(parts[stop - 1]):
            stop -= 1
            markers.append((y0 + stop * step, y0 + (stop + 1) * step, parts[stop]))
        trimmed = start > 0 or stop < len(parts)
        rows = parts[start:stop]
        kept_styles = per_row_styles[start:stop]
        if len(rows) > 1 and sum(bool(DOT_LEADER.search(p)) for p in rows) >= 2:
            for i, part in enumerate(rows, start):
                raw.append(
                    _Line(
                        blk.block_id,
                        blk.kind,
                        part,
                        x0,
                        y0 + i * step,
                        x1,
                        y0 + (i + 1) * step,
                        source_block_ids=(blk.block_id,),
                        inline_styles=per_row_styles[i],
                    )
                )
            continue
        # Preserve row-wise reading order inside multi-column critical apparatus blocks
        if (
            (blk.kind == "footnote" or y0 >= 0.72)
            and bool(_APPARATUS_ENTRY_RE.search(blk.text))
            and (len(rows) > 1 or bool(_APPARATUS_INLINE_SPLIT_RE.search(rows[0])))
        ):
            for i, part in enumerate(rows, start):
                row_styles = per_row_styles[i]
                split_points = [0] + [m.start() for m in _APPARATUS_INLINE_SPLIT_RE.finditer(part)]
                split_ends = [m.end() for m in _APPARATUS_INLINE_SPLIT_RE.finditer(part)] + [len(part)]
                if len(split_points) == 1:
                    raw.append(
                        _Line(
                            blk.block_id,
                            "footnote",
                            part,
                            x0,
                            y0 + i * step,
                            x1,
                            y0 + (i + 1) * step,
                            source_block_ids=(blk.block_id,),
                            inline_styles=row_styles,
                        )
                    )
                else:
                    row_len = max(1, len(part))
                    span_w = x1 - x0
                    for seg_s, seg_e in zip(split_points, split_ends):
                        raw_seg = part[seg_s:seg_e]
                        lead_ws = len(raw_seg) - len(raw_seg.lstrip())
                        seg_txt = raw_seg.strip()
                        if not seg_txt:
                            continue
                        adj_s = seg_s + lead_ws
                        adj_e = adj_s + len(seg_txt)
                        seg_styles: list[InlineStyleSpan] = []
                        for sp in row_styles:
                            ov_s = max(adj_s, sp.start)
                            ov_e = min(adj_e, sp.end)
                            if ov_e > ov_s:
                                seg_styles.append(
                                    InlineStyleSpan(
                                        start=ov_s - adj_s,
                                        end=ov_e - adj_s,
                                        style=sp.style,
                                    )
                                )
                        seg_x0 = x0 + span_w * (adj_s / row_len)
                        seg_x1 = x0 + span_w * (adj_e / row_len)
                        raw.append(
                            _Line(
                                blk.block_id,
                                "footnote",
                                seg_txt,
                                seg_x0,
                                y0 + i * step,
                                max(seg_x0 + 0.005, seg_x1),
                                y0 + (i + 1) * step,
                                source_block_ids=(blk.block_id,),
                                inline_styles=tuple(seg_styles),
                            )
                        )
            continue
        txt, merged_styles = _join_styled_lines(list(zip(rows, kept_styles)))
        count = len(rows)
        numbered = any(p.isdecimal() for p in rows) or bool(
            count == 1 and blk.kind != "heading" and re.search(r"^\d{2,4}\s+|\s+\d{1,4}$", txt)
        )
        raw.append(
            _Line(
                blk.block_id,
                blk.kind,
                txt,
                x0,
                y0 + start * step,
                x1,
                y0 + stop * step,
                count,
                trimmed,
                numbered,
                source_block_ids=(blk.block_id,),
                inline_styles=tuple(merged_styles),
            )
        )
    return raw


_DECORATED_PAGE_NUM_RE = re.compile(
    r"^(?:[-–—·•*]\s*\d{1,4}\s*[-–—·•*]|第\s*\d{1,4}\s*页|pp?\.\s*\d{1,4})$",
    re.IGNORECASE,
)


def _is_roman_ocr_page_num(text: str) -> bool:
    s = text.strip()
    return bool(s) and bool(
        _PAGE_NUMBER_ONLY_RE.fullmatch(s)
        or _ROMAN_OCR_HEADER_RE.fullmatch(s)
        or _DECORATED_PAGE_NUM_RE.fullmatch(s)
    )


def _clean_lines(raw: list[_Line], titles: set[str], markers: list[tuple[float, float, str]]) -> list[_Line]:
    raw.sort(key=lambda ln: (ln.y0, ln.x0))
    first = raw[0]
    without_number = re.sub(r"^\d+\s*|\s*\d+$", "", first.text)
    title = first.text if not first.text[:1].isdigit() else without_number
    if (
        first.y1 <= 0.16
        and first.sublines <= 2
        and len(first.text) <= 60
        and first.numbered_header
        and not _ends_sentence(first.text)
        and not DOT_LEADER.search(first.text)
        and not _toc_hit(first.text, titles)
        and not _toc_hit(without_number, titles)
        and not _CHAPTER_RE.match(title)
    ):
        raw = raw[1:]
    if not raw:
        return []

    basis = [ln for ln in raw if not ln.trimmed and ln.width >= 0.14] or raw
    body_h, _, left, right, _ = _page_stats(basis)
    kept: list[_Line] = []
    has_leaders = any(DOT_LEADER.search(row.text) for row in raw)
    # Precompute non-folio vertical extent for strict bottom folio filtering (y in [0.860, 0.905))
    non_folio_rows = [
        r
        for r in raw
        if not (r.y0 >= 0.860 and _is_roman_ocr_page_num(r.text) and r.width <= 0.12)
        and not ((r.x1 <= 0.025 or r.x0 >= 0.975) and r.width <= 0.022 and len(r.text.strip()) <= 2)
    ]
    max_non_folio_y1 = max((r.y1 for r in non_folio_rows), default=0.0)

    for ln in raw:
        txt_strip = ln.text.strip()
        # Drop extreme gutter scan speck artifacts (e.g. "ί", "ι", "<", "1" at x < 0.02)
        if (
            (ln.x1 <= 0.025 or ln.x0 >= 0.975)
            and ln.width <= 0.022
            and len(txt_strip) <= 2
            and not (txt_strip.isdigit() and len(txt_strip) >= 2)
        ):
            continue
        # 边码豁免：先于页眉/页脚坐标带过滤识别学术边码（AA/GA/GW/B131 等），防止靠近顶底缘被误删
        outside = ln.x0 >= right - 0.008 or ln.x1 <= left + 0.008
        small = (ln.x0 >= right or ln.x1 <= left) and ln.height <= body_h * 0.88
        is_dotted_margin = bool(
            outside and ln.width < 0.08 and _DOTTED_MARGIN_RE.fullmatch(txt_strip)
        )
        if is_dotted_margin:
            markers.append((ln.y0, ln.y1, txt_strip))
            continue
        if (
            outside
            and ln.width < 0.16
            and not DOT_LEADER.search(ln.text)
            and not (has_leaders and _PAGE_NUMBER_ONLY_RE.fullmatch(ln.text))
            and (
                _MARGIN_RE.fullmatch(txt_strip)
                or (
                    small
                    and not _FOOTNOTE_PREFIX_RE.match(ln.text)
                    and not re.search(r"[()（）〔〕\[\]:：]", ln.text)
                )
            )
        ):
            markers.append((ln.y0, ln.y1, txt_strip))
            continue
        if ln.y0 >= 0.905 and (
            _is_roman_ocr_page_num(ln.text) or (len(ln.text) <= 28 and ln.height <= body_h * 1.05)
        ):
            continue
        # Strict isolated bottom folio filter covering y~0.876–0.897 (e.g. "37", "62", "105", "VII", "V")
        if (
            ln.y0 >= 0.860
            and _is_roman_ocr_page_num(ln.text)
            and ln.width <= 0.12
            and ln.height <= body_h * 1.15
            and (ln.y0 - max_non_folio_y1) >= max(0.012, min(body_h * 0.75, 0.018))
        ):
            continue
        if (
            ln.y1 <= 0.085
            and _norm_title(ln.text) not in titles
            and (
                _is_roman_ocr_page_num(ln.text)
                or (ln is raw[0] and len(ln.text) <= 65 and ln.height <= body_h * 1.1)
                or (
                    ln.y1 <= 0.065
                    and len(ln.text) <= 65
                    and not _ends_sentence(ln.text)
                    and ln.height <= body_h * 1.08
                )
            )
        ):
            continue
        if (
            ln.y0 <= 0.068
            and ln.y1 <= 0.098
            and ln.sublines <= 2
            and ln.width <= 0.14
            and len(ln.text) <= 24
            and ln.height <= body_h * 1.25
            and not _ends_sentence(ln.text)
            and not _CHAPTER_RE.match(ln.text)
            and not _toc_hit(ln.text, titles)
        ):
            continue
        if ln.trimmed and ln.x0 < right and ln.x1 > left:
            ln = replace(ln, x0=max(left, ln.x0), x1=min(right, ln.x1))
        kept.append(ln)
    return kept


def _physical_lines(column: list[_Line]) -> list[_Line]:
    result: list[_Line] = []
    for band in line_bands(column, lambda ln: ln.box, 1):
        leader = any(DOT_LEADER.search(ln.text) for ln in band)
        current = band[0]
        for nxt in band[1:]:
            gap = nxt.x0 - current.x1
            if (
                current.sublines == nxt.sublines == 1
                and gap >= -0.03
                and (gap <= 0.045 or leader)
                and not (
                    current.kind == "footnote"
                    and nxt.kind == "footnote"
                    and _APPARATUS_ENTRY_HEAD_RE.match(nxt.text.strip())
                )
            ):
                kind = current.kind if current.kind == nxt.kind else "paragraph"
                text, joined_styles = _join_styled_lines(
                    [
                        (current.text, current.inline_styles),
                        (nxt.text, nxt.inline_styles),
                    ]
                )
                merged_styles = tuple(joined_styles)
                merged_ids = tuple(dict.fromkeys([*current.all_block_ids, *nxt.all_block_ids]))
                current = _Line(
                    current.block_id,
                    kind,
                    text,
                    *_union_bbox([current, nxt]),
                    source_block_ids=merged_ids,
                    inline_styles=merged_styles,
                )
            else:
                result.append(current)
                current = nxt
        result.append(current)
    return result


def _detect_page_role(
    page: PageData,
    raw_lines: list[_Line],
    kept_lines: list[_Line],
) -> PageRole:
    if not kept_lines:
        return "body"
    raw_text = " ".join(ln.text for ln in raw_lines).lower()
    kept_text = " ".join(ln.text for ln in kept_lines).lower()

    # 1. Copyright / cataloging page
    copyright_hits = sum(1 for sig in _COPYRIGHT_SIGNALS if sig in kept_text)
    if copyright_hits >= 2 and len(kept_lines) <= 45:
        return "copyright"

    # 2. TOC page (with or without dot leaders; shared multi-lingual header & row-pair parser)
    has_toc_header = any(
        TOC_HEADER_RE.match(ln.text.strip())
        for ln in raw_lines[:4]
    )
    toc_end_hits = sum(1 for ln in kept_lines if _TOC_LINE_END_RE.search(ln.text))
    dot_hits = sum(1 for ln in kept_lines if DOT_LEADER.search(ln.text))
    avg_len = sum(len(ln.text) for ln in kept_lines) / max(1, len(kept_lines))
    if (dot_hits >= 2 or has_toc_header) and (toc_end_hits + dot_hits) >= max(2, int(len(kept_lines) * 0.35)):
        return "toc"
    if len(kept_lines) >= 4 and toc_end_hits / len(kept_lines) >= 0.50 and avg_len <= 75:
        return "toc"
    if has_toc_header:
        toc_lines = [TocLine(text=ln.text, bbox=(ln.x0, ln.y0, ln.x1, ln.y1)) for ln in raw_lines]
        is_toc, _ = parse_printed_toc_page(toc_lines)
        if is_toc:
            return "toc"

    # 3. Abbreviations / Note on Sources page
    has_abbr_header = any(
        ("note on sources" in ln.text.lower() or "key to abbreviations" in ln.text.lower())
        for ln in raw_lines[:4]
    )
    abbr_entry_hits = sum(
        1
        for ln in kept_lines
        if "(kgs" in ln.text.lower() or "(ak" in ln.text.lower() or _ABBR_ENTRY_START_RE.match(ln.text)
    )
    if (has_abbr_header and abbr_entry_hits >= 1) or (
        abbr_entry_hits >= 3 and ("cambridge" in raw_text or "kgs" in raw_text)
    ):
        return "abbreviations"

    # 4. Sparse frontmatter (cover, title page, dedication, part divider)
    has_prose_clause = any(
        len(ln.text) >= 40
        and not _EXPLICIT_HEADER_PREFIX_RE.match(ln.text)
        and (
            len(re.findall(r"\b[a-z]{2,}\b", ln.text)) >= 5
            or len(re.findall(r"[\u4e00-\u9fff]", ln.text)) >= 12
        )
        for ln in kept_lines
    )
    if (
        page.page_num <= 25
        and 1 <= len(kept_lines) <= 7
        and not has_prose_clause
        and not any(_ends_sentence(ln.text) for ln in kept_lines)
        and (all(ln.width < 0.70 for ln in kept_lines) or any(ln.height >= 0.05 for ln in kept_lines))
    ):
        return "frontmatter_sparse"

    return "body"


def _resolve_footnote_rule_y(
    kept: list[_Line],
    horizontal_rules: list[tuple[float, float, float]] | None,
) -> float | None:
    """Confirm a left-aligned horizontal divider rule actually introduces footnotes or apparatus."""
    if not horizontal_rules or not kept:
        return None
    for ry, rx0, rx1 in sorted(horizontal_rules, key=lambda item: item[0]):
        span = rx1 - rx0
        if not (0.38 <= ry <= 0.84 and rx0 <= 0.25 and 0.05 <= span <= 0.45):
            continue
        below = [ln for ln in kept if ln.y0 >= ry - 0.005]
        if not below:
            continue
        below.sort(key=lambda ln: (ln.y0, ln.x0))
        first_pair = below[:2]
        if any(
            ln.kind == "footnote"
            or bool(_APPARATUS_ENTRY_RE.search(ln.text))
            or bool(_NOTE_RULE_START_RE.match(ln.text.strip()))
            for ln in first_pair
        ):
            return ry
    return None


def _classify(
    kept: list[_Line],
    titles: set[str],
    body_h: float,
    mad_h: float,
    width: float,
    *,
    is_ocr: bool = False,
    allow_large_heading: bool = True,
    footnote_rule_y: float | None = None,
) -> list[str]:
    roles: list[str] = []
    in_notes = False
    indented_note_x0: float | None = None
    col_left = min((ln.x0 for ln in kept), default=0.0)
    for idx, ln in enumerate(kept):
        if DOT_LEADER.search(ln.text):
            roles.append("entry")
            in_notes = False
            indented_note_x0 = None
            continue
        if footnote_rule_y is not None and ln.y0 >= footnote_rule_y - 0.005:
            in_notes = True
            roles.append("footnote")
            continue
        note_eligible = not ln.trimmed or bool(_FOOTNOTE_PREFIX_RE.match(ln.text))
        is_circled_or_sym_note = bool(re.match(r"^(?:[\u2460-\u2473]|[*\u2020\u2021])\s*\S", ln.text))
        # Continuous indented long footnote (e.g. Timaeus p.45 Greek/German note spanning y=0.43..0.74)
        starts_indented_note = (
            ln.y0 >= 0.40
            and (ln.x0 - col_left) >= 0.015
            and bool(_INDENTED_NOTE_START_RE.match(ln.text.strip()))
        )
        if starts_indented_note:
            indented_note_x0 = ln.x0
            in_notes = True
        elif indented_note_x0 is not None:
            if ln.x0 >= indented_note_x0 - 0.012:
                in_notes = True
            else:
                indented_note_x0 = None
                in_notes = False
        else:
            in_notes = (note_eligible and ln.kind == "footnote") or (
                ln.y0 >= 0.45
                and (
                    (note_eligible and ln.height <= body_h * 0.88 and bool(_FOOTNOTE_PREFIX_RE.match(ln.text)))
                    or (ln.y0 >= 0.68 and is_circled_or_sym_note and ln.height <= body_h * 1.15)
                    or (in_notes and note_eligible and (ln.height <= body_h * 0.92 or ln.kind == "footnote"))
                )
            )
        if in_notes:
            roles.append("footnote")
            continue

        prose = (
            bool(re.search(r"[。！？；]", ln.text))
            or _ends_sentence(ln.text)
            or bool(re.match(r"[，。；：、）」』”’]", ln.text))
            or (
                ln.height < body_h * 1.12
                and not _EXPLICIT_HEADER_PREFIX_RE.match(ln.text)
                and (
                    len(ln.text) >= 36
                    or (len(ln.text) >= 22 and ln.width >= width * 0.80)
                    or (not _CHAPTER_RE.match(ln.text) and ln.width >= width * 0.8 and len(ln.text) >= 12)
                )
            )
        )

        prev_gap = (ln.y0 - kept[idx - 1].y1) if idx > 0 else 0.15
        next_gap = (kept[idx + 1].y0 - ln.y1) if idx + 1 < len(kept) else 0.15
        has_whitespace = prev_gap >= body_h * 0.65 or next_gap >= body_h * 0.65

        if not allow_large_heading or prose:
            large = False
        elif is_ocr:
            large_thr = max(body_h * 1.28, body_h + 2.5 * mad_h)
            large = (
                ln.height >= large_thr
                and ln.sublines <= 2
                and len(ln.text) <= 80
                and not re.search(r"[。！？；，,;]$", ln.text)
                and not re.search(r"[。！？；]", ln.text)
                and (has_whitespace or ln.width <= width * 0.65)
            )
        else:
            large = (
                ln.height >= body_h * 1.18
                and ln.sublines <= 2
                and len(ln.text) <= 80
                and not re.search(r"[。！？；，,;]$", ln.text)
                and not re.search(r"[。！？；]", ln.text)
                and not (len(ln.text) >= 24 and ln.width >= width * 0.85)
            )

        chapter_line = (
            not prose
            and len(ln.text) <= 72
            and ln.height >= body_h * 0.90
            and not _ends_sentence(ln.text)
            and not re.search(r"[。！？；,，()（）\[\]]", ln.text)
            and bool(_EXPLICIT_HEADER_PREFIX_RE.match(ln.text))
        )

        numbered_section_line = (
            bool(_NUMBERED_SECTION_RE.match(ln.text))
            and len(ln.text) <= 140
            and ln.height >= body_h * 0.90
            and not _ends_sentence(ln.text)
            and not re.search(r"[。！？；]", ln.text)
            and (has_whitespace or ln.sublines <= 2)
        )

        standalone_header = (
            allow_large_heading
            and not prose
            and idx == 0
            and len(ln.text) <= 56
            and ln.width <= width * 0.65
            and not _ends_sentence(ln.text)
            and next_gap >= max(body_h * 2.5, 0.06)
        )

        heading = (
            _toc_hit(ln.text, titles)
            or large
            or chapter_line
            or numbered_section_line
            or standalone_header
            or (ln.kind == "heading" and not prose)
        )
        roles.append("heading" if heading else "body")
    return roles


def _expand_multiline_headings(
    kept: list[_Line],
    roles: list[str],
    body_h: float,
    line_gap: float,
    left_fn: Callable[[float], float],
) -> dict[int, int]:
    """Promote 1-2 continuation lines below a heading seed into the same heading group."""
    heading_group: dict[int, int] = {}
    group_counter = 0
    n = len(kept)
    i = 0
    while i < n:
        if roles[i] != "heading":
            i += 1
            continue
        group_counter += 1
        heading_group[i] = group_counter
        # Only expand explicit/sparse/TOC headings, never regular prose lines.
        seed = kept[i]
        max_seed_len = 120 if _NUMBERED_SECTION_RE.match(seed.text) else 72
        if len(seed.text) > max_seed_len or _ends_sentence(seed.text):
            i += 1
            continue
        j = i + 1
        while j < n and (j - i) <= 2:
            if roles[j] == "heading":
                if _starts_independent_heading(kept[j].text):
                    break
                if abs(kept[j].y0 - kept[j - 1].y1) <= max(line_gap * 2.5, body_h * 2.2):
                    heading_group[j] = group_counter
                    j += 1
                    continue
                break
            if roles[j] != "body":
                break
            prev = kept[j - 1]
            cur = kept[j]
            vgap = cur.y0 - prev.y1
            if vgap < -body_h * 0.25 or vgap > max(line_gap * 2.5, body_h * 2.2):
                break
            if len(cur.text) > 64 or _ends_sentence(cur.text) or _CHAPTER_RE.match(cur.text):
                break
            if not (0.78 * prev.height <= cur.height <= 1.38 * prev.height):
                break
            prev_center = (prev.x0 + prev.x1) / 2
            cur_center = (cur.x0 + cur.x1) / 2
            aligned = (
                abs(cur.x0 - prev.x0) <= 0.035
                or abs(cur_center - prev_center) <= 0.035
                or abs(cur.x0 - left_fn(cur.mid)) <= 0.025
            )
            if not aligned:
                break
            next_gap = (kept[j + 1].y0 - cur.y1) if j + 1 < n else 0.15
            prev_is_strong_seed = (
                bool(_EXPLICIT_HEADER_PREFIX_RE.match(seed.text))
                or bool(_NUMBERED_SECTION_RE.match(seed.text))
                or (prev is not seed)
            )
            distinct_below = (
                (j + 1 >= n and len(cur.text) <= 40 and cur.width <= 0.45)
                or (j + 1 < n and next_gap > max(vgap * 1.4, body_h * 1.1))
                or (j + 1 < n and cur.width <= max(prev.width * 0.88, 0.35) and cur.x1 < 0.72)
            )
            if not (prev_is_strong_seed and distinct_below):
                break
            roles[j] = "heading"
            heading_group[j] = group_counter
            j += 1
        i = j
    return heading_group


def _group_toc_column(kept: list[_Line], left_fn: Callable[[float], float]) -> list[tuple[str, list[_Line]]]:
    groups: list[tuple[str, list[_Line]]] = []
    cur_lines: list[_Line] = []
    for idx, ln in enumerate(kept):
        txt = ln.text.strip()
        if idx == 0 and TOC_HEADER_RE.match(txt):
            groups.append(("heading", [ln]))
            continue
        if not cur_lines:
            cur_lines = [ln]
            continue
        prev = cur_lines[-1]
        prev_ended = bool(_TOC_LINE_END_RE.search(prev.text))
        is_part = bool(re.match(r"^(?:Part|Chapter|Book|第\s*[一二三四五六七八九十\d]+[章编部])\b", txt, re.I))
        if prev_ended or is_part or (ln.y0 - prev.y1) > max(prev.height * 1.6, 0.032):
            groups.append(("entry", cur_lines))
            cur_lines = [ln]
        else:
            cur_lines.append(ln)
    if cur_lines:
        groups.append(("entry", cur_lines))
    return groups


def _group_abbreviations_column(kept: list[_Line]) -> list[tuple[str, list[_Line]]]:
    groups: list[tuple[str, list[_Line]]] = []
    cur_role = "body"
    cur_lines: list[_Line] = []
    for idx, ln in enumerate(kept):
        txt = ln.text.strip()
        if idx <= 1 and ("note on sources" in txt.lower() or "abbreviations" in txt.lower()) and not _ends_sentence(txt):
            if cur_lines and cur_role != "heading":
                groups.append((cur_role, cur_lines))
                cur_lines = []
            cur_role = "heading"
            cur_lines.append(ln)
            continue
        if cur_role == "heading":
            groups.append(("heading", cur_lines))
            cur_lines = [ln]
            cur_role = "body"
            continue
        if not cur_lines:
            cur_lines = [ln]
            cur_role = "body"
            continue
        prev = cur_lines[-1]
        gap = ln.y0 - prev.y1
        new_entry = bool(_ABBR_ENTRY_START_RE.match(txt)) or gap > max(prev.height * 1.25, 0.025)
        if new_entry:
            groups.append((cur_role, cur_lines))
            cur_lines = [ln]
        else:
            cur_lines.append(ln)
    if cur_lines:
        groups.append((cur_role, cur_lines))
    return groups


def _extract_table_regions(
    kept: list[_Line],
    page_role: PageRole,
    page_blocks_by_id: dict[str, PageBlock],
) -> tuple[list[ReflowBlock], list[_Line]]:
    """Detect structured multi-column concordance/abbreviation tables before column/heading heuristics.

    Strictly gated (>=3 columns, or >=5 rows of compact 2-column short terms) so ordinary
    2-column academic papers are never misclassified as tables.
    """
    if page_role in ("toc", "copyright") or len(kept) < 4:
        return [], kept

    # Partition vertically using wide prose/heading barriers (width >= 0.50)
    ordered = sorted(kept, key=lambda ln: (ln.y0, ln.x0))
    zones: list[list[_Line]] = []
    cur_zone: list[_Line] = []
    for ln in ordered:
        txt_s = ln.text.strip()
        is_real_heading_barrier = (
            ln.kind == "heading"
            and len(txt_s) >= 8
            and bool(re.search(r"[A-Za-zÄÖÜäöüß\u4e00-\u9fff]{5,}", txt_s))
            and not re.match(r"^(?:Tim|Men|Grg|Phd|Phlb|R)\s+\d", txt_s, re.IGNORECASE)
        )
        is_barrier = ln.width >= 0.50 or is_real_heading_barrier
        if is_barrier:
            if cur_zone:
                zones.append(cur_zone)
                cur_zone = []
        else:
            cur_zone.append(ln)
    if cur_zone:
        zones.append(cur_zone)

    consumed_ids: set[int] = set()
    tables: list[ReflowBlock] = []

    for zone in zones:
        if len(zone) < 3:
            continue
        # Expand narrow multi-line column blocks into per-row cell _Line items
        cells: list[_Line] = []
        for ln in zone:
            orig_blk = page_blocks_by_id.get(ln.block_id)
            if (
                orig_blk is not None
                and ln.width <= 0.36
                and "\n" in orig_blk.text
                and not _ends_sentence(orig_blk.text)
            ):
                sub_rows = [" ".join(s.split()) for s in orig_blk.text.splitlines() if s.strip()]
                lengths = sorted(len(s) for s in sub_rows)
                if (
                    len(sub_rows) >= 2
                    and max(lengths) <= 34
                    and lengths[len(lengths) // 2] <= 22
                ):
                    step = (ln.y1 - ln.y0) / len(sub_rows)
                    for i, s in enumerate(sub_rows):
                        cells.append(
                            _Line(
                                ln.block_id,
                                "paragraph",
                                s,
                                ln.x0,
                                ln.y0 + i * step,
                                ln.x1,
                                ln.y0 + (i + 1) * step,
                                source_block_ids=ln.all_block_ids,
                            )
                        )
                    continue
            cells.append(ln)

        if len(cells) < 8:
            continue
        bands = line_bands(cells, lambda c: c.box, 1)
        multi_bands = [b for b in bands if len(b) >= 2]
        if len(multi_bands) < 3:
            continue

        all_cell_texts = [c.text.strip() for b in bands for c in b if c.text.strip()]
        short_cells = sum(
            1 for t in all_cell_texts if len(t) <= 32 and len(t.split()) <= 5
        )
        if short_cells / max(1, len(all_cell_texts)) < 0.85:
            continue

        # Cluster column slots from x0 positions across multi-cell rows
        xs = sorted(c.x0 for b in multi_bands for c in b)
        col_clusters: list[list[float]] = []
        for x in xs:
            if not col_clusters or (x - col_clusters[-1][-1]) > 0.045:
                col_clusters.append([x])
            else:
                col_clusters[-1].append(x)
        col_anchors = [sum(cl) / len(cl) for cl in col_clusters]
        num_cols = len(col_anchors)

        med_cell_len = sorted(len(t) for t in all_cell_texts)[len(all_cell_texts) // 2]
        is_valid_table = num_cols >= 3 or (
            num_cols == 2
            and len(multi_bands) >= 5
            and med_cell_len <= 16
            and not any(_ends_sentence(t) and len(t) >= 25 for t in all_cell_texts)
        )
        if not is_valid_table:
            continue

        # Build aligned row matrix
        rows: list[list[str]] = []
        for b in bands:
            row = [""] * num_cols
            for c in sorted(b, key=lambda item: item.x0):
                ci = min(range(num_cols), key=lambda k: abs(col_anchors[k] - c.x0))
                row[ci] = f"{row[ci]} {c.text.strip()}".strip() if row[ci] else c.text.strip()
            if any(row):
                rows.append(row)

        if len(rows) < 3:
            continue

        for ln in zone:
            consumed_ids.add(id(ln))
        src_ids = list(dict.fromkeys(bid for ln in zone for bid in ln.all_block_ids if bid))
        tables.append(
            ReflowBlock(
                block_id="table-tmp",
                kind="table",
                text="\n".join(" | ".join(r) for r in rows),
                bbox=_union_bbox(zone),
                level=0,
                source_block_ids=src_ids,
                table_rows=rows,
            )
        )

    remaining = [ln for ln in kept if id(ln) not in consumed_ids]
    return tables, remaining


def _group_column(
    kept: list[_Line],
    titles: set[str],
    *,
    is_ocr: bool = False,
    page_role: PageRole = "body",
    footnote_rule_y: float | None = None,
) -> list[tuple[str, list[_Line]]]:
    body_h, mad_h, body_x0, body_x1, line_gap = _page_stats(kept)
    left_fn, right_fn = _fit_column_baselines(kept, body_x0, body_x1)

    if page_role == "toc":
        return _group_toc_column(kept, left_fn)
    if page_role == "abbreviations":
        return _group_abbreviations_column(kept)

    allow_large_heading = page_role == "body"
    roles = _classify(
        kept,
        titles,
        body_h,
        mad_h,
        body_x1 - body_x0,
        is_ocr=is_ocr,
        allow_large_heading=allow_large_heading,
        footnote_rule_y=footnote_rule_y,
    )
    heading_groups = _expand_multiline_headings(kept, roles, body_h, line_gap, left_fn)

    col_width = max(0.05, body_x1 - body_x0)
    max_quote_indent = min(0.24, col_width * 0.38)
    min_quote_width = min(0.12, col_width * 0.32)
    quote_gap = max(line_gap * 1.65, body_h * 0.9)
    quote_starts: set[int] = set()
    i = 0
    while i < len(kept):
        first_rel = kept[i].x0 - left_fn(kept[i].mid)
        if roles[i] != "body" or not (0.032 <= first_rel <= max_quote_indent):
            i += 1
            continue
        j = i + 1
        rel_vals = [first_rel]
        while j < len(kept) and roles[j] == "body":
            cur_rel = kept[j].x0 - left_fn(kept[j].mid)
            if not (0.032 <= cur_rel <= max_quote_indent):
                break
            rel_vals.append(cur_rel)
            gap = kept[j].y0 - kept[j - 1].y1
            if max(rel_vals) - min(rel_vals) > 0.035 or not -body_h * 0.45 <= gap <= quote_gap:
                break
            j += 1

        end = j
        last = kept[j - 1]
        if (
            j < len(kept)
            and roles[j] == "body"
            and (kept[j].x0 - left_fn(kept[j].mid)) <= 0.016
            and (last.x0 - left_fn(last.mid)) <= 0.075
            and last.sublines == 1
            and not _ends_sentence(last.text)
            and -0.45 * body_h <= kept[j].y0 - last.y1 <= quote_gap
        ):
            end -= 1
        count = sum(ln.sublines for ln in kept[i:end])
        short_pair = (
            end - i == count == 2
            and _ends_sentence(kept[i].text)
            and (right_fn(kept[i].mid) - kept[i].x1) >= 0.14
        )
        wide_enough = end > i and max(ln.width for ln in kept[i:end]) >= min_quote_width
        introduced = (
            count == 1
            and i > 0
            and roles[i - 1] == "body"
            and bool(re.search(r"[:：]\s*$", kept[i - 1].text))
            and (right_fn(kept[i].mid) - kept[i].x1) >= 0.04
        )
        if (count >= 2 and not short_pair and wide_enough) or introduced:
            quote_starts.add(i)
            roles[i:end] = ["quote"] * (end - i)
        i = j

    groups: list[tuple[str, list[_Line]]] = []
    cur_role = roles[0]
    cur_lines: list[_Line] = [kept[0]]

    for idx, (prev_ln, cur_ln, role) in enumerate(zip(kept, kept[1:], roles[1:]), 1):
        gap = cur_ln.y0 - prev_ln.y1
        same_role = role == cur_role
        split = not same_role or role == "entry" or gap < -body_h * 0.45
        if not split:
            if cur_role == "heading":
                same_hgrp = (
                    heading_groups.get(idx - 1) is not None
                    and heading_groups.get(idx - 1) == heading_groups.get(idx)
                )
                if same_hgrp:
                    split = False
                elif _starts_independent_heading(cur_ln.text):
                    split = True
                else:
                    split = gap > max(line_gap * 1.5, body_h * 0.85) or (
                        not is_ocr and abs(cur_ln.height - prev_ln.height) > body_h * 0.15
                    )
            elif cur_role == "footnote":
                split = gap > max(line_gap * 1.4, body_h * 0.75) or bool(_FOOTNOTE_PREFIX_RE.match(cur_ln.text))
            elif cur_role == "quote":
                split = idx in quote_starts
            else:
                has_big_gap = gap > max(line_gap * 1.45, body_h * 0.85)
                has_indent = (cur_ln.x0 - left_fn(cur_ln.mid)) >= 0.024
                short_prev_ended = (
                    prev_ln.sublines == 1
                    and (right_fn(prev_ln.mid) - prev_ln.x1) >= 0.14
                    and _ends_sentence(prev_ln.text)
                )
                multi_block_break = (
                    prev_ln.block_id != cur_ln.block_id
                    and prev_ln.sublines >= 2
                    and cur_ln.sublines >= 2
                    and _ends_sentence(prev_ln.text)
                )
                split = has_big_gap or has_indent or short_prev_ended or multi_block_break

        if split:
            groups.append((cur_role, cur_lines))
            cur_role = role
            cur_lines = [cur_ln]
        else:
            cur_lines.append(cur_ln)

    groups.append((cur_role, cur_lines))
    return groups


def build_reflow_page(
    page: PageData,
    *,
    chapter_title: str | None = None,
    toc_titles_on_page: set[str] | None = None,
    prev_ended_mid_sentence: bool = False,
    prev_ended_role: str = "body",
    source: str = "native",
    ocr_revision: str | None = None,
    horizontal_rules: list[tuple[float, float, float]] | None = None,
) -> tuple[ReflowPage, bool]:
    """Reconstruct semantic reading blocks for one PDF/OCR page without altering source data."""

    titles = {_norm_title(t) for t in (toc_titles_on_page or set()) if _norm_title(t)}
    markers: list[tuple[float, float, str]] = []
    raw = _to_lines(page.blocks, markers) if source != "scan_only" else []
    kept = _clean_lines(raw, titles, markers) if raw else []
    is_ocr = source in ("ocr_machine", "ocr_reviewed")
    page_role: PageRole = _detect_page_role(page, raw, kept) if kept else "body"

    page_blocks_by_id = {b.block_id: b for b in page.blocks}
    table_blocks, non_table_kept = _extract_table_regions(kept, page_role, page_blocks_by_id)
    footnote_rule_y = _resolve_footnote_rule_y(non_table_kept, horizontal_rules)

    groups: list[tuple[str, list[_Line]]] = []
    columns = reading_columns(non_table_kept, 1, lambda ln: ln.box, lambda ln: ln.text)
    for column in columns:
        if column:
            groups.extend(
                _group_column(
                    _physical_lines(column),
                    titles,
                    is_ocr=is_ocr,
                    page_role=page_role,
                    footnote_rule_y=footnote_rule_y,
                )
            )

    left_fn: Callable[[float], float] = lambda _y: 0.0
    if non_table_kept:
        _, _, bx0, bx1, _ = _page_stats(non_table_kept)
        left_fn, _ = _fit_column_baselines(non_table_kept, bx0, bx1)

    out_blocks: list[ReflowBlock] = []
    ends_mid_sentence = False
    for idx, (role, grp) in enumerate(groups):
        text, grp_styles = _join_styled_lines([(ln.text, ln.inline_styles) for ln in grp])
        max_heading_len = 160 if _NUMBERED_SECTION_RE.match(text) else 90
        if (
            role == "heading"
            and (len(text) > max_heading_len or sum(ln.sublines for ln in grp) > 3)
            and not _toc_hit(text, titles)
        ):
            role = "body"
        kind = "paragraph" if role in ("body", "entry") else role
        first_ln = grp[0]
        prev_role_norm = "body" if prev_ended_role in ("body", "paragraph", "entry") else prev_ended_role
        can_continue = (
            idx == 0
            and page_role == "body"
            and role in ("body", "quote")
            and prev_ended_mid_sentence
            and (role == prev_role_norm or prev_role_norm == "body")
        )
        if role == "quote":
            # Quote continuations preserve the inset left edge.
            continued = bool(can_continue and (first_ln.x0 - left_fn(first_ln.mid)) >= 0.024)
        else:
            continued = bool(can_continue and (first_ln.x0 - left_fn(first_ln.mid)) <= 0.016)

        src_ids = list(
            dict.fromkeys(bid for ln in grp for bid in ln.all_block_ids if bid)
        )
        out_blocks.append(
            ReflowBlock(
                block_id=f"p{page.page_num}-r{idx + 1}",
                kind=kind,  # type: ignore[arg-type]
                text=text,
                bbox=_union_bbox(grp),
                level=2 if kind == "heading" else 0,
                continued_from_prev=continued,
                source_block_ids=src_ids,
                inline_styles=[sp for sp in grp_styles if sp.style in ("sup", "sub")]
                if kind == "heading"
                else grp_styles,
            )
        )
        if role != "footnote":
            if page_role != "body":
                ends_mid_sentence = False
            else:
                ends_mid_sentence = role in ("body", "quote") and not _ends_sentence(text)

    if table_blocks:
        # Preserve original PDF headings situated above tables even if stripping tables skewed body_h
        first_table_y0 = min(tb.bbox[1] for tb in table_blocks)
        for blk in out_blocks:
            if (
                blk.kind == "paragraph"
                and blk.bbox[1] < first_table_y0
                and len(blk.text) <= 95
                and not _ends_sentence(blk.text)
                and blk.source_block_ids
                and all(
                    (src_b := page_blocks_by_id.get(sid)) is not None and src_b.kind == "heading"
                    for sid in blk.source_block_ids
                )
            ):
                blk.kind = "heading"
                blk.level = 2
                blk.inline_styles = [sp for sp in blk.inline_styles if sp.style in ("sup", "sub")]
        out_blocks.extend(table_blocks)
        out_blocks.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
        for i, blk in enumerate(out_blocks, start=1):
            blk.block_id = f"p{page.page_num}-r{i}"

    # Assign heading hierarchy: promote a non-numbered parent title directly preceding a numbered subheading.
    for i in range(len(out_blocks) - 1):
        cur_blk = out_blocks[i]
        nxt_blk = out_blocks[i + 1]
        if (
            cur_blk.kind == "heading"
            and nxt_blk.kind == "heading"
            and not _starts_independent_heading(cur_blk.text)
            and _starts_independent_heading(nxt_blk.text)
        ):
            cur_blk.level = 1
            nxt_blk.level = 2

    # Recover superscript footnote markers glued to the end of headings when a matching page footnote exists.
    page_fn_labels: set[str] = set()
    for blk in out_blocks:
        if blk.kind != "footnote":
            continue
        m_fn = re.match(r"^\s*(\d{1,2})(?:[.)、]|\s+\S)", blk.text)
        if m_fn:
            page_fn_labels.add(str(int(m_fn.group(1))))
    if page_fn_labels:
        for blk in out_blocks:
            if blk.kind != "heading":
                continue
            m_sup = re.search(r"(?<=[^\W\d_]{3})(\d{1,2})\s*$", blk.text)
            if not m_sup:
                continue
            lbl = str(int(m_sup.group(1)))
            if lbl not in page_fn_labels:
                continue
            s, e = m_sup.start(1), m_sup.end(1)
            if not any(sp.style == "sup" and sp.start <= s and sp.end >= e for sp in blk.inline_styles):
                blk.inline_styles = [*blk.inline_styles, InlineStyleSpan(start=s, end=e, style="sup")]

    # Sort multi-entry critical apparatus footnotes by leading line number to undo old-OCR vertical jitter
    apparatus_indices = [
        i
        for i, blk in enumerate(out_blocks)
        if blk.kind == "footnote" and blk.bbox[1] >= 0.70 and _APPARATUS_ENTRY_HEAD_RE.match(blk.text.strip())
    ]
    if len(apparatus_indices) >= 3:
        first_idx = apparatus_indices[0]
        last_idx = apparatus_indices[-1]
        if last_idx - first_idx + 1 >= len(apparatus_indices):
            slice_blks = out_blocks[first_idx : last_idx + 1]
            numbered: list[tuple[int, int, ReflowBlock]] = []
            orphans: list[ReflowBlock] = []
            for blk in slice_blks:
                m = _APPARATUS_ENTRY_HEAD_RE.match(blk.text.strip())
                if m:
                    s_num = int(m.group(1))
                    e_num = int(m.group(2)) if m.group(2) else s_num
                    numbered.append((s_num, e_num, blk))
                else:
                    orphans.append(blk)

            orphans.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
            unattached: list[ReflowBlock] = []
            for orphan in orphans:
                o_mid = (orphan.bbox[1] + orphan.bbox[3]) / 2.0
                above_items = [
                    (o_mid - ((item[2].bbox[1] + item[2].bbox[3]) / 2.0), item)
                    for item in numbered
                    if ((item[2].bbox[1] + item[2].bbox[3]) / 2.0) < o_mid - 0.005
                ]
                if not above_items:
                    unattached.append(orphan)
                    continue
                min_gap = min(gap for gap, _ in above_items)
                prev_row = [item for gap, item in above_items if gap <= min_gap + 0.014]
                _, _, parent = max(prev_row, key=lambda item: (item[0], item[2].bbox[2]))
                offset = len(parent.text) + 1
                parent.text = f"{parent.text} {orphan.text}"
                if orphan.inline_styles:
                    merged_styles = list(parent.inline_styles)
                    merged_styles.extend(
                        InlineStyleSpan(start=sp.start + offset, end=sp.end + offset, style=sp.style)
                        for sp in orphan.inline_styles
                    )
                    merged_styles.sort(key=lambda sp: (sp.start, sp.end, sp.style))
                    parent.inline_styles = merged_styles
                if orphan.source_block_ids:
                    parent.source_block_ids = list(
                        dict.fromkeys([*parent.source_block_ids, *orphan.source_block_ids])
                    )
                parent.bbox = [
                    min(parent.bbox[0], orphan.bbox[0]),
                    min(parent.bbox[1], orphan.bbox[1]),
                    max(parent.bbox[2], orphan.bbox[2]),
                    max(parent.bbox[3], orphan.bbox[3]),
                ]

            numbered.sort(key=lambda item: (item[0], item[1], item[2].bbox[1], item[2].bbox[0]))
            out_blocks[first_idx : last_idx + 1] = [item[2] for item in numbered] + unattached
            for i, blk in enumerate(out_blocks, start=1):
                blk.block_id = f"p{page.page_num}-r{i}"

    seen_per_block: set[tuple[int, str]] = set()
    if markers and out_blocks:
        spans = [
            (blk.bbox[1], blk.bbox[3], i, blk.kind == "footnote")
            for i, blk in enumerate(out_blocks)
            if len(blk.bbox) >= 4
        ]
        for y0, y1, marker in sorted(markers, key=lambda item: (item[0] + item[1]) / 2):
            mid = (y0 + y1) / 2
            overlapping = [s for s in spans if s[0] <= y1 and s[1] >= y0]
            if overlapping:
                non_fn = [s for s in overlapping if not s[3]]
                pool = non_fn if non_fn else overlapping
                _, _, index, _ = min(pool, key=lambda s: abs((s[0] + s[1]) / 2 - mid))
            else:
                above = max((s for s in spans if s[1] < y0), key=lambda s: s[1], default=None)
                below = min((s for s in spans if s[0] > y1), key=lambda s: s[0], default=None)
                if above and below:
                    index = below[2] if (below[0] - y1) <= (y0 - above[1]) + 0.005 else above[2]
                else:
                    index = (below or above)[2]  # type: ignore[index]
            key = (index, marker)
            if key in seen_per_block:
                continue
            out_blocks[index].margin_markers.append(marker)
            seen_per_block.add(key)

    return (
        ReflowPage(
            page_num=page.page_num,
            page_label=page.page_label,
            chapter_title=chapter_title,
            source=source,  # type: ignore[arg-type]
            ocr_revision=ocr_revision,
            page_role=page_role,
            blocks=out_blocks,
        ),
        ends_mid_sentence,
    )


def build_epub_reflow_page(
    page: PageData,
    *,
    chapter_title: str | None = None,
) -> ReflowPage:
    """Build deterministic ReflowPage for an already-structured EPUB or Markdown page."""
    rblocks: list[ReflowBlock] = []
    idx = 0
    for b in page.blocks:
        if b.kind == "header_footer" or not b.text.strip():
            continue
        idx += 1
        if b.kind in ("heading", "footnote", "quote", "list_item", "table"):
            rkind = b.kind
        elif len(b.bbox) == 4 and b.bbox[0] >= 0.14:
            rkind = "quote"
        else:
            rkind = "paragraph"
        rlevel = (b.level if b.level and b.level > 0 else 1) if rkind == "heading" else 0
        rblocks.append(
            ReflowBlock(
                block_id=f"p{page.page_num}-r{idx}",
                kind=rkind,  # type: ignore[arg-type]
                text=b.text,
                bbox=b.bbox,
                level=rlevel,
                source_block_ids=[b.block_id] if b.block_id else [],
                inline_styles=list(b.inline_styles or []),
                table_rows=list(b.table_rows or []),
            )
        )
    return ReflowPage(
        page_num=page.page_num,
        page_label=page.page_label,
        chapter_title=chapter_title,
        source="native" if rblocks else "scan_only",
        page_role="body",
        blocks=rblocks,
    )


build_structured_reflow_page = build_epub_reflow_page


def matches_reflow_selection(page: PageData, needle: str) -> bool:
    """Fallback for a folded selection spanning a detached marker or reordered fragments."""
    reflow, _ = build_reflow_page(page)
    return bool(needle) and any(needle in fold_text(block.text) for block in reflow.blocks)
