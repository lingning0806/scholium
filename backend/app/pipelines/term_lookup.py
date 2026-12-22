"""Deterministic (zero-AI) term context lookup and cross-page book examples."""
from __future__ import annotations

import re
from typing import Iterable

from pydantic import BaseModel, Field

from app.config import Settings
from app.pipelines.content_refresh import sync_edition_segments
from app.pipelines.term_audit import (
    ExtraTermInput,
    _cjk_ratio,
    _fold_space,
    _infer_foreign_lang,
    _split_original_forms,
    _split_zh_variants,
)
from app.pipelines.translation_check import load_aligned_pair
from app.schemas.segments import SegmentRecord
from app.storage.assets_readonly import ReadonlyAssetsGateway, _lang_compatible, _normalize_lang
from app.storage.pack_store import PackStore

_SENT_BOUNDARY_RE = re.compile(r"[.!?。？！；;\n]+")
_WHITESPACE_RE = re.compile(r"\s+")
_CJK_INTER_SPACE_RE = re.compile(r"([\u3400-\u9fff\uf900-\ufaff])\s+(?=[\u3400-\u9fff\uf900-\ufaff])")
_MAX_ALIGNED_TEXT_CHARS = 1600
_MAX_SENTENCE_CHARS = 320
_MAX_SNIPPET_CHARS = 200
_MAX_PAIRED_SNIPPET_CHARS = 120


class TermContextLookupRequest(BaseModel):
    query: str = Field(min_length=1, max_length=80)
    source_edition_id: str = "primary"
    source_segment_id: str | None = None
    source_page_num: int | None = Field(default=None, ge=1)
    target_edition_id: str | None = None
    extra_terms: list[ExtraTermInput] = Field(default_factory=list, max_length=60)
    max_examples: int = Field(default=8, ge=1, le=20)


class TermSpanHighlight(BaseModel):
    start: int
    end: int
    matched_text: str
    canonical_term: str
    source_label: str
    gloss: str = ""


class TermCandidateSummary(BaseModel):
    canonical_term: str
    zh: str
    source_label: str
    gloss: str = ""
    matched_in_segment: bool = False


class TermBookExample(BaseModel):
    edition_id: str
    edition_label: str
    page_num: int
    page_label: str
    segment_id: str
    matched_text: str
    canonical_term: str
    snippet: str
    match_start: int
    match_end: int
    paired_snippet: str = ""
    paired_page_num: int | None = None


class TermContextLookupResult(BaseModel):
    query: str
    query_is_cjk: bool
    source_edition_id: str
    source_segment_id: str | None = None
    source_page_num: int | None = None
    target_edition_id: str | None = None
    target_edition_label: str = ""
    target_pages: list[int] = Field(default_factory=list)
    target_page_labels: list[str] = Field(default_factory=list)
    aligned_text: str = ""
    matched_sentence: str = ""
    sentence_spans: list[TermSpanHighlight] = Field(default_factory=list)
    aligned_spans: list[TermSpanHighlight] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    candidates: list[TermCandidateSummary] = Field(default_factory=list)
    examples_edition_id: str = ""
    examples_edition_label: str = ""
    examples_total: int = 0
    examples: list[TermBookExample] = Field(default_factory=list)
    notice: str = ""


