"""Cross-edition & cross-format (PDF <-> EPUB) N:M logical-segment alignment engine."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from uuid import uuid4

from app.schemas.alignment import (
    AlignmentFile,
    ChapterAlignment,
    ManualAnchor,
    SegmentGroupLink,
)
from app.schemas.bookpack import DocSlotInfo, PagesDocument, TocDocument, TocNode
from app.schemas.segments import SegmentRecord, SegmentsDocument
from app.storage.pack_store import utc_now_iso

_TRANSLATOR_NOTE_RE = re.compile(r"[［\[]\s*译者说明[:：][^\]］]{0,600}[］\]]")
_INLINE_NOTE_TAG_RE = re.compile(r"(?:〔\d{1,3}〕|\[\d{1,3}\])")
_ENDNOTE_SECTION_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百\d]+\s*章注释|导论注释|注释|参考文献|索引|附录注释|"
    r"notes?(?:\s+to\s+.*)?|endnotes?|footnotes?|anmerkungen|bibliography|references|index)$",
    re.IGNORECASE,
)
_NUMBERED_NOTE_RE = re.compile(r"^(?:〔\d{1,3}〕|\[\d{1,3}\]|\d{1,3}[.、\s])")

_KR_V_RE = re.compile(r"\b(?:KrV|CPR)?\s*([AB])\s*(\d{1,4})\b(?:\s*[/\-–—]\s*([AB])?\s*(\d{1,4}))?")
_CLASSICAL_REF_RE = re.compile(
    r"\b(AA|Ak|GW|GA|SW|SZ|Pro|MH|U)\s*\.?\s*([IVX]{1,5}|\d{1,2})\s*[,:：]\s*(\d{1,4})",
    re.IGNORECASE,
)
_SECTION_REF_RE = re.compile(r"§§?\s*(\d{1,3})")
_LATIN_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'-]{2,}")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_YEAR_RE = re.compile(r"\b(1[6-9]\d{2}|20[0-2]\d)\b")
_MARGIN_NUM_RE = re.compile(r"(?:原\s*|p\.?\s*)(\d{1,4})", re.IGNORECASE)
_PURE_NUM_RE = re.compile(r"^\d{1,4}$")

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_ROMAN_VAL = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}

_STOPWORDS = frozenset({
    "the", "and", "that", "this", "with", "from", "for", "not", "are", "was", "were",
    "but", "have", "has", "had", "his", "her", "its", "their", "our", "one", "two",
    "which", "what", "when", "where", "who", "whom", "whose", "into", "onto", "upon",
    "also", "only", "such", "more", "most", "some", "any", "all", "both", "each",
    "than", "then", "they", "them", "these", "those", "there", "here", "would",
    "could", "should", "will", "can", "may", "might", "must", "shall", "been",
    "being", "because", "though", "although", "however", "therefore", "thus",
    "hence", "indeed", "rather", "merely", "simply", "since", "while", "whereas",
    "between", "through", "within", "without", "about", "against", "under", "over",
    "way", "case", "fact", "point", "view", "sense", "part", "same", "other",
    "first", "second", "third", "see", "note", "chapter", "section", "page",
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einer", "eines",
    "einem", "einen", "und", "oder", "aber", "doch", "nicht", "kein", "keine",
    "ist", "sind", "war", "werden", "wird", "wurde", "von", "vom", "zur", "zum",
    "auf", "aus", "bei", "mit", "nach", "für", "über", "unter", "durch", "als",
    "wie", "dass", "daß", "wenn", "weil", "obwohl", "auch", "noch", "nur", "schon",
    "sich", "sie", "wir", "ihr", "man", "es", "er",
})


def _parse_cn_num(raw: str) -> int | None:
    if raw.isdigit():
        return int(raw)
    total = 0
    cur = 0
    for ch in raw:
        val = _CN_NUM.get(ch)
        if val is None:
            return None
        if val == 10:
            total += (cur or 1) * 10
            cur = 0
        else:
            cur = val
    return total + cur if (total or cur) else None


def _parse_roman(raw: str) -> int | None:
    s = raw.lower()
    if not s or any(c not in _ROMAN_VAL for c in s):
        return None
    total = 0
    prev = 0
    for ch in reversed(s):
        v = _ROMAN_VAL[ch]
        total += -v if v < prev else v
        prev = v
    return total if 0 < total < 100 else None


def build_page_label_map(pages_doc: PagesDocument, is_epub: bool = False) -> dict[str, int]:
    """Map printed page labels to 1-based physical page numbers using monotonic offset filtering."""
    if is_epub:
        return {}
    candidates: list[tuple[int, int]] = []
    for page in pages_doc.pages:
        found: int | None = None
        lbl = page.page_label.strip()
        if _PURE_NUM_RE.fullmatch(lbl) and int(lbl) != page.page_num:
            val = int(lbl)
            if 1 <= val <= 1800:
                found = val
        if found is None:
            edge_nums: list[int] = []
            for blk in page.blocks:
                if len(blk.bbox) < 4:
                    continue
                if blk.bbox[1] <= 0.14 or blk.bbox[3] >= 0.86 or blk.kind == "header_footer":
                    for ln in blk.text.splitlines():
                        s = ln.strip()
                        if _PURE_NUM_RE.fullmatch(s):
                            v = int(s)
                            if 1 <= v <= 1800:
                                edge_nums.append(v)
            if len(edge_nums) == 1:
                found = edge_nums[0]
            elif edge_nums:
                # Prefer edge number closest to monotonic trend if multiple candidates.
                found = edge_nums[-1]
        if found is not None:
            candidates.append((page.page_num, found))

    if len(candidates) < 3:
        return {}

    offset_counts = Counter(phys - prt for phys, prt in candidates)
    dominant_offset, dom_count = offset_counts.most_common(1)[0]
    if dom_count < 3:
        return {}

    filtered = [
        (phys, prt)
        for phys, prt in candidates
        if abs((phys - prt) - dominant_offset) <= 2
    ]
    out: dict[str, int] = {}
    last_prt = -1
    for phys, prt in sorted(filtered):
        if prt > last_prt:
            out[str(prt)] = phys
            last_prt = prt
    return out


def _strip_for_features(text: str) -> str:
    no_notes = _TRANSLATOR_NOTE_RE.sub(" ", text)
    return _INLINE_NOTE_TAG_RE.sub(" ", no_notes)


def _extract_citations(text: str) -> set[str]:
    cites: set[str] = set()
    for m in _KR_V_RE.finditer(text):
        l1, n1, l2, n2 = m.groups()
        if int(n1) <= 950:
            cites.add(f"krv:{l1}{n1}")
        if n2 and int(n2) <= 950:
            side2 = l2 or l1
            cites.add(f"krv:{side2}{n2}")
    for m in _CLASSICAL_REF_RE.finditer(text):
        sig, vol, pg = m.groups()
        norm_sig = "aa" if sig.lower() in {"aa", "ak"} else sig.lower()
        cites.add(f"ref:{norm_sig}:{vol.upper()}:{pg}")
    for m in _SECTION_REF_RE.finditer(text):
        cites.add(f"sec:{m.group(1)}")
    return cites


def _extract_latin_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for m in _LATIN_WORD_RE.finditer(text):
        w = m.group(0).strip("-'").lower()
        if len(w) >= 3 and w not in _STOPWORDS:
            out.add(w)
    return out


def _extract_note_markers(text: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r"[〔\[](\d{1,3})[〕\]]", text):
        out.add(m.group(1))
    return out


def _extract_margin_pages(markers: list[str]) -> set[str]:
    pages: set[str] = set()
    for mk in markers:
        m = _MARGIN_NUM_RE.search(mk)
        if m:
            pages.add(m.group(1))
        elif _PURE_NUM_RE.fullmatch(mk.strip()):
            pages.add(mk.strip())
    return pages


def _effective_length(text: str) -> float:
    clean = _strip_for_features(text)
    cjk_count = len(_CJK_CHAR_RE.findall(clean))
    latin_words = len(_LATIN_WORD_RE.findall(clean))
    return max(1.0, cjk_count * 0.62 + latin_words)


def _char_trigrams(text: str) -> set[str]:
    norm = re.sub(r"\s+", " ", text.lower()).strip()
    if len(norm) < 3:
        return {norm} if norm else set()
    return {norm[i : i + 3] for i in range(0, min(len(norm), 600) - 2)}


@dataclass
class _PreparedSegment:
    idx: int
    record: SegmentRecord
    clean_text: str
    eff_len: float
    citations: set[str]
    latin_tokens: set[str]
    years: set[str]
    note_markers: set[str]
    margin_pages: set[str]
    trigrams: set[str] = field(default_factory=set)

    @property
    def first_page(self) -> int:
        return self.record.fragments[0].page_num if self.record.fragments else 1

    @property
    def last_page(self) -> int:
        return self.record.fragments[-1].page_num if self.record.fragments else 1


def _excluded_toc_nodes(toc: TocDocument) -> set[str]:
    excluded: set[str] = set()
    stack = list(toc.nodes)
    while stack:
        node = stack.pop()
        if _ENDNOTE_SECTION_RE.fullmatch(node.title.strip()):
            excluded.add(node.node_id)
        if node.children:
            stack.extend(node.children)
    return excluded


def extract_body_segments(
    seg_doc: SegmentsDocument,
    toc: TocDocument,
    *,
    include_trigrams: bool = False,
) -> list[_PreparedSegment]:
    """Filter out footnotes, endnotes/bibliography/index sections, and translator notes."""
    excluded_nodes = _excluded_toc_nodes(toc)
    body: list[_PreparedSegment] = []
    in_endnotes = False

    for seg in seg_doc.segments:
        if seg.kind == "footnote":
            continue
        title_line = " ".join(seg.text.split())
        if seg.chapter_id and seg.chapter_id in excluded_nodes:
            in_endnotes = True
            continue
        if len(title_line) <= 64 and _ENDNOTE_SECTION_RE.fullmatch(title_line):
            in_endnotes = True
            continue
        if seg.kind == "heading":
            in_endnotes = False
        elif in_endnotes:
            if _NUMBERED_NOTE_RE.match(seg.text.lstrip()) or len(title_line) < 280:
                continue
            # Long unnumbered prose after endnotes implies chapter resumed without heading.
            in_endnotes = False

        clean = _strip_for_features(seg.text)
        if not clean.strip():
            continue
        prepared = _PreparedSegment(
            idx=len(body),
            record=seg,
            clean_text=clean,
            eff_len=_effective_length(seg.text),
            citations=_extract_citations(clean),
            latin_tokens=_extract_latin_tokens(clean),
            years=set(_YEAR_RE.findall(clean)),
            note_markers=_extract_note_markers(seg.text),
            margin_pages=_extract_margin_pages(seg.margin_markers),
            trigrams=_char_trigrams(clean) if include_trigrams else set(),
        )
        body.append(prepared)
    return body


def _chapter_sig(title: str) -> tuple[str | None, set[str], set[str]]:
    t = title.strip()
    if _ENDNOTE_SECTION_RE.fullmatch(t):
        return "endnotes", set(), set()
    low = t.lower()
    if low in {"introduction", "导论", "引言", "序论"} or low.startswith(("introduction ", "导论")):
        return "intro", _extract_latin_tokens(t), set(_YEAR_RE.findall(t))
    if low in {"conclusion", "结论", "结语"} or low.startswith(("conclusion", "结论", "结语")):
        return "conclusion", _extract_latin_tokens(t), set(_YEAR_RE.findall(t))
    if low in {"preface", "acknowledgments", "acknowledgements", "序", "前言", "致谢", "目录", "table of contents"}:
        return f"front:{low[:8]}", set(), set()

    m_zh = re.match(r"^第\s*([一二三四五六七八九十百\d]+)\s*[章编部]", t)
    if m_zh:
        n = _parse_cn_num(m_zh.group(1))
        if n is not None:
            return f"ch:{n}", _extract_latin_tokens(t), set(_YEAR_RE.findall(t))
    m_en = re.match(r"^(?:Chapter|Kapitel|Ch\.?)\s+(\d+|[IVXLCDM]+)\b", t, re.IGNORECASE)
    if m_en:
        raw = m_en.group(1)
        n = int(raw) if raw.isdigit() else _parse_roman(raw)
        if n is not None:
            return f"ch:{n}", _extract_latin_tokens(t), set(_YEAR_RE.findall(t))
    m_num = re.match(r"^(\d{1,2})\s*[.、:：\s]", t)
    if m_num:
        return f"ch:{int(m_num.group(1))}", _extract_latin_tokens(t), set(_YEAR_RE.findall(t))
    return None, _extract_latin_tokens(t), set(_YEAR_RE.findall(t))


def _flat_chapters(toc: TocDocument) -> list[TocNode]:
    if not toc.nodes:
        return []
    # Prefer top-level real chapters (ignoring synthetic frontmatter/notes if possible).
    nodes: list[TocNode] = []
    for n in toc.nodes:
        if n.level <= 1:
            nodes.append(n)
    return nodes or list(toc.nodes)


_EXPLICIT_CHAPTER_HEAD_RE = re.compile(
    r"^(?:导论|引言|结论|结语|来源说明及缩略语与译本对照表|"
    r"第\s*[一二三四五六七八九十百\d]+\s*章(?:\s+.*)?|"
    r"Introduction|Conclusion|Bibliography|Index|"
    r"(?:Chapter\s+)?\d{1,2}\s*[.:：]\s+[A-Za-z\u4e00-\u9fff\"“].*|"
    r"Chapter\s+(?:\d+|[IVXLCDM]+)\b.*)$",
    re.IGNORECASE,
)


def _toc_with_heading_fallback(
    toc: TocDocument,
    seg_doc: SegmentsDocument,
) -> tuple[TocDocument, dict[str, tuple[int, int]] | None]:
    """Use TOC nodes if structured; otherwise derive synthetic chapters from explicit heading segments."""
    real_nodes = [
        n for n in _flat_chapters(toc)
        if not _ENDNOTE_SECTION_RE.fullmatch(n.title.strip())
        and _chapter_sig(n.title)[0] is not None
    ]
    if len(real_nodes) >= 3:
        return toc, None

    # Build synthetic chapter nodes from explicit chapter headings in seg_doc.
    markers: list[tuple[int, int, str]] = []  # (first_page, seg_idx, title)
    for idx, seg in enumerate(seg_doc.segments):
        if seg.kind != "heading":
            continue
        title = " ".join(seg.text.split())
        if len(title) > 90 or _ENDNOTE_SECTION_RE.fullmatch(title):
            continue
        if title.endswith(("）", ")")) and not re.match(r"^(?:第\s*[一二三四五六七八九十百\d]+\s*章|Chapter\b)", title, re.I):
            continue
        # Skip TOC listing headings near the very start (before page 15 if repeated).
        pg = seg.fragments[0].page_num if seg.fragments else 1
        if pg <= 14 and _chapter_sig(title)[0] in {"intro", "conclusion"}:
            continue
        if _EXPLICIT_CHAPTER_HEAD_RE.fullmatch(title) and _chapter_sig(title)[0] is not None:
            markers.append((pg, idx, title))

    if len(markers) < 2:
        return toc, None

    nodes: list[TocNode] = []
    span_by_node: dict[str, tuple[int, int]] = {}
    max_page = max((s.fragments[-1].page_num for s in seg_doc.segments if s.fragments), default=1)
    for i, (pg, seg_idx, title) in enumerate(markers):
        nid = f"syn-ch-{i + 1}"
        next_pg = markers[i + 1][0] - 1 if i + 1 < len(markers) else max_page
        nodes.append(
            TocNode(
                node_id=nid,
                title=title,
                level=1,
                start_page=pg,
                end_page=max(pg, next_pg),
            )
        )
        next_idx = markers[i + 1][1] if i + 1 < len(markers) else len(seg_doc.segments)
        span_by_node[nid] = (seg_idx, next_idx)
    return TocDocument(doc_slot=toc.doc_slot, nodes=nodes), span_by_node


def align_chapters(pivot_toc: TocDocument, target_toc: TocDocument) -> list[ChapterAlignment]:
    """Monotonic DP alignment of top-level chapters across editions."""
    p_nodes = [n for n in _flat_chapters(pivot_toc) if not _ENDNOTE_SECTION_RE.fullmatch(n.title.strip())]
    t_nodes = [n for n in _flat_chapters(target_toc) if not _ENDNOTE_SECTION_RE.fullmatch(n.title.strip())]
    if not p_nodes or not t_nodes:
        return []

    p_sigs = [_chapter_sig(n.title) for n in p_nodes]
    t_sigs = [_chapter_sig(n.title) for n in t_nodes]
    pn, tn = len(p_nodes), len(t_nodes)
    dp = [[0.0] * (tn + 1) for _ in range(pn + 1)]
    back: list[list[tuple[int, int] | None]] = [[None] * (tn + 1) for _ in range(pn + 1)]
    scores: dict[tuple[int, int], float] = {}

    for i in range(pn):
        pk, pl, py = p_sigs[i]
        for j in range(tn):
            tk, tl, ty = t_sigs[j]
            sc = 0.0
            if pk and tk and pk == tk:
                sc += 3.5
            elif pk and tk and pk.startswith("ch:") and tk.startswith("ch:") and pk != tk:
                sc -= 2.5
            if pl and tl:
                sc += 1.2 * len(pl & tl)
            if py and ty:
                sc += 1.0 * len(py & ty)
            scores[(i, j)] = sc

    for i in range(1, pn + 1):
        for j in range(1, tn + 1):
            best = dp[i - 1][j]
            src: tuple[int, int] = (i - 1, j)
            if dp[i][j - 1] > best:
                best = dp[i][j - 1]
                src = (i, j - 1)
            sc = scores[(i - 1, j - 1)]
            if sc > 0.8 and dp[i - 1][j - 1] + sc > best:
                best = dp[i - 1][j - 1] + sc
                src = (i - 1, j - 1)
            dp[i][j] = best
            back[i][j] = src

    out: list[ChapterAlignment] = []
    i, j = pn, tn
    while i > 0 and j > 0:
        prev = back[i][j]
        if prev == (i - 1, j - 1):
            sc = scores[(i - 1, j - 1)]
            out.append(
                ChapterAlignment(
                    primary_node_id=p_nodes[i - 1].node_id,
                    companion_node_id=t_nodes[j - 1].node_id,
                    confidence=round(min(0.99, 0.55 + sc * 0.1), 3),
                )
            )
        if prev is None:
            break
        i, j = prev
    out.reverse()
    return out


def _compute_idf(segments: list[_PreparedSegment]) -> dict[str, float]:
    df: Counter[str] = Counter()
    for seg in segments:
        for tok in seg.latin_tokens:
            df[tok] += 1
    n = max(1, len(segments))
    return {tok: min(3.0, math.log(1.0 + n / (1.0 + c))) for tok, c in df.items()}


def _merge_group_features(
    segs: list[_PreparedSegment],
    indices: tuple[int, ...],
) -> tuple[float, str, set[str], set[str], set[str], set[str], set[str], set[str]]:
    eff_len = sum(segs[i].eff_len for i in indices)
    kinds = {segs[i].record.kind for i in indices}
    kind = "heading" if kinds == {"heading"} else ("quote" if kinds == {"quote"} else "paragraph")
    cites: set[str] = set()
    latin: set[str] = set()
    years: set[str] = set()
    notes: set[str] = set()
    margins: set[str] = set()
    trigrams: set[str] = set()
    for i in indices:
        s = segs[i]
        cites |= s.citations
        latin |= s.latin_tokens
        years |= s.years
        notes |= s.note_markers
        margins |= s.margin_pages
        trigrams |= s.trigrams
    return eff_len, kind, cites, latin, years, notes, margins, trigrams


def _score_pair(
    p_segs: list[_PreparedSegment],
    t_segs: list[_PreparedSegment],
    p_idxs: tuple[int, ...],
    t_idxs: tuple[int, ...],
    *,
    same_lang: bool,
    len_ratio_prior: float,
    idf: dict[str, float],
    page_label_map: dict[str, int],
) -> tuple[float, float]:
    """Return (dp_score, calibrated_confidence) for a candidate (1..2) x (1..2) group."""
    p_len, p_kind, p_cites, p_lat, p_yrs, p_notes, p_margins, p_tri = _merge_group_features(p_segs, p_idxs)
    t_len, t_kind, t_cites, t_lat, t_yrs, t_notes, _, t_tri = _merge_group_features(t_segs, t_idxs)

    if p_kind == "heading" and t_kind != "heading":
        return -3.0, 0.0
    if t_kind == "heading" and p_kind != "heading":
        return -3.0, 0.0

    # Length consistency kernel.
    expected_t = max(1.0, p_len * len_ratio_prior)
    log_diff = math.log(max(1.0, t_len) / expected_t)
    len_sim = math.exp(-0.5 * (log_diff / 0.55) ** 2)
    len_score = (1.35 * len_sim) - (0.65 if abs(log_diff) > 1.1 else 0.0)

    kind_bonus = 1.6 if p_kind == "heading" and t_kind == "heading" else (0.35 if p_kind == "quote" == t_kind else 0.0)
    complexity_penalty = 0.0 if (len(p_idxs) == 1 and len(t_idxs) == 1) else 0.22

    anchor_score = 0.0
    strong_hits = 0

    if same_lang:
        # Same-language alignment uses lexical & character trigram overlap.
        union_w = p_lat | t_lat
        jaccard_w = len(p_lat & t_lat) / len(union_w) if union_w else 0.0
        union_tri = p_tri | t_tri
        jaccard_tri = len(p_tri & t_tri) / len(union_tri) if union_tri else 0.0
        sim = 0.55 * jaccard_tri + 0.45 * jaccard_w
        if sim < 0.08 and len(p_lat & t_lat) == 0:
            return -1.5, 0.0
        anchor_score += 5.5 * sim
        strong_hits += int(sim >= 0.35)

    # Margin marker -> target physical page match.
    if p_margins and page_label_map:
        t_pages = {t_segs[i].first_page for i in t_idxs} | {t_segs[i].last_page for i in t_idxs}
        mapped = {page_label_map[m] for m in p_margins if m in page_label_map}
        if mapped:
            if any(abs(mp - tp) <= 1 for mp in mapped for tp in t_pages):
                anchor_score += 2.6
                strong_hits += 1
            elif min(abs(mp - tp) for mp in mapped for tp in t_pages) >= 4:
                anchor_score -= 1.8

    shared_cites = p_cites & t_cites
    unmatched_cites = (p_cites ^ t_cites)
    if shared_cites:
        anchor_score += 2.6 * min(3, len(shared_cites))
        strong_hits += len(shared_cites)
    if unmatched_cites:
        anchor_score -= 0.75 * min(3, len(unmatched_cites))

    shared_lat = p_lat & t_lat
    if shared_lat and not same_lang:
        idf_sum = sum(idf.get(tok, 1.0) for tok in shared_lat)
        anchor_score += min(3.6, 1.15 * idf_sum)
        if idf_sum >= 1.5:
            strong_hits += 1

    shared_yrs = p_yrs & t_yrs
    if shared_yrs:
        anchor_score += 1.0 * min(2, len(shared_yrs))
        strong_hits += 1

    shared_notes = p_notes & t_notes
    if shared_notes and len(p_cites & t_cites) == 0:
        anchor_score += 0.65 * min(2, len(shared_notes))

    total = len_score + kind_bonus + anchor_score - complexity_penalty

    # Calibrated confidence: pure length alignment without lexical/structural anchors caps below 0.72.
    if same_lang:
        conf = min(0.99, max(0.0, 0.28 + anchor_score * 0.14 + len_sim * 0.18))
    elif strong_hits > 0:
        conf = min(0.98, max(0.45, 0.62 + 0.11 * min(3, strong_hits) + 0.12 * len_sim - complexity_penalty * 0.25))
    elif p_kind == "heading" and t_kind == "heading":
        conf = min(0.84, 0.62 + 0.18 * len_sim)
    else:
        conf = min(0.68, max(0.15, 0.40 + 0.26 * len_sim - complexity_penalty * 0.35))
    return total, round(conf, 3)


def _weighted_lis(anchors: list[tuple[int, int, float, str]]) -> list[tuple[int, int, float, str]]:
    """Select strictly increasing monotonic anchor chain (pi < pj and ti < tj)."""
    if not anchors:
        return []
    ordered = sorted(anchors, key=lambda x: (x[0], x[1], -x[2]))
    # Deduplicate same pivot index keeping strongest target hit.
    by_p: dict[int, tuple[int, int, float, str]] = {}
    for item in ordered:
        prev = by_p.get(item[0])
        if prev is None or item[2] > prev[2]:
            by_p[item[0]] = item
    pts = [by_p[k] for k in sorted(by_p)]
    n = len(pts)
    dp = [p[2] for p in pts]
    parent = [-1] * n
    for i in range(n):
        pi, ti, wi, _ = pts[i]
        for j in range(i):
            pj, tj, _, _ = pts[j]
            if pj < pi and tj < ti:
                if dp[j] + wi > dp[i]:
                    dp[i] = dp[j] + wi
                    parent[i] = j
    best_i = max(range(n), key=lambda k: dp[k])
    chain: list[tuple[int, int, float, str]] = []
    cur = best_i
    while cur != -1:
        chain.append(pts[cur])
        cur = parent[cur]
    chain.reverse()
    return chain


def _dp_window(
    p_segs: list[_PreparedSegment],
    t_segs: list[_PreparedSegment],
    p_lo: int,
    p_hi: int,
    t_lo: int,
    t_hi: int,
    *,
    same_lang: bool,
    len_ratio_prior: float,
    idf: dict[str, float],
    page_label_map: dict[str, int],
) -> list[tuple[tuple[int, ...], tuple[int, ...], float, str]]:
    """Banded N:M dynamic programming on a slice [p_lo, p_hi) x [t_lo, t_hi)."""
    dn = p_hi - p_lo
    dm = t_hi - t_lo
    if dn <= 0 or dm <= 0:
        return []

    band = max(22, abs(dn - dm) + 18) if dn > 35 or dm > 35 else max(dn, dm) + 5
    skip_cost = 0.25 if same_lang else 0.12

    neg_inf = -1e9
    dp: list[dict[int, float]] = [{} for _ in range(dn + 1)]
    back: list[dict[int, tuple[int, int, float, str]]] = [{} for _ in range(dn + 1)]
    dp[0][0] = 0.0

    def _valid_j(i_rel: int, j_rel: int) -> bool:
        expected = (i_rel * dm / dn) if dn else j_rel
        return abs(j_rel - expected) <= band

    for i_rel in range(dn + 1):
        row = dp[i_rel]
        if not row:
            continue
        for j_rel, cur_score in list(row.items()):
            # Skip pivot segment (1:0)
            if i_rel + 1 <= dn and _valid_j(i_rel + 1, j_rel):
                cand = cur_score - skip_cost
                if cand > dp[i_rel + 1].get(j_rel, neg_inf):
                    dp[i_rel + 1][j_rel] = cand
                    back[i_rel + 1][j_rel] = (1, 0, 0.0, "skip")
            # Skip target segment (0:1)
            if j_rel + 1 <= dm and _valid_j(i_rel, j_rel + 1):
                cand = cur_score - skip_cost
                if cand > dp[i_rel].get(j_rel + 1, neg_inf):
                    dp[i_rel][j_rel + 1] = cand
                    back[i_rel][j_rel + 1] = (0, 1, 0.0, "skip")

            # Matched transitions: (1,1), (1,2), (2,1)
            for dp_cnt, dt_cnt in ((1, 1), (1, 2), (2, 1)):
                ni = i_rel + dp_cnt
                nj = j_rel + dt_cnt
                if ni > dn or nj > dm or not _valid_j(ni, nj):
                    continue
                p_idxs = tuple(range(p_lo + i_rel, p_lo + ni))
                t_idxs = tuple(range(t_lo + j_rel, t_lo + nj))
                pair_sc, conf = _score_pair(
                    p_segs,
                    t_segs,
                    p_idxs,
                    t_idxs,
                    same_lang=same_lang,
                    len_ratio_prior=len_ratio_prior,
                    idf=idf,
                    page_label_map=page_label_map,
                )
                if pair_sc < -1.0:
                    continue
                cand = cur_score + pair_sc
                if cand > dp[ni].get(nj, neg_inf):
                    dp[ni][nj] = cand
                    method = "margin_anchor" if any(p_segs[k].margin_pages for k in p_idxs) and conf >= 0.8 else "anchor_dp"
                    back[ni][nj] = (dp_cnt, dt_cnt, conf, method)

    if dm not in back[dn]:
        # Fallback within band if exact corner missed.
        if not dp[dn]:
            return []
        end_j = max(dp[dn], key=lambda k: dp[dn][k])
    else:
        end_j = dm

    steps: list[tuple[tuple[int, ...], tuple[int, ...], float, str]] = []
    ci, cj = dn, end_j
    while ci > 0 or cj > 0:
        move = back[ci].get(cj)
        if move is None:
            if ci > 0:
                ci -= 1
            elif cj > 0:
                cj -= 1
            continue
        di, dj, conf, method = move
        if di > 0 and dj > 0 and conf >= 0.25:
            p_idxs = tuple(range(p_lo + ci - di, p_lo + ci))
            t_idxs = tuple(range(t_lo + cj - dj, t_lo + cj))
            steps.append((p_idxs, t_idxs, conf, method))
        ci -= di
        cj -= dj
    steps.reverse()
    return steps


def _discover_window_anchors(
    p_segs: list[_PreparedSegment],
    t_segs: list[_PreparedSegment],
    p_lo: int,
    p_hi: int,
    t_lo: int,
    t_hi: int,
    *,
    same_lang: bool,
    idf: dict[str, float],
    page_label_map: dict[str, int],
    soft_hints: dict[int, int] | None = None,
) -> list[tuple[int, int, float, str]]:
    """Find monotonic strong anchors (margin markers, rare citations/names, soft bridge hints)."""
    t_cites_idx: dict[str, list[int]] = {}
    t_lat_idx: dict[str, list[int]] = {}
    for j in range(t_lo, t_hi):
        seg = t_segs[j]
        for c in seg.citations:
            t_cites_idx.setdefault(c, []).append(j)
        for w in seg.latin_tokens:
            t_lat_idx.setdefault(w, []).append(j)

    cand_scores: dict[tuple[int, int], tuple[float, str]] = {}

    for i in range(p_lo, p_hi):
        ps = p_segs[i]
        cand_js: dict[int, float] = {}
        reasons: dict[int, str] = {}

        if soft_hints and i in soft_hints:
            hj = soft_hints[i]
            if t_lo <= hj < t_hi:
                cand_js[hj] = cand_js.get(hj, 0.0) + 4.5
                reasons[hj] = "anchor_dp"

        for c in ps.citations:
            hits = t_cites_idx.get(c, [])
            if 1 <= len(hits) <= 2:
                w = 4.2 / len(hits)
                for j in hits:
                    cand_js[j] = cand_js.get(j, 0.0) + w
                    reasons.setdefault(j, "anchor_dp")

        for tok in ps.latin_tokens:
            hits = t_lat_idx.get(tok, [])
            tok_idf = idf.get(tok, 1.0)
            if 1 <= len(hits) <= 2 and (same_lang or tok_idf >= 1.8):
                w = (tok_idf * 1.6) / len(hits)
                for j in hits:
                    cand_js[j] = cand_js.get(j, 0.0) + w
                    reasons.setdefault(j, "anchor_dp")

        if ps.margin_pages and page_label_map:
            mapped_pages = {page_label_map[m] for m in ps.margin_pages if m in page_label_map}
            if mapped_pages:
                for j in range(t_lo, t_hi):
                    ts = t_segs[j]
                    if ts.first_page in mapped_pages or ts.last_page in mapped_pages:
                        cand_js[j] = cand_js.get(j, 0.0) + 3.2
                        reasons[j] = "margin_anchor"

        if cand_js:
            best_j = max(cand_js, key=lambda j: cand_js[j])
            best_w = cand_js[best_j]
            if best_w >= 3.2:
                cand_scores[(i, best_j)] = (best_w, reasons.get(best_j, "anchor_dp"))

    raw_anchors = [(i, j, w, reason) for (i, j), (w, reason) in cand_scores.items()]
    return _weighted_lis(raw_anchors)


def _solve_interval(
    p_segs: list[_PreparedSegment],
    t_segs: list[_PreparedSegment],
    p_lo: int,
    p_hi: int,
    t_lo: int,
    t_hi: int,
    *,
    same_lang: bool,
    len_ratio_prior: float,
    idf: dict[str, float],
    page_label_map: dict[str, int],
    soft_hints: dict[int, int] | None = None,
) -> list[tuple[tuple[int, ...], tuple[int, ...], float, str]]:
    """Slice large chapter/range by verified strong anchors, then run banded N:M DP per sub-window."""
    dn, dm = p_hi - p_lo, t_hi - t_lo
    if dn <= 0 or dm <= 0:
        return []

    anchors: list[tuple[int, int, float, str]] = []
    if dn > 24 or dm > 24 or (soft_hints and (dn > 14 or dm > 14)):
        anchors = _discover_window_anchors(
            p_segs,
            t_segs,
            p_lo,
            p_hi,
            t_lo,
            t_hi,
            same_lang=same_lang,
            idf=idf,
            page_label_map=page_label_map,
            soft_hints=soft_hints,
        )

    if not anchors:
        return _dp_window(
            p_segs,
            t_segs,
            p_lo,
            p_hi,
            t_lo,
            t_hi,
            same_lang=same_lang,
            len_ratio_prior=len_ratio_prior,
            idf=idf,
            page_label_map=page_label_map,
        )

    out: list[tuple[tuple[int, ...], tuple[int, ...], float, str]] = []
    prev_p, prev_t = p_lo, t_lo
    for ap, at, aw, reason in anchors:
        if ap > prev_p and at > prev_t:
            out.extend(
                _dp_window(
                    p_segs,
                    t_segs,
                    prev_p,
                    ap,
                    prev_t,
                    at,
                    same_lang=same_lang,
                    len_ratio_prior=len_ratio_prior,
                    idf=idf,
                    page_label_map=page_label_map,
                )
            )
        pair_sc, conf = _score_pair(
            p_segs,
            t_segs,
            (ap,),
            (at,),
            same_lang=same_lang,
            len_ratio_prior=len_ratio_prior,
            idf=idf,
            page_label_map=page_label_map,
        )
        if pair_sc >= -1.0:
            out.append(((ap,), (at,), max(conf, 0.85 if aw >= 4.0 else 0.78), reason))
        prev_p, prev_t = ap + 1, at + 1

    if prev_p < p_hi and prev_t < t_hi:
        out.extend(
            _dp_window(
                p_segs,
                t_segs,
                prev_p,
                p_hi,
                prev_t,
                t_hi,
                same_lang=same_lang,
                len_ratio_prior=len_ratio_prior,
                idf=idf,
                page_label_map=page_label_map,
            )
        )
    return out


def _estimate_len_ratio(p_segs: list[_PreparedSegment], t_segs: list[_PreparedSegment]) -> float:
    if not p_segs or not t_segs:
        return 1.0
    p_total = sum(s.eff_len for s in p_segs)
    t_total = sum(s.eff_len for s in t_segs)
    raw = t_total / max(1.0, p_total)
    return max(0.5, min(2.2, raw))


def _same_language_bridge_hints(
    pivot_body: list[_PreparedSegment],
    target_body: list[_PreparedSegment],
    bridge_body: list[_PreparedSegment],
    bridge_alignment: AlignmentFile,
) -> dict[int, int]:
    """Use an aligned same-language sibling edition (e.g., EN PDF) to hint EN EPUB <-> ZH anchors."""
    b_by_id = {s.record.segment_id: s.idx for s in bridge_body}
    p_by_id = {s.record.segment_id: s.idx for s in pivot_body}
    b_to_p: dict[int, int] = {}
    for link in bridge_alignment.segment_links:
        if link.stale or link.confidence < 0.72:
            continue
        p_idxs = [p_by_id[sid] for sid in link.pivot_segment_ids if sid in p_by_id]
        b_idxs = [b_by_id[sid] for sid in link.edition_segment_ids if sid in b_by_id]
        if p_idxs and b_idxs:
            for bi in b_idxs:
                b_to_p[bi] = p_idxs[0]

    if not b_to_p:
        return {}

    idf = _compute_idf(bridge_body + target_body)
    t_to_b = _solve_interval(
        target_body,
        bridge_body,
        0,
        len(target_body),
        0,
        len(bridge_body),
        same_lang=True,
        len_ratio_prior=1.0,
        idf=idf,
        page_label_map={},
    )
    hints: dict[int, int] = {}
    for t_idxs, b_idxs, conf, _ in t_to_b:
        if conf < 0.72:
            continue
        for ti in t_idxs:
            for bi in b_idxs:
                pi = b_to_p.get(bi)
                if pi is not None and pi not in hints:
                    hints[pi] = ti
    return hints


def _links_from_steps(
    p_segs: list[_PreparedSegment],
    t_segs: list[_PreparedSegment],
    steps: list[tuple[tuple[int, ...], tuple[int, ...], float, str]],
    pivot_revision: str,
    target_revision: str,
) -> list[SegmentGroupLink]:
    links: list[SegmentGroupLink] = []
    for p_idxs, t_idxs, conf, method in steps:
        links.append(
            SegmentGroupLink(
                link_id=f"lnk_{uuid4().hex[:10]}",
                pivot_segment_ids=[p_segs[i].record.segment_id for i in p_idxs],
                edition_segment_ids=[t_segs[j].record.segment_id for j in t_idxs],
                confidence=round(conf, 3),
                method=method,  # type: ignore[arg-type]
                locked=False,
                stale=False,
                pivot_revision=pivot_revision,
                edition_revision=target_revision,
            )
        )
    return links


def align_editions(
    *,
    pivot_edition_id: str,
    target_edition_id: str,
    pivot_doc: DocSlotInfo,
    target_doc: DocSlotInfo,
    pivot_pages: PagesDocument,
    target_pages: PagesDocument,
    pivot_toc: TocDocument,
    target_toc: TocDocument,
    pivot_segments: SegmentsDocument,
    target_segments: SegmentsDocument,
    existing_alignment: AlignmentFile | None = None,
    bridge: tuple[DocSlotInfo, SegmentsDocument, TocDocument, AlignmentFile] | None = None,
) -> tuple[AlignmentFile, str]:
    """Run full alignment between pivot and target edition; return (AlignmentFile, strategy)."""
    p_map = build_page_label_map(target_pages, is_epub=(target_doc.source_type == "epub"))
    manual_anchors = list(existing_alignment.manual_anchors) if existing_alignment else []

    if not pivot_doc.has_text_layer or not target_doc.has_text_layer:
        return (
            AlignmentFile(
                pivot_edition_id=pivot_edition_id,
                target_edition_id=target_edition_id,
                pivot_revision=pivot_segments.source_revision,
                target_revision=target_segments.source_revision,
                page_label_map=p_map,
                manual_anchors=manual_anchors,
            ),
            "scan_only_pending_ocr",
        )

    same_lang = (pivot_doc.language or "").split("-")[0].lower() == (target_doc.language or "").split("-")[0].lower()
    p_body = extract_body_segments(pivot_segments, pivot_toc, include_trigrams=same_lang)
    t_body = extract_body_segments(target_segments, target_toc, include_trigrams=same_lang)
    if not p_body or not t_body:
        return (
            AlignmentFile(
                pivot_edition_id=pivot_edition_id,
                target_edition_id=target_edition_id,
                pivot_revision=pivot_segments.source_revision,
                target_revision=target_segments.source_revision,
                page_label_map=p_map,
                manual_anchors=manual_anchors,
            ),
            "scan_only_pending_ocr",
        )

    eff_pivot_toc, eff_p_raw_spans = _toc_with_heading_fallback(pivot_toc, pivot_segments)
    eff_target_toc, eff_t_raw_spans = _toc_with_heading_fallback(target_toc, target_segments)
    chapter_map = align_chapters(eff_pivot_toc, eff_target_toc)
    idf = _compute_idf(p_body + t_body)
    ratio = 1.0 if same_lang else _estimate_len_ratio(p_body, t_body)

    soft_hints: dict[int, int] | None = None
    strategy = "same_lang_dp" if same_lang else "cross_lang_anchor_dp"
    if not same_lang and bridge is not None:
        b_doc, b_segs, b_toc, b_align = bridge
        if (b_doc.language or "").split("-")[0].lower() == (target_doc.language or "").split("-")[0].lower():
            b_body = extract_body_segments(b_segs, b_toc, include_trigrams=True)
            t_tri_body = extract_body_segments(target_segments, target_toc, include_trigrams=True)
            hints = _same_language_bridge_hints(p_body, t_tri_body, b_body, b_align)
            if hints:
                soft_hints = hints
                strategy = "same_lang_bridge_dp"

    # Build hard barriers combining manual anchors and aligned chapter boundaries.
    p_id_to_idx = {s.record.segment_id: s.idx for s in p_body}
    t_id_to_idx = {s.record.segment_id: s.idx for s in t_body}

    def _compute_node_spans(
        body: list[_PreparedSegment],
        segs_doc: SegmentsDocument,
        syn_spans: dict[str, tuple[int, int]] | None,
    ) -> dict[str, tuple[int, int]]:
        if syn_spans:
            seg_id_to_body = {s.record.segment_id: s.idx for s in body}
            out: dict[str, tuple[int, int]] = {}
            for nid, (r0, r1) in syn_spans.items():
                b_idxs = [
                    seg_id_to_body[segs_doc.segments[k].segment_id]
                    for k in range(r0, min(r1, len(segs_doc.segments)))
                    if segs_doc.segments[k].segment_id in seg_id_to_body
                ]
                if b_idxs:
                    out[nid] = (min(b_idxs), max(b_idxs) + 1)
            return out
        out = {}
        for idx, s in enumerate(body):
            cid = s.record.chapter_id
            if cid:
                if cid not in out:
                    out[cid] = (idx, idx + 1)
                else:
                    out[cid] = (out[cid][0], idx + 1)
        return out

    p_node_span = _compute_node_spans(p_body, pivot_segments, eff_p_raw_spans)
    t_node_span = _compute_node_spans(t_body, target_segments, eff_t_raw_spans)

    # First honor valid manual anchors as immovable barriers.
    barriers: list[tuple[tuple[int, int], tuple[int, int], ManualAnchor]] = []
    for anch in manual_anchors:
        pis = sorted(p_id_to_idx[sid] for sid in anch.pivot_segment_ids if sid in p_id_to_idx)
        tis = sorted(t_id_to_idx[sid] for sid in anch.edition_segment_ids if sid in t_id_to_idx)
        if pis and tis:
            barriers.append(((pis[0], pis[-1] + 1), (tis[0], tis[-1] + 1), anch))
    barriers.sort(key=lambda b: (b[0][0], b[1][0]))
    # Keep only monotonically increasing barriers.
    clean_barriers: list[tuple[tuple[int, int], tuple[int, int], ManualAnchor]] = []
    for bp, bt, anch in barriers:
        if not clean_barriers or (bp[0] >= clean_barriers[-1][0][1] and bt[0] >= clean_barriers[-1][1][1]):
            clean_barriers.append((bp, bt, anch))

    # Chapter start/end boundaries as soft structural slicing when no manual barrier crosses them.
    chap_slices: list[tuple[int, int]] = []
    for cm in chapter_map:
        ps = p_node_span.get(cm.primary_node_id)
        ts = t_node_span.get(cm.companion_node_id)
        if ps and ts:
            if not chap_slices or (ps[0] >= chap_slices[-1][0] and ts[0] >= chap_slices[-1][1]):
                chap_slices.append((ps[0], ts[0]))

    def _run_span(lo_p: int, hi_p: int, lo_t: int, hi_t: int) -> list[SegmentGroupLink]:
        sub_cuts = [
            (cp, ct)
            for cp, ct in chap_slices
            if lo_p < cp < hi_p and lo_t < ct < hi_t
        ]
        all_links: list[SegmentGroupLink] = []
        cur_p, cur_t = lo_p, lo_t
        for cp, ct in [*sub_cuts, (hi_p, hi_t)]:
            if cp > cur_p and ct > cur_t:
                steps = _solve_interval(
                    p_body,
                    t_body,
                    cur_p,
                    cp,
                    cur_t,
                    ct,
                    same_lang=same_lang,
                    len_ratio_prior=ratio,
                    idf=idf,
                    page_label_map=p_map,
                    soft_hints=soft_hints,
                )
                all_links.extend(
                    _links_from_steps(
                        p_body,
                        t_body,
                        steps,
                        pivot_segments.source_revision,
                        target_segments.source_revision,
                    )
                )
            cur_p, cur_t = cp, ct
        return all_links

    segment_links: list[SegmentGroupLink] = []
    cur_p, cur_t = 0, 0
    for (bp0, bp1), (bt0, bt1), anch in clean_barriers:
        if bp0 > cur_p and bt0 > cur_t:
            segment_links.extend(_run_span(cur_p, bp0, cur_t, bt0))
        segment_links.append(
            SegmentGroupLink(
                link_id=f"lnk_{anch.anchor_id}",
                pivot_segment_ids=[p_body[i].record.segment_id for i in range(bp0, bp1)],
                edition_segment_ids=[t_body[j].record.segment_id for j in range(bt0, bt1)],
                confidence=1.0,
                method="manual",
                locked=True,
                stale=False,
                pivot_revision=pivot_segments.source_revision,
                edition_revision=target_segments.source_revision,
            )
        )
        cur_p, cur_t = bp1, bt1

    if cur_p < len(p_body) and cur_t < len(t_body):
        segment_links.extend(_run_span(cur_p, len(p_body), cur_t, len(t_body)))

    return (
        AlignmentFile(
            pivot_edition_id=pivot_edition_id,
            target_edition_id=target_edition_id,
            pivot_revision=pivot_segments.source_revision,
            target_revision=target_segments.source_revision,
            page_label_map=p_map,
            chapter_map=chapter_map,
            segment_links=segment_links,
            manual_anchors=manual_anchors,
        ),
        strategy,
    )


def _neighbor_trusted_bounds(
    alignment: AlignmentFile,
    p_id_to_idx: dict[str, int],
    t_id_to_idx: dict[str, int],
    *,
    p_start: int,
    p_end: int,
    t_start: int,
    t_end: int,
    skip_link_idx: int | None = None,
) -> tuple[int | None, int | None, int, int, int, int]:
    """Locate nearest monotonic trusted anchor links before & after a target interval."""
    left_link_idx: int | None = None
    right_link_idx: int | None = None
    left_p_end, left_t_end = 0, 0
    right_p_start, right_t_start = 10**9, 10**9

    for li, lnk in enumerate(alignment.segment_links):
        if li == skip_link_idx or lnk.stale or not (lnk.locked or lnk.confidence >= 0.85):
            continue
        lpis = [p_id_to_idx[sid] for sid in lnk.pivot_segment_ids if sid in p_id_to_idx]
        ltis = [t_id_to_idx[sid] for sid in lnk.edition_segment_ids if sid in t_id_to_idx]
        if not lpis or not ltis:
            continue
        p0, p1 = min(lpis), max(lpis) + 1
        t0, t1 = min(ltis), max(ltis) + 1
        if p1 <= p_start and t1 <= t_start:
            left_link_idx = li
            left_p_end, left_t_end = p1, t1
        elif p0 >= p_end and t0 >= t_end and right_link_idx is None:
            right_link_idx = li
            right_p_start, right_t_start = p0, t0
            break
    return left_link_idx, right_link_idx, left_p_end, left_t_end, right_p_start, right_t_start


def apply_manual_anchor(
    *,
    alignment: AlignmentFile,
    pivot_doc: DocSlotInfo,
    target_doc: DocSlotInfo,
    pivot_toc: TocDocument,
    target_toc: TocDocument,
    pivot_segments: SegmentsDocument,
    target_segments: SegmentsDocument,
    pivot_segment_ids: list[str],
    edition_segment_ids: list[str],
) -> tuple[AlignmentFile, ManualAnchor]:
    """Pin a user-verified segment link and locally re-run DP between neighboring trusted anchors."""
    same_lang = (pivot_doc.language or "").split("-")[0].lower() == (target_doc.language or "").split("-")[0].lower()
    p_body = extract_body_segments(pivot_segments, pivot_toc, include_trigrams=same_lang)
    t_body = extract_body_segments(target_segments, target_toc, include_trigrams=same_lang)
    p_id_to_idx = {s.record.segment_id: s.idx for s in p_body}
    t_id_to_idx = {s.record.segment_id: s.idx for s in t_body}

    pis = sorted(p_id_to_idx[sid] for sid in pivot_segment_ids if sid in p_id_to_idx)
    tis = sorted(t_id_to_idx[sid] for sid in edition_segment_ids if sid in t_id_to_idx)
    if not pis or not tis:
        raise ValueError("所选段落不在当前版本正文逻辑段范围内。")

    ap0, ap1 = pis[0], pis[-1] + 1
    at0, at1 = tis[0], tis[-1] + 1
    anchor = ManualAnchor(
        anchor_id=f"anc_{uuid4().hex[:10]}",
        pivot_segment_ids=[p_body[i].record.segment_id for i in range(ap0, ap1)],
        edition_segment_ids=[t_body[j].record.segment_id for j in range(at0, at1)],
        created_at=utc_now_iso(),
        pivot_revision=pivot_segments.source_revision,
        edition_revision=target_segments.source_revision,
    )

    # Remove overlapping existing manual anchors before inserting the new one.
    kept_anchors: list[ManualAnchor] = []
    for old_a in alignment.manual_anchors:
        opis = [p_id_to_idx[sid] for sid in old_a.pivot_segment_ids if sid in p_id_to_idx]
        otis = [t_id_to_idx[sid] for sid in old_a.edition_segment_ids if sid in t_id_to_idx]
        if not opis or not otis:
            continue
        p_overlap = not (max(opis) < ap0 or min(opis) >= ap1)
        t_overlap = not (max(otis) < at0 or min(otis) >= at1)
        if not p_overlap and not t_overlap:
            kept_anchors.append(old_a)
    kept_anchors.append(anchor)

    if not alignment.segment_links:
        # No prior alignment yet -> build locally around the anchor across full range.
        alignment.manual_anchors = kept_anchors
        idf = _compute_idf(p_body + t_body)
        ratio = 1.0 if same_lang else _estimate_len_ratio(p_body, t_body)
        steps_before = _solve_interval(
            p_body, t_body, 0, ap0, 0, at0,
            same_lang=same_lang, len_ratio_prior=ratio, idf=idf, page_label_map=alignment.page_label_map,
        )
        steps_after = _solve_interval(
            p_body, t_body, ap1, len(p_body), at1, len(t_body),
            same_lang=same_lang, len_ratio_prior=ratio, idf=idf, page_label_map=alignment.page_label_map,
        )
        pinned = SegmentGroupLink(
            link_id=f"lnk_{anchor.anchor_id}",
            pivot_segment_ids=anchor.pivot_segment_ids,
            edition_segment_ids=anchor.edition_segment_ids,
            confidence=1.0,
            method="manual",
            locked=True,
            stale=False,
            pivot_revision=pivot_segments.source_revision,
            edition_revision=target_segments.source_revision,
        )
        alignment.segment_links = [
            *_links_from_steps(p_body, t_body, steps_before, pivot_segments.source_revision, target_segments.source_revision),
            pinned,
            *_links_from_steps(p_body, t_body, steps_after, pivot_segments.source_revision, target_segments.source_revision),
        ]
        return alignment, anchor

    # Find nearest preceding & following trusted anchors (locked or high-confidence >= 0.85).
    (
        left_link_idx,
        right_link_idx,
        left_p_end,
        left_t_end,
        right_p_start,
        right_t_start,
    ) = _neighbor_trusted_bounds(
        alignment,
        p_id_to_idx,
        t_id_to_idx,
        p_start=ap0,
        p_end=ap1,
        t_start=at0,
        t_end=at1,
    )
    right_p_start = min(right_p_start, len(p_body))
    right_t_start = min(right_t_start, len(t_body))

    prefix_links = alignment.segment_links[: left_link_idx + 1] if left_link_idx is not None else []
    suffix_links = alignment.segment_links[right_link_idx:] if right_link_idx is not None else []

    idf = _compute_idf(p_body + t_body)
    ratio = 1.0 if same_lang else _estimate_len_ratio(p_body, t_body)
    steps_before = _solve_interval(
        p_body,
        t_body,
        left_p_end,
        ap0,
        left_t_end,
        at0,
        same_lang=same_lang,
        len_ratio_prior=ratio,
        idf=idf,
        page_label_map=alignment.page_label_map,
    )
    steps_after = _solve_interval(
        p_body,
        t_body,
        ap1,
        right_p_start,
        at1,
        right_t_start,
        same_lang=same_lang,
        len_ratio_prior=ratio,
        idf=idf,
        page_label_map=alignment.page_label_map,
    )

    pinned_link = SegmentGroupLink(
        link_id=f"lnk_{anchor.anchor_id}",
        pivot_segment_ids=anchor.pivot_segment_ids,
        edition_segment_ids=anchor.edition_segment_ids,
        confidence=1.0,
        method="manual",
        locked=True,
        stale=False,
        pivot_revision=pivot_segments.source_revision,
        edition_revision=target_segments.source_revision,
    )

    alignment.manual_anchors = kept_anchors
    alignment.segment_links = [
        *prefix_links,
        *_links_from_steps(
            p_body, t_body, steps_before, pivot_segments.source_revision, target_segments.source_revision
        ),
        pinned_link,
        *_links_from_steps(
            p_body, t_body, steps_after, pivot_segments.source_revision, target_segments.source_revision
        ),
        *suffix_links,
    ]
    return alignment, anchor


def remove_manual_anchor(
    *,
    alignment: AlignmentFile,
    anchor_id: str,
    pivot_doc: DocSlotInfo,
    target_doc: DocSlotInfo,
    pivot_toc: TocDocument,
    target_toc: TocDocument,
    pivot_segments: SegmentsDocument,
    target_segments: SegmentsDocument,
) -> AlignmentFile:
    """Remove a manual anchor and recompute its local window automatically."""
    target = next((a for a in alignment.manual_anchors if a.anchor_id == anchor_id), None)
    if target is None:
        raise FileNotFoundError(f"未找到人工锚点: {anchor_id}")

    remaining_anchors = [a for a in alignment.manual_anchors if a.anchor_id != anchor_id]
    same_lang = (pivot_doc.language or "").split("-")[0].lower() == (target_doc.language or "").split("-")[0].lower()
    p_body = extract_body_segments(pivot_segments, pivot_toc, include_trigrams=same_lang)
    t_body = extract_body_segments(target_segments, target_toc, include_trigrams=same_lang)
    p_id_to_idx = {s.record.segment_id: s.idx for s in p_body}
    t_id_to_idx = {s.record.segment_id: s.idx for s in t_body}

    anchor_link_idx = next(
        (i for i, lnk in enumerate(alignment.segment_links) if lnk.link_id == f"lnk_{anchor_id}"),
        None,
    )
    if anchor_link_idx is None:
        alignment.manual_anchors = remaining_anchors
        return alignment

    apis = [p_id_to_idx[sid] for sid in target.pivot_segment_ids if sid in p_id_to_idx]
    atis = [t_id_to_idx[sid] for sid in target.edition_segment_ids if sid in t_id_to_idx]
    ap0 = min(apis) if apis else 0
    ap1 = (max(apis) + 1) if apis else 0
    at0 = min(atis) if atis else 0
    at1 = (max(atis) + 1) if atis else 0
    (
        left_link_idx,
        right_link_idx,
        left_p_end,
        left_t_end,
        right_p_start,
        right_t_start,
    ) = _neighbor_trusted_bounds(
        alignment,
        p_id_to_idx,
        t_id_to_idx,
        p_start=ap0,
        p_end=ap1,
        t_start=at0,
        t_end=at1,
        skip_link_idx=anchor_link_idx,
    )
    right_p_start = min(right_p_start, len(p_body))
    right_t_start = min(right_t_start, len(t_body))

    prefix_links = alignment.segment_links[: left_link_idx + 1] if left_link_idx is not None else []
    suffix_links = alignment.segment_links[right_link_idx:] if right_link_idx is not None else []

    idf = _compute_idf(p_body + t_body)
    ratio = 1.0 if same_lang else _estimate_len_ratio(p_body, t_body)
    steps = _solve_interval(
        p_body,
        t_body,
        left_p_end,
        right_p_start,
        left_t_end,
        right_t_start,
        same_lang=same_lang,
        len_ratio_prior=ratio,
        idf=idf,
        page_label_map=alignment.page_label_map,
    )
    alignment.manual_anchors = remaining_anchors
    alignment.segment_links = [
        *prefix_links,
        *_links_from_steps(
            p_body, t_body, steps, pivot_segments.source_revision, target_segments.source_revision
        ),
        *suffix_links,
    ]
    return alignment


def summarize_alignment(alignment: AlignmentFile) -> dict[str, int]:
    """Compute confidence & lock breakdown for AlignmentStats."""
    high = medium = low = locked = stale = 0
    for lnk in alignment.segment_links:
        if lnk.stale:
            stale += 1
        if lnk.locked:
            locked += 1
        if lnk.confidence >= 0.78:
            high += 1
        elif lnk.confidence >= 0.52:
            medium += 1
        else:
            low += 1
    return {
        "chapter_count": len(alignment.chapter_map),
        "link_count": len(alignment.segment_links),
        "high_confidence_count": high,
        "medium_confidence_count": medium,
        "low_confidence_count": low,
        "locked_count": locked,
        "stale_count": stale,
        "manual_anchor_count": len(alignment.manual_anchors),
    }
