"""Deterministic (zero-AI) terminology alignment audit between bilingual editions."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.config import Settings
from app.pipelines.content_refresh import sync_edition_segments
from app.schemas.segments import SegmentRecord
from app.storage.assets_readonly import ReadonlyAssetsGateway, _normalize_lang
from app.storage.pack_store import PackStore

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PARENS_RE = re.compile(r"[（(][^）)]*[）)]")
_WHITESPACE_RE = re.compile(r"\s+")
_FOREIGN_SPLIT_RE = re.compile(r"\s*(?:/|;|；|,)\s*")
_ZH_SPLIT_RE = re.compile(r"\s*(?:/|／|、|;|；|,|，|\s+或\s+)\s*")


class ExtraTermInput(BaseModel):
    original: str = Field(min_length=1, max_length=120)
    preferred: str = Field(min_length=1, max_length=120)


class TermCandidate(BaseModel):
    original_terms: list[str]
    expected_zh: list[str]
    source: Literal["book_glossary", "term_bank", "personal"]
    source_label: str
    notes: str = ""
    lang: str = ""


_DE_STOP = re.compile(r"\b(?:der|die|das|und|ist|nicht|für|eine|einer|einem|mit|von|zu|als|auch|sich|des|den|dem)\b|[äöüß]", re.IGNORECASE)
_EN_STOP = re.compile(r"\b(?:the|and|of|is|that|with|for|to|in|are|which|this|from|not|would|why|or)\b", re.IGNORECASE)
_FR_STOP = re.compile(r"\b(?:le|la|les|des|une|est|dans|pour|avec|que|qui|par|sur|pas|aux)\b|[éèêàçœ]", re.IGNORECASE)


def _infer_foreign_lang(foreign_text: str, explicit_lang: str) -> str:
    norm = _normalize_lang(explicit_lang)
    if norm in ("de", "en", "fr"):
        return norm
    if not foreign_text.strip():
        return ""
    scores = {
        "de": len(_DE_STOP.findall(foreign_text)),
        "en": len(_EN_STOP.findall(foreign_text)),
        "fr": len(_FR_STOP.findall(foreign_text)),
    }
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    if ranked[0][1] >= 2 and ranked[0][1] - ranked[1][1] >= 2:
        return ranked[0][0]
    return ""


class TermAuditHit(BaseModel):
    original_term: str
    matched_foreign: str
    expected_zh: list[str]
    matched_zh: str | None = None
    status: Literal["aligned", "mismatch"]
    source: Literal["book_glossary", "term_bank", "personal"]
    source_label: str
    notes: str = ""


class TermAuditResult(BaseModel):
    total_checked: int = 0
    aligned_count: int = 0
    mismatch_count: int = 0
    direction: str = "foreign->zh"
    mode: Literal["bilingual", "zh_zh"] = "bilingual"
    hits: list[TermAuditHit] = Field(default_factory=list)


class BookTermAuditItem(BaseModel):
    link_id: str
    pivot_segment_ids: list[str]
    edition_segment_ids: list[str]
    pivot_pages: list[int] = Field(default_factory=list)
    edition_pages: list[int] = Field(default_factory=list)
    zh_excerpt: str
    foreign_excerpt: str
    audit: TermAuditResult


class BookTermAuditReport(BaseModel):
    book_id: str
    edition_id: str
    mode: Literal["bilingual", "zh_zh"] = "bilingual"
    checked_links: int = 0
    links_with_hits: int = 0
    links_with_mismatches: int = 0
    total_term_hits: int = 0
    aligned_count: int = 0
    mismatch_count: int = 0
    items: list[BookTermAuditItem] = Field(default_factory=list)


def _fold_space(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", (text or "").strip())


def _cjk_ratio(text: str) -> float:
    cleaned = _WHITESPACE_RE.sub("", text or "")
    if not cleaned:
        return 0.0
    return len(_CJK_RE.findall(cleaned)) / len(cleaned)


def _split_original_forms(raw: str) -> list[str]:
    forms: list[str] = []
    seen: set[str] = set()
    for part in _FOREIGN_SPLIT_RE.split((raw or "").strip()):
        cleaned = _PARENS_RE.sub("", part).strip(" `\"'“”‘’")
        if len(cleaned) < 2:
            continue
        # Skip purely CJK fragments in original term slots
        if _cjk_ratio(cleaned) > 0.5:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            forms.append(cleaned)
    return forms


def _split_zh_variants(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    variants: list[str] = []
    seen: set[str] = set()
    raw_candidates = _ZH_SPLIT_RE.split(text)
    for item in raw_candidates:
        cleaned = _PARENS_RE.sub("", item).strip(" `\"'“”‘’[]【】")
        for cand in (cleaned, item.strip(" `\"'“”‘’")):
            if not cand:
                continue
            if len(cand) == 1 and len(raw_candidates) > 1:
                continue
            key = _fold_space(cand)
            if key and key not in seen:
                seen.add(key)
                variants.append(key)
    return variants


def _latin_alpha_ratio(text: str) -> float:
    cleaned = _WHITESPACE_RE.sub("", text or "")
    if not cleaned:
        return 0.0
    latin_cnt = len(re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]", cleaned))
    return latin_cnt / len(cleaned)


def is_zh_zh_pair(
    source_text: str,
    source_lang: str,
    target_text: str,
    target_lang: str,
) -> bool:
    """Return True when both sides of an aligned pair are Chinese editions."""
    s_zh = (source_lang or "").lower().startswith("zh")
    t_zh = (target_lang or "").lower().startswith("zh")
    if s_zh and t_zh:
        return True
    return (
        _cjk_ratio(source_text) > 0.35
        and _cjk_ratio(target_text) > 0.35
        and _latin_alpha_ratio(source_text) < 0.15
        and _latin_alpha_ratio(target_text) < 0.15
    )


def resolve_pair_texts(
    source_text: str,
    source_lang: str,
    target_text: str,
    target_lang: str,
) -> tuple[str, str, str]:
    """Identify (foreign_text, zh_text, direction) regardless of which edition is primary."""
    if is_zh_zh_pair(source_text, source_lang, target_text, target_lang):
        return source_text, target_text, "zh<->zh"
    s_is_zh = (source_lang or "").lower().startswith("zh")
    t_is_zh = (target_lang or "").lower().startswith("zh")
    if s_is_zh != t_is_zh:
        if s_is_zh:
            return target_text, source_text, f"{target_lang or 'foreign'}->zh"
        return source_text, target_text, f"{source_lang or 'foreign'}->zh"
    if _cjk_ratio(source_text) >= _cjk_ratio(target_text):
        return target_text, source_text, f"{target_lang or 'foreign'}->zh"
    return source_text, target_text, f"{source_lang or 'foreign'}->zh"


def collect_term_candidates(
    store: PackStore,
    settings: Settings,
    book_id: str,
    foreign_text: str,
    *,
    extra_terms: list[ExtraTermInput] | None = None,
    term_bank_limit: int = 30,
    foreign_lang: str = "",
) -> list[TermCandidate]:
    """Collect deduplicated terminology candidates from book glossary, local term bank, and extra terms."""
    candidates: list[TermCandidate] = []
    seen_pairs: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()

    def _add(
        originals: list[str],
        zh_list: list[str],
        source: Literal["book_glossary", "term_bank", "personal"],
        label: str,
        notes: str = "",
        lang: str = "",
    ) -> None:
        if not originals or not zh_list:
            return
        sig = (tuple(o.casefold() for o in originals), tuple(zh_list))
        if sig in seen_pairs:
            return
        seen_pairs.add(sig)
        candidates.append(
            TermCandidate(
                original_terms=originals,
                expected_zh=zh_list,
                source=source,
                source_label=label,
                notes=notes,
                lang=lang,
            )
        )

    # 1. Book glossary (highest domain priority)
    for entry in store.get_glossary(book_id):
        originals = _split_original_forms(entry.original_term)
        zh_list = _split_zh_variants(entry.standard_zh)
        _add(originals, zh_list, "book_glossary", "本书术语", entry.book_specific_sense or "")

    # 2. Local curated philosophy term bank (read-only, language-isolated)
    resolved_lang = _infer_foreign_lang(foreign_text, foreign_lang)
    if foreign_text.strip():
        try:
            hits = ReadonlyAssetsGateway(settings).lookup_term_bank(
                foreign_text,
                limit=term_bank_limit,
                language=resolved_lang,
                strict_german_case=True,
            )
        except Exception:
            hits = []
        for item in hits:
            originals = [
                f.strip()
                for orig in item.get("original_terms", [])
                for f in _split_original_forms(str(orig))
            ]
            zh_list = _split_zh_variants(str(item.get("standard_zh", "")))
            src_file = str(item.get("source_file", "") or "主库")
            _add(
                originals,
                zh_list,
                "term_bank",
                f"术语主库·{src_file}",
                str(item.get("notes", "") or ""),
                str(item.get("lang", "") or ""),
            )

    # 3. Caller-supplied extra/personal terms
    for extra in extra_terms or []:
        originals = _split_original_forms(extra.original)
        zh_list = _split_zh_variants(extra.preferred)
        _add(originals, zh_list, "personal", "个人词库")

    return candidates


def _compile_foreign_pattern(term: str, *, case_sensitive: bool = False) -> re.Pattern[str]:
    tokens = [t for t in term.strip().split() if t]
    if not tokens:
        return re.compile(r"(?!x)x")
    parts: list[str] = []
    for idx, tok in enumerate(tokens):
        is_last = idx == len(tokens) - 1
        escaped = re.escape(tok)
        if is_last and len(tok) >= 5 and tok.isalpha():
            if tok.lower().endswith("y"):
                stem = re.escape(tok[:-1])
                parts.append(f"(?:{stem}(?:y|ies))")
            else:
                parts.append(f"{escaped}(?:s|es|en|n)?")
        else:
            parts.append(escaped)
    expr = r"\s+".join(parts)
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(
        rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ]){expr}(?![A-Za-zÀ-ÖØ-öø-ÿ])",
        flags,
    )


def audit_paragraph_terms(
    foreign_text: str,
    zh_text: str,
    candidates: list[TermCandidate],
    *,
    direction: str = "foreign->zh",
) -> TermAuditResult:
    """Audit whether matched foreign terms align with expected Chinese translations."""
    if not foreign_text.strip() or not zh_text.strip() or not candidates:
        return TermAuditResult(direction=direction)

    # Expand per-form match jobs sorted longest-first so multi-word terms suppress sub-phrase duplicates.
    jobs: list[tuple[int, int, str, TermCandidate]] = []
    priority = {"book_glossary": 0, "personal": 1, "term_bank": 2}
    for cand in candidates:
        for orig in cand.original_terms:
            clean = orig.strip()
            if len(clean) < 2:
                continue
            jobs.append((len(clean), -priority[cand.source], clean, cand))
    jobs.sort(key=lambda x: (x[0], x[1]), reverse=True)

    zh_compact = _WHITESPACE_RE.sub("", zh_text)
    zh_spaced = _fold_space(zh_text)
    occupied_spans: list[tuple[int, int]] = []
    seen_canonical: set[tuple[str, tuple[str, ...]]] = set()
    hits: list[TermAuditHit] = []

    for _, _, orig, cand in jobs:
        is_de_noun = cand.lang == "de" and orig[:1].isupper()
        pattern = _compile_foreign_pattern(orig, case_sensitive=is_de_noun)
        non_nested_match: re.Match[str] | None = None
        for m in pattern.finditer(foreign_text):
            s, e = m.span()
            if any(os <= s and e <= oe for os, oe in occupied_spans):
                continue
            non_nested_match = m
            break
        if non_nested_match is None:
            continue

        dedup_sig = (cand.original_terms[0].casefold(), tuple(cand.expected_zh))
        if dedup_sig in seen_canonical:
            continue
        seen_canonical.add(dedup_sig)
        occupied_spans.append(non_nested_match.span())

        matched_zh: str | None = None
        for zh_var in cand.expected_zh:
            zh_no_ws = _WHITESPACE_RE.sub("", zh_var)
            if (zh_var and zh_var in zh_spaced) or (zh_no_ws and zh_no_ws in zh_compact):
                matched_zh = zh_var
                break

        hits.append(
            TermAuditHit(
                original_term=cand.original_terms[0],
                matched_foreign=non_nested_match.group(0),
                expected_zh=cand.expected_zh,
                matched_zh=matched_zh,
                status="aligned" if matched_zh is not None else "mismatch",
                source=cand.source,
                source_label=cand.source_label,
                notes=cand.notes,
            )
        )

    # Show mismatches first so reviewers spot terminology drift immediately.
    hits.sort(key=lambda h: (0 if h.status == "mismatch" else 1, h.original_term.casefold()))
    aligned_count = sum(1 for h in hits if h.status == "aligned")
    mismatch_count = sum(1 for h in hits if h.status == "mismatch")
    return TermAuditResult(
        total_checked=len(hits),
        aligned_count=aligned_count,
        mismatch_count=mismatch_count,
        direction=direction,
        hits=hits,
    )


def _segment_pages(segs: list[SegmentRecord]) -> list[int]:
    return sorted({frag.page_num for seg in segs for frag in seg.fragments})


def _match_zh_variants(zh_spaced: str, zh_compact: str, expected_zh: list[str]) -> str | None:
    for zh_var in sorted(expected_zh, key=len, reverse=True):
        zh_no_ws = _WHITESPACE_RE.sub("", zh_var)
        if len(zh_no_ws) < 2 and len(zh_var) < 2:
            continue
        if (zh_var and zh_var in zh_spaced) or (zh_no_ws and zh_no_ws in zh_compact):
            return zh_var
    return None


def audit_zh_zh_terms(
    source_zh: str,
    target_zh: str,
    candidates: list[TermCandidate],
) -> TermAuditResult:
    """Compare terminology consistency between two Chinese editions/translations."""
    if not source_zh.strip() or not target_zh.strip() or not candidates:
        return TermAuditResult(direction="zh<->zh", mode="zh_zh")

    src_compact = _WHITESPACE_RE.sub("", source_zh)
    src_spaced = _fold_space(source_zh)
    dst_compact = _WHITESPACE_RE.sub("", target_zh)
    dst_spaced = _fold_space(target_zh)

    priority = {"book_glossary": 0, "personal": 1, "term_bank": 2}
    ordered = sorted(
        candidates,
        key=lambda c: (max((len(z) for z in c.expected_zh), default=0), -priority[c.source]),
        reverse=True,
    )

    seen_canonical: set[tuple[str, tuple[str, ...]]] = set()
    hits: list[TermAuditHit] = []

    for cand in ordered:
        src_hit = _match_zh_variants(src_spaced, src_compact, cand.expected_zh)
        dst_hit = _match_zh_variants(dst_spaced, dst_compact, cand.expected_zh)
        if not src_hit and not dst_hit:
            continue

        orig_label = cand.original_terms[0] if cand.original_terms else cand.expected_zh[0]
        dedup_sig = (orig_label.casefold(), tuple(cand.expected_zh))
        if dedup_sig in seen_canonical:
            continue
        seen_canonical.add(dedup_sig)

        is_same = bool(src_hit and dst_hit and src_hit == dst_hit)
        hits.append(
            TermAuditHit(
                original_term=orig_label,
                matched_foreign=f"主读：{src_hit or '未见'}",
                expected_zh=cand.expected_zh,
                matched_zh=dst_hit if is_same else f"对照：{dst_hit or '未见'}",
                status="aligned" if is_same else "mismatch",
                source=cand.source,
                source_label=cand.source_label,
                notes=cand.notes,
            )
        )

    hits.sort(key=lambda h: (0 if h.status == "mismatch" else 1, h.original_term.casefold()))
    aligned_count = sum(1 for h in hits if h.status == "aligned")
    mismatch_count = sum(1 for h in hits if h.status == "mismatch")
    return TermAuditResult(
        total_checked=len(hits),
        aligned_count=aligned_count,
        mismatch_count=mismatch_count,
        direction="zh<->zh",
        mode="zh_zh",
        hits=hits,
    )


def audit_pair_terms(
    store: PackStore,
    settings: Settings,
    book_id: str,
    source_text: str,
    source_lang: str,
    target_text: str,
    target_lang: str,
    *,
    extra_terms: list[ExtraTermInput] | None = None,
) -> tuple[str, str, TermAuditResult]:
    """Audit either a bilingual (foreign<->zh) or monolingual Chinese (zh<->zh) segment pair."""
    if is_zh_zh_pair(source_text, source_lang, target_text, target_lang):
        combined_zh = f"{source_text}\n{target_text}"
        candidates = collect_term_candidates(
            store, settings, book_id, combined_zh, extra_terms=extra_terms
        )
        audit = audit_zh_zh_terms(source_text, target_text, candidates)
        return source_text, target_text, audit

    foreign_text, zh_text, direction = resolve_pair_texts(
        source_text, source_lang, target_text, target_lang
    )
    dir_lang = direction.split("->", 1)[0] if "->" in direction else ""
    candidates = collect_term_candidates(
        store, settings, book_id, foreign_text, extra_terms=extra_terms, foreign_lang=dir_lang
    )
    audit = audit_paragraph_terms(foreign_text, zh_text, candidates, direction=direction)
    return foreign_text, zh_text, audit


def audit_book_alignment(
    store: PackStore,
    settings: Settings,
    book_id: str,
    edition_id: str,
    *,
    only_mismatches: bool = False,
    start_page: int | None = None,
    end_page: int | None = None,
    extra_terms: list[ExtraTermInput] | None = None,
) -> BookTermAuditReport:
    """Run deterministic terminology audit across aligned links of an edition."""
    manifest, target_res = store.resolve_edition(book_id, edition_id)
    if target_res.entry is None:
        raise ValueError("不能将主版本自身作为双语对照核查目标。")
    _, pivot_res = store.resolve_edition(book_id, manifest.alignment_pivot_id)

    alignment = store.get_edition_alignment(book_id, target_res.edition_id)
    pivot_segs_doc, _, _ = sync_edition_segments(
        store, book_id, pivot_res.edition_id, pivot_res.doc, persist=False, sync_ocr=True, manifest=manifest
    )
    target_segs_doc, _, _ = sync_edition_segments(
        store, book_id, target_res.edition_id, target_res.doc, persist=False, sync_ocr=True, manifest=manifest
    )
    pivot_by_id = {s.segment_id: s for s in pivot_segs_doc.segments}
    target_by_id = {s.segment_id: s for s in target_segs_doc.segments}

    items: list[BookTermAuditItem] = []
    checked_links = 0
    links_with_hits = 0
    links_with_mismatches = 0
    total_hits = 0
    aligned_total = 0
    mismatch_total = 0

    for lnk in alignment.segment_links:
        p_recs = [pivot_by_id[sid] for sid in lnk.pivot_segment_ids if sid in pivot_by_id]
        t_recs = [target_by_id[sid] for sid in lnk.edition_segment_ids if sid in target_by_id]
        if not p_recs or not t_recs:
            continue

        p_pages = _segment_pages(p_recs)
        t_pages = _segment_pages(t_recs)
        if start_page is not None and not any(p >= start_page for p in p_pages):
            continue
        if end_page is not None and not any(p <= end_page for p in p_pages):
            continue

        p_text = "\n\n".join(s.text for s in p_recs if s.text.strip())
        t_text = "\n\n".join(s.text for s in t_recs if s.text.strip())
        foreign_text, zh_text, audit = audit_pair_terms(
            store,
            settings,
            book_id,
            p_text,
            pivot_res.doc.language,
            t_text,
            target_res.doc.language,
            extra_terms=extra_terms,
        )
        checked_links += 1
        if audit.total_checked == 0:
            continue

        links_with_hits += 1
        total_hits += audit.total_checked
        aligned_total += audit.aligned_count
        mismatch_total += audit.mismatch_count
        if audit.mismatch_count > 0:
            links_with_mismatches += 1
        if only_mismatches and audit.mismatch_count == 0:
            continue

        items.append(
            BookTermAuditItem(
                link_id=lnk.link_id,
                pivot_segment_ids=lnk.pivot_segment_ids,
                edition_segment_ids=lnk.edition_segment_ids,
                pivot_pages=p_pages,
                edition_pages=t_pages,
                zh_excerpt=_fold_space(zh_text)[:180],
                foreign_excerpt=_fold_space(foreign_text)[:180],
                audit=audit,
            )
        )

    book_mode: Literal["bilingual", "zh_zh"] = (
        "zh_zh"
        if (pivot_res.doc.language or "").lower().startswith("zh")
        and (target_res.doc.language or "").lower().startswith("zh")
        else "bilingual"
    )
    return BookTermAuditReport(
        book_id=book_id,
        edition_id=target_res.edition_id,
        mode=book_mode,
        checked_links=checked_links,
        links_with_hits=links_with_hits,
        links_with_mismatches=links_with_mismatches,
        total_term_hits=total_hits,
        aligned_count=aligned_total,
        mismatch_count=mismatch_total,
        items=items,
    )


def format_book_audit_markdown(report: BookTermAuditReport) -> str:
    """Format a deterministic BookTermAuditReport as readable Markdown."""
    lines = [
        f"# 术语一致性离线核查报告（{report.book_id} / {report.edition_id}）",
        "",
        f"- 核查对齐段组：**{report.checked_links}**（命中术语段组：**{report.links_with_hits}**，存在偏差段组：**{report.links_with_mismatches}**）",
        f"- 命中术语条目：**{report.total_term_hits}**（已对齐：**{report.aligned_count}**，未命中标准译名：**{report.mismatch_count}**）",
        "",
    ]
    if not report.items:
        lines.append("> 未检出符合筛选条件的术语条目或偏差。")
        return "\n".join(lines)

    for item in report.items:
        p_str = ",".join(str(p) for p in item.pivot_pages) or "?"
        e_str = ",".join(str(p) for p in item.edition_pages) or "?"
        lines.append(f"## [{item.link_id}] 主读 p.{p_str} ⇄ 对照 p.{e_str}")
        lines.append(f"- **外文摘录**：{item.foreign_excerpt}")
        lines.append(f"- **中文摘录**：{item.zh_excerpt}")
        for hit in item.audit.hits:
            expected = " / ".join(hit.expected_zh)
            if hit.status == "aligned":
                lines.append(
                    f"  - ✓ `{hit.matched_foreign}` → 已对齐「{hit.matched_zh}」（期望：{expected}；来源：{hit.source_label}）"
                )
            else:
                lines.append(
                    f"  - ⚠ `{hit.matched_foreign}` → 未见标准译名「{expected}」（来源：{hit.source_label}）"
                )
        lines.append("")
    return "\n".join(lines)