def _compile_inflected_pattern(
    term: str,
    *,
    lang: str = "",
    case_sensitive: bool = False,
) -> re.Pattern[str]:
    tokens = [t for t in term.strip().split() if t]
    if not tokens:
        return re.compile(r"(?!x)x")
    norm_lang = _normalize_lang(lang)
    parts: list[str] = []
    for idx, tok in enumerate(tokens):
        is_last = idx == len(tokens) - 1
        escaped = re.escape(tok)
        if is_last and tok.isalpha() and len(tok) >= 3:
            lower = tok.lower()
            if len(tok) == 3:
                parts.append(f"{escaped}(?:s|es)?")
            elif lower.endswith("ism") and len(tok) >= 6:
                stem = re.escape(tok[:-3])
                parts.append(f"(?:{stem}(?:ism|isms|ist|ists|istic|istically))")
            elif lower.endswith("ist") and len(tok) >= 6:
                stem = re.escape(tok[:-3])
                parts.append(f"(?:{stem}(?:ist|ists|ism|isms|istic|istically))")
            elif lower.endswith("ity") and len(tok) >= 6:
                stem = re.escape(tok[:-3])
                parts.append(f"(?:{stem}(?:ity|ities|ic|ical|ically))")
            elif lower.endswith("y") and len(tok) >= 4:
                stem = re.escape(tok[:-1])
                parts.append(f"(?:{stem}(?:y|ies|ied|ying))")
            elif lower.endswith("e") and len(tok) >= 4:
                stem = re.escape(tok[:-1])
                parts.append(f"(?:{stem}(?:e|es|ed|er|ers|en|ing))")
            elif norm_lang == "de":
                parts.append(f"{escaped}(?:s|es|e|en|er|ern|n|t|te|ten)?")
            else:
                parts.append(f"{escaped}(?:s|es|ed|ing|er|ers|e|en|n|t|te|ten|ic|ical|ism|ist|ists)?")
        else:
            parts.append(escaped)
    expr = r"\s+".join(parts)
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(
        rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ]){expr}(?![A-Za-zÀ-ÖØ-öø-ÿ])",
        flags,
    )


def _is_de_noun(term: str, lang: str) -> bool:
    return _normalize_lang(lang) == "de" and bool(term[:1].isupper())


def _is_cjk_query(query: str) -> bool:
    return _cjk_ratio(query) > 0.3


def _zh_match_rank(query: str, variants: list[str]) -> int:
    q = _WHITESPACE_RE.sub("", query.strip())
    if not q:
        return 0
    best = 0
    for v in variants:
        vc = _WHITESPACE_RE.sub("", v.strip())
        if not vc:
            continue
        if vc == q:
            return 3
        if len(q) >= 2 and q in vc:
            best = max(best, 2)
        elif len(vc) >= 2 and vc in q:
            best = max(best, 1)
    return best


def _resolve_target_edition_id(
    store: PackStore,
    book_id: str,
    src_edition_id: str,
    src_lang: str,
    explicit_target: str | None,
) -> str | None:
    manifest = store.get_manifest(book_id)
    if explicit_target and explicit_target.strip():
        try:
            _, res = store.resolve_edition(book_id, explicit_target.strip())
            if res.edition_id != src_edition_id:
                return res.edition_id
        except (FileNotFoundError, ValueError):
            return None

    pivot_id = manifest.alignment_pivot_id
    candidates: list[tuple[str, str]] = []
    if src_edition_id == pivot_id:
        for ed in manifest.editions:
            if ed.edition_id == src_edition_id:
                continue
            try:
                al = store.get_edition_alignment(book_id, ed.edition_id)
                if al.segment_links:
                    candidates.append((ed.edition_id, ed.doc.language))
            except Exception:
                continue
    else:
        # Source is a secondary edition; aligned counterpart is the pivot edition.
        try:
            al = store.get_edition_alignment(book_id, src_edition_id)
            if al.segment_links:
                _, piv = store.resolve_edition(book_id, pivot_id)
                candidates.append((piv.edition_id, piv.doc.language))
        except Exception:
            pass

    if not candidates:
        return None

    src_is_zh = (src_lang or "").lower().startswith("zh")

    def _score(item: tuple[str, str]) -> int:
        lang = (item[1] or "").lower()
        cand_is_zh = lang.startswith("zh")
        if src_is_zh:
            return 2 if (lang and not cand_is_zh) else (1 if not cand_is_zh else 0)
        return 2 if cand_is_zh else 0

    candidates.sort(key=_score, reverse=True)
    return candidates[0][0]


def _seg_pages(seg: SegmentRecord) -> tuple[list[int], list[str]]:
    pages = sorted({f.page_num for f in seg.fragments if f.page_num >= 1})
    labels: list[str] = []
    seen: set[str] = set()
    for f in seg.fragments:
        lbl = (f.page_label or "").strip() or (str(f.page_num) if f.page_num >= 1 else "")
        if lbl and lbl not in seen:
            seen.add(lbl)
            labels.append(lbl)
    if not labels:
        labels = [str(p) for p in pages]
    return pages, labels


def _find_source_segment(
    segments: list[SegmentRecord],
    source_page_num: int,
    query: str,
) -> SegmentRecord | None:
    on_page: list[SegmentRecord] = []
    for seg in segments:
        pages, _ = _seg_pages(seg)
        if source_page_num in pages or (pages and pages[0] <= source_page_num <= pages[-1]):
            on_page.append(seg)
    if not on_page:
        return None
    q_fold = _fold_space(query).casefold()
    q_compact = _WHITESPACE_RE.sub("", query).casefold()
    for seg in on_page:
        text_fold = _fold_space(seg.text).casefold()
        text_compact = _WHITESPACE_RE.sub("", seg.text).casefold()
        if (q_fold and q_fold in text_fold) or (q_compact and q_compact in text_compact):
            return seg
    return on_page[0]


def _extract_sentence_window(
    text: str,
    span_start: int,
    span_end: int,
    all_spans: list[TermSpanHighlight],
) -> tuple[str, list[TermSpanHighlight]]:
    if not text:
        return "", []
    start = 0
    for m in _SENT_BOUNDARY_RE.finditer(text):
        if m.end() <= span_start:
            start = m.end()
        else:
            break
    end = len(text)
    for m in _SENT_BOUNDARY_RE.finditer(text):
        if m.start() >= span_end:
            end = m.end()
            break
    # Trim leading whitespace while keeping exact offsets.
    while start < span_start and text[start].isspace():
        start += 1
    while end > span_end and text[end - 1].isspace():
        end -= 1
    if end - start > _MAX_SENTENCE_CHARS:
        center = (span_start + span_end) // 2
        half = _MAX_SENTENCE_CHARS // 2
        win_start = max(start, min(span_start, center - half))
        win_end = min(end, max(span_end, win_start + _MAX_SENTENCE_CHARS))
        win_start = max(start, win_end - _MAX_SENTENCE_CHARS)
        start, end = win_start, win_end
    sentence = text[start:end]
    prefix = ""
    if start > 0 and not text[start - 1].isspace() and text[start - 1] not in ".!?。？！；;\n":
        prefix = "…"
    elif start > 0 and text[start : start + 1] and end - start >= _MAX_SENTENCE_CHARS - 2:
        prefix = "…"
    suffix = "…" if end < len(text) and text[end - 1] not in ".!?。？！；;\n" else ""
    shift = len(prefix)
    full = f"{prefix}{sentence}{suffix}"
    rel_spans: list[TermSpanHighlight] = []
    for sp in all_spans:
        if sp.start >= start and sp.end <= end:
            rel_spans.append(
                sp.model_copy(
                    update={
                        "start": sp.start - start + shift,
                        "end": sp.end - start + shift,
                    }
                )
            )
    return full, rel_spans


def _build_snippet(text: str, m_start: int, m_end: int, limit: int = _MAX_SNIPPET_CHARS) -> tuple[str, int, int]:
    cleaned = text.strip()
    lead_trim = len(text) - len(text.lstrip())
    s = max(0, m_start - lead_trim)
    e = max(s, min(len(cleaned), m_end - lead_trim))
    if len(cleaned) <= limit:
        return cleaned, s, e
    center = (s + e) // 2
    half = limit // 2
    win_start = max(0, min(s, center - half))
    win_end = min(len(cleaned), max(e, win_start + limit))
    win_start = max(0, win_end - limit)
    if win_start > 0:
        sp = cleaned.find(" ", win_start, s)
        if sp != -1 and sp - win_start < 18:
            win_start = sp + 1
    if win_end < len(cleaned):
        sp = cleaned.rfind(" ", e, win_end)
        if sp != -1 and win_end - sp < 18:
            win_end = sp
    prefix = "…" if win_start > 0 else ""
    suffix = "…" if win_end < len(cleaned) else ""
    snip = f"{prefix}{cleaned[win_start:win_end]}{suffix}"
    offset = len(prefix) - win_start
    return snip, s + offset, e + offset


def _truncate_text(text: str, limit: int) -> str:
    compact = _fold_space(text)
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


def _dedupe_preserve(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        s = item.strip()
        if not s:
            continue
        k = s.casefold()
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out


def _collect_lookup_candidates(
    store: PackStore,
    settings: Settings,
    book_id: str,
    query: str,
    *,
    query_is_cjk: bool,
    foreign_lang: str,
    extra_terms: list[ExtraTermInput],
) -> list[tuple[int, int, str, str, str, str, str]]:
    """Return candidate tuples: (match_rank, priority, target_term, zh_label, source_label, gloss, lang).

    priority: 0 = book_glossary, 1 = extra_terms (personal/basics), 2 = local term bank/DLC.
    target_term is foreign when query_is_cjk else Chinese (or query itself for direct foreign lookup).
    """
    raw: list[tuple[int, int, str, str, str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(rank: int, prio: int, term: str, zh: str, source_label: str, gloss: str, lang: str = "") -> None:
        t = term.strip()
        if len(t) < 2 and not _is_cjk_query(t):
            return
        if not t:
            return
        key = (t.casefold(), zh.strip())
        if key in seen:
            return
        seen.add(key)
        raw.append((rank, prio, t, zh.strip(), source_label, (gloss or "").strip(), _normalize_lang(lang)))

    # 1. Book glossary (highest priority)
    try:
        glossary = store.get_glossary(book_id)
    except Exception:
        glossary = []
    for entry in glossary:
        orig_forms = _split_original_forms(entry.original_term)
        zh_vars = _split_zh_variants(entry.standard_zh)
        if query_is_cjk:
            rank = _zh_match_rank(query, zh_vars)
            if rank > 0:
                for orig in orig_forms:
                    _add(rank, 0, orig, entry.standard_zh, "本书术语", entry.book_specific_sense or "", "")
        else:
            q_cf = query.strip().casefold()
            for orig in orig_forms:
                o_cf = orig.casefold()
                rank = 3 if o_cf == q_cf else (2 if q_cf in o_cf or o_cf in q_cf else 0)
                if rank > 0:
                    for zv in zh_vars:
                        _add(rank, 0, zv, entry.standard_zh, "本书术语", entry.book_specific_sense or "", "")

    # 2. Caller extra_terms (personal dictionary + built-in 150 reading aids matched on client)
    for extra in extra_terms:
        orig_forms = _split_original_forms(extra.original)
        zh_vars = _split_zh_variants(extra.preferred)
        if query_is_cjk:
            rank = _zh_match_rank(query, zh_vars)
            if rank > 0:
                for orig in orig_forms:
                    _add(rank, 1, orig, extra.preferred, "词库/简释", "", "")
        else:
            q_cf = query.strip().casefold()
            for orig in orig_forms:
                o_cf = orig.casefold()
                rank = 3 if o_cf == q_cf else (2 if q_cf in o_cf or o_cf in q_cf else 0)
                if rank > 0:
                    for zv in zh_vars:
                        _add(rank, 1, zv, extra.preferred, "词库/简释", "", "")

    # 3. Local curated term bank & enabled DLC term packs (read-only)
    try:
        bank_hits = ReadonlyAssetsGateway(settings).lookup_term_bank(
            query,
            limit=40,
            language="",
            strict_german_case=False,
        )
    except Exception:
        bank_hits = []
    for item in bank_hits:
        item_lang = str(item.get("lang", "") or "")
        orig_forms = [
            f.strip()
            for orig in item.get("original_terms", [])
            for f in _split_original_forms(str(orig))
        ]
        zh_str = str(item.get("standard_zh", "") or "")
        zh_vars = _split_zh_variants(zh_str)
        src_file = str(item.get("source_file", "") or "主库")
        src_label = f"术语主库·{src_file}"
        notes = str(item.get("notes", "") or "")
        if query_is_cjk:
            compatible = _lang_compatible(item_lang, foreign_lang)
            rank = _zh_match_rank(query, zh_vars)
            if rank > 0:
                for orig in orig_forms:
                    # Keep strict language isolation for short terms (<=3 chars, e.g. de "All" vs en "all").
                    # Allow longer cross-lingual cognates (e.g. de "System" for en "system") at lower priority.
                    if not compatible and (len(orig) < 4 or rank < 3):
                        continue
                    eff_prio = 2 if compatible else 3
                    _add(rank, eff_prio, orig, zh_str, src_label, notes, item_lang)
        else:
            q_cf = query.strip().casefold()
            best_rank = 0
            for orig in orig_forms:
                o_cf = orig.casefold()
                if o_cf == q_cf:
                    best_rank = 3
                    break
                if q_cf in o_cf or o_cf in q_cf:
                    best_rank = max(best_rank, 2)
            if best_rank > 0:
                for zv in zh_vars:
                    _add(best_rank, 2, zv, zh_str, src_label, notes, item_lang)

    # Sort: exact zh/orig match first, then higher source priority, then longer term first
    raw.sort(key=lambda x: (-x[0], x[1], -len(x[2])))
    return raw


def _match_spans_in_text(
    text: str,
    candidates: list[tuple[int, int, str, str, str, str, str]],
    *,
    target_is_cjk: bool,
    target_lang: str,
) -> tuple[list[TermSpanHighlight], set[tuple[str, str]]]:
    if not text or not candidates:
        return [], set()
    occupied: list[tuple[int, int]] = []
    spans: list[TermSpanHighlight] = []
    matched_keys: set[tuple[str, str]] = set()

    # Prefer longest terms when resolving overlapping spans, while respecting exact-match rank & priority
    ordered = sorted(candidates, key=lambda x: (-x[0], x[1], -len(x[2])))
    for _rank, _prio, term, zh, src_label, gloss, lang in ordered:
        eff_lang = lang or target_lang
        if target_is_cjk:
            # Direct substring match for Chinese translations
            escaped = re.escape(term)
            pattern = re.compile(escaped)
        else:
            strict_case = _is_de_noun(term, eff_lang) and (
                _normalize_lang(target_lang) == "de" or len(term) <= 3
            )
            pattern = _compile_inflected_pattern(
                term,
                lang=eff_lang,
                case_sensitive=strict_case,
            )
        for m in pattern.finditer(text):
            s, e = m.span()
            if any(not (e <= os or s >= oe) for os, oe in occupied):
                continue
            occupied.append((s, e))
            spans.append(
                TermSpanHighlight(
                    start=s,
                    end=e,
                    matched_text=m.group(0),
                    canonical_term=term,
                    source_label=src_label,
                    gloss=gloss,
                )
            )
            matched_keys.add((term.casefold(), zh))

    spans.sort(key=lambda sp: sp.start)
    return spans, matched_keys


def _build_reverse_alignment_index(
    store: PackStore,
    book_id: str,
    src_id: str,
    tgt_id: str,
) -> tuple[dict[str, SegmentRecord], dict[str, list[str]]]:
    """Return (source_segments_by_id, target_segment_id -> [source_segment_ids])."""
    manifest = store.get_manifest(book_id)
    pivot_id = manifest.alignment_pivot_id
    if pivot_id not in (src_id, tgt_id):
        return {}, {}
    reverse = src_id != pivot_id
    aligned_ed_id = src_id if reverse else tgt_id
    try:
        alignment = store.get_edition_alignment(book_id, aligned_ed_id)
        _, src_res = store.resolve_edition(book_id, src_id)
        src_segs, _, _ = sync_edition_segments(
            store, book_id, src_res.edition_id, src_res.doc, persist=False, sync_ocr=True, manifest=manifest
        )
    except Exception:
        return {}, {}

    src_by_id = {s.segment_id: s for s in src_segs.segments}
    tgt_to_src: dict[str, list[str]] = {}
    sorted_links = sorted(
        alignment.segment_links,
        key=lambda lnk: (1 if lnk.locked else 0, lnk.confidence),
        reverse=True,
    )
    for lnk in sorted_links:
        s_ids = list(lnk.edition_segment_ids if reverse else lnk.pivot_segment_ids)
        t_ids = list(lnk.pivot_segment_ids if reverse else lnk.edition_segment_ids)
        if not s_ids or not t_ids:
            continue
        for tid in t_ids:
            if tid not in tgt_to_src:
                tgt_to_src[tid] = s_ids
    return src_by_id, tgt_to_src


def _search_examples(
    segments: list[SegmentRecord],
    *,
    edition_id: str,
    edition_label: str,
    search_terms: list[tuple[str, str]],
    is_cjk_target: bool,
    target_lang: str = "",
    exclude_seg_ids: set[str],
    exclude_pages: set[int],
    max_examples: int,
    src_by_id: dict[str, SegmentRecord] | None = None,
    tgt_to_src: dict[str, list[str]] | None = None,
) -> tuple[int, list[TermBookExample]]:
    """Search segments for (canonical_term, lang) patterns and prioritize cross-page hits."""
    if not segments or not search_terms:
        return 0, []

    compiled: list[tuple[str, re.Pattern[str]]] = []
    seen_terms: set[str] = set()
    for term, lang in search_terms:
        clean = term.strip()
        if not clean or clean.casefold() in seen_terms:
            continue
        seen_terms.add(clean.casefold())
        if is_cjk_target:
            pat = re.compile(re.escape(clean))
        else:
            strict_case = _is_de_noun(clean, lang) and (
                _normalize_lang(target_lang) == "de" or len(clean) <= 3
            )
            pat = _compile_inflected_pattern(
                clean,
                lang=lang,
                case_sensitive=strict_case,
            )
        compiled.append((clean, pat))
    if not compiled:
        return 0, []

    cross_page: list[TermBookExample] = []
    same_page: list[TermBookExample] = []
    total = 0

    for seg in segments:
        if seg.segment_id in exclude_seg_ids:
            continue
        text = seg.text or ""
        if not text.strip():
            continue
        best_hit: tuple[str, re.Match[str]] | None = None
        for canon, pat in compiled:
            m = pat.search(text)
            if m is not None:
                if best_hit is None or m.start() < best_hit[1].start():
                    best_hit = (canon, m)
        if best_hit is None:
            continue
        total += 1
        canon, m = best_hit
        pages, labels = _seg_pages(seg)
        pg = pages[0] if pages else 1
        lbl = labels[0] if labels else str(pg)
        if seg.fragments:
            for frag in seg.fragments:
                if frag.page_num >= 1 and frag.char_end > frag.char_start:
                    if frag.char_start <= m.start() < frag.char_end or (
                        frag.char_start < m.end() <= frag.char_end
                    ):
                        pg = frag.page_num
                        lbl = (frag.page_label or "").strip() or str(frag.page_num)
                        break
        is_cross = bool(exclude_pages) and pg not in exclude_pages
        bucket = cross_page if is_cross else same_page
        if len(bucket) >= max_examples:
            continue
        snippet, ms, me = _build_snippet(text, m.start(), m.end())
        paired_snippet = ""
        paired_page_num: int | None = None
        if src_by_id and tgt_to_src and seg.segment_id in tgt_to_src:
            p_ids = tgt_to_src[seg.segment_id]
            p_recs = [src_by_id[pid] for pid in p_ids if pid in src_by_id]
            if p_recs:
                paired_snippet = _truncate_text(" ".join(r.text for r in p_recs), _MAX_PAIRED_SNIPPET_CHARS)
                p_pages, _ = _seg_pages(p_recs[0])
                paired_page_num = p_pages[0] if p_pages else None
        bucket.append(
            TermBookExample(
                edition_id=edition_id,
                edition_label=edition_label,
                page_num=pg,
                page_label=lbl,
                segment_id=seg.segment_id,
                matched_text=m.group(0),
                canonical_term=canon,
                snippet=snippet,
                match_start=ms,
                match_end=me,
                paired_snippet=paired_snippet,
                paired_page_num=paired_page_num,
            )
        )

    combined = (cross_page + same_page)[:max_examples]
    return total, combined


def _normalize_lookup_query(raw: str) -> str:
    folded = _fold_space(raw)
    return _CJK_INTER_SPACE_RE.sub(r"\1", folded)


def lookup_term_in_context(
    store: PackStore,
    settings: Settings,
    book_id: str,
    req: TermContextLookupRequest,
) -> TermContextLookupResult:
    """Resolve a clicked/selected term against the aligned segment and gather cross-page examples."""
    query = _normalize_lookup_query(req.query)
    if not query:
        raise ValueError("检索词不能为空。")

    manifest, src_res = store.resolve_edition(book_id, req.source_edition_id or "primary")
    src_id = src_res.edition_id
    src_label = src_res.short_label or src_res.label
    query_is_cjk = _is_cjk_query(query)

    src_segs_doc, _, _ = sync_edition_segments(
        store, book_id, src_id, src_res.doc, persist=False, sync_ocr=True, manifest=manifest
    )

    source_segment_id = (req.source_segment_id or "").strip() or None
    source_page_num = req.source_page_num
    src_seg: SegmentRecord | None = None
    if source_segment_id:
        src_seg = next((s for s in src_segs_doc.segments if s.segment_id == source_segment_id), None)
    if src_seg is None and source_page_num is not None:
        src_seg = _find_source_segment(src_segs_doc.segments, source_page_num, query)
        if src_seg is not None:
            source_segment_id = src_seg.segment_id
    if src_seg is not None and source_page_num is None:
        s_pages, _ = _seg_pages(src_seg)
        if s_pages:
            source_page_num = s_pages[0]

    target_edition_id = _resolve_target_edition_id(
        store, book_id, src_id, src_res.doc.language, req.target_edition_id
    )
    target_edition_label = ""
    target_lang = ""
    target_pages: list[int] = []
    target_page_labels: list[str] = []
    target_seg_ids: set[str] = set()
    aligned_text_raw = ""
    notice = ""

    tgt_res = None
    if target_edition_id:
        try:
            _, tgt_res = store.resolve_edition(book_id, target_edition_id)
            target_edition_label = tgt_res.short_label or tgt_res.label
            target_lang = tgt_res.doc.language or ""
        except (FileNotFoundError, ValueError):
            target_edition_id = None
            tgt_res = None

    if target_edition_id and tgt_res is not None and source_segment_id:
        try:
            pair = load_aligned_pair(store, book_id, src_id, source_segment_id, target_edition_id)
            aligned_text_raw = pair.target_text
            target_seg_ids = set(pair.target_segment_ids)
            tgt_segs_doc, _, _ = sync_edition_segments(
                store, book_id, target_edition_id, tgt_res.doc, persist=False, sync_ocr=True, manifest=manifest
            )
            tgt_recs = [s for s in tgt_segs_doc.segments if s.segment_id in target_seg_ids]
            all_pages: list[int] = []
            all_labels: list[str] = []
            for r in tgt_recs:
                ps, ls = _seg_pages(r)
                all_pages.extend(ps)
                all_labels.extend(ls)
            target_pages = sorted(set(all_pages))
            target_page_labels = _dedupe_preserve(all_labels) or [str(p) for p in target_pages]
        except (FileNotFoundError, ValueError):
            aligned_text_raw = ""

    # Determine effective foreign language for filtering term bank entries
    if query_is_cjk:
        inferred_lang = _infer_foreign_lang(aligned_text_raw, target_lang)
    else:
        inferred_lang = _infer_foreign_lang(src_seg.text if src_seg else query, src_res.doc.language)

    candidates_raw = _collect_lookup_candidates(
        store,
        settings,
        book_id,
        query,
        query_is_cjk=query_is_cjk,
        foreign_lang=inferred_lang,
        extra_terms=req.extra_terms,
    )

    aligned_is_cjk = _cjk_ratio(aligned_text_raw) > 0.3 if aligned_text_raw else (not query_is_cjk)
    aligned_display = aligned_text_raw[:_MAX_ALIGNED_TEXT_CHARS]
    if len(aligned_text_raw) > _MAX_ALIGNED_TEXT_CHARS:
        aligned_display = aligned_display.rstrip() + "…"

    aligned_spans: list[TermSpanHighlight] = []
    matched_keys: set[tuple[str, str]] = set()
    matched_sentence = ""
    sentence_spans: list[TermSpanHighlight] = []

    if aligned_display:
        match_cands = list(candidates_raw)
        # If query is foreign and target is also non-CJK (e.g. direct foreign lookup), still match query directly
        if not query_is_cjk and not aligned_is_cjk:
            match_cands.insert(0, (3, 0, query, "", "当前选中", "", inferred_lang))
        aligned_spans, matched_keys = _match_spans_in_text(
            aligned_display,
            match_cands,
            target_is_cjk=aligned_is_cjk,
            target_lang=inferred_lang,
        )
        if aligned_spans:
            first_sp = aligned_spans[0]
            matched_sentence, sentence_spans = _extract_sentence_window(
                aligned_display, first_sp.start, first_sp.end, aligned_spans
            )
        else:
            notice = "未在词表中自动定位到对应原词，已展示当前对齐原段供核对。"

    matched_terms = _dedupe_preserve(sp.matched_text for sp in aligned_spans)

    candidate_summaries: list[TermCandidateSummary] = []
    seen_sum: set[tuple[str, str]] = set()
    for _rank, _prio, term, zh, cand_src_label, gloss, _lang in candidates_raw:
        k = (term.casefold(), zh)
        if k in seen_sum:
            continue
        seen_sum.add(k)
        candidate_summaries.append(
            TermCandidateSummary(
                canonical_term=term,
                zh=zh,
                source_label=cand_src_label,
                gloss=gloss,
                matched_in_segment=(k in matched_keys),
            )
        )
    candidate_summaries.sort(key=lambda c: (0 if c.matched_in_segment else 1))
    candidate_summaries = candidate_summaries[:12]

    # Cross-page book examples
    examples_edition_id = src_id
    examples_edition_label = src_label
    examples_total = 0
    examples: list[TermBookExample] = []

    if aligned_spans and target_edition_id and tgt_res is not None:
        search_pairs: list[tuple[str, str]] = []
        seen_canon: set[str] = set()
        for sp in aligned_spans:
            cf = sp.canonical_term.casefold()
            if cf not in seen_canon:
                seen_canon.add(cf)
                cand_lang = next(
                    (c_lang for _, _, t, _, _, _, c_lang in candidates_raw if t.casefold() == cf and c_lang),
                    inferred_lang,
                )
                search_pairs.append((sp.canonical_term, cand_lang))
            if len(search_pairs) >= 3:
                break
        try:
            tgt_segs_doc, _, _ = sync_edition_segments(
                store, book_id, target_edition_id, tgt_res.doc, persist=False, sync_ocr=True, manifest=manifest
            )
            src_by_id, tgt_to_src = _build_reverse_alignment_index(store, book_id, src_id, target_edition_id)
            examples_total, examples = _search_examples(
                tgt_segs_doc.segments,
                edition_id=target_edition_id,
                edition_label=target_edition_label,
                search_terms=search_pairs,
                is_cjk_target=aligned_is_cjk,
                target_lang=inferred_lang,
                exclude_seg_ids=target_seg_ids,
                exclude_pages=set(target_pages),
                max_examples=req.max_examples,
                src_by_id=src_by_id,
                tgt_to_src=tgt_to_src,
            )
            examples_edition_id = target_edition_id
            examples_edition_label = target_edition_label
        except Exception:
            examples_total, examples = 0, []

    if not examples:
        exclude_src_ids = {source_segment_id} if source_segment_id else set()
        exclude_src_pages = {source_page_num} if source_page_num is not None else set()
        fallback_terms: list[tuple[str, str]] = [(query, inferred_lang if not query_is_cjk else "")]
        examples_total, examples = _search_examples(
            src_segs_doc.segments,
            edition_id=src_id,
            edition_label=src_label,
            search_terms=fallback_terms,
            is_cjk_target=query_is_cjk,
            exclude_seg_ids=exclude_src_ids,
            exclude_pages=exclude_src_pages,
            max_examples=req.max_examples,
        )
        examples_edition_id = src_id
        examples_edition_label = src_label

    if not aligned_display and not target_edition_id and not notice:
        notice = "本书尚未挂载对齐版本，已为你检索本书跨页例句。"

    return TermContextLookupResult(
        query=query,
        query_is_cjk=query_is_cjk,
        source_edition_id=src_id,
        source_segment_id=source_segment_id,
        source_page_num=source_page_num,
        target_edition_id=target_edition_id,
        target_edition_label=target_edition_label,
        target_pages=target_pages,
        target_page_labels=target_page_labels,
        aligned_text=aligned_display,
        matched_sentence=matched_sentence,
        sentence_spans=sentence_spans,
        aligned_spans=aligned_spans,
        matched_terms=matched_terms,
        candidates=candidate_summaries,
        examples_edition_id=examples_edition_id,
        examples_edition_label=examples_edition_label,
        examples_total=examples_total,
        examples=examples,
        notice=notice,
    )
