from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.citation_text import adjacent_quote, fold_text, locate_quote, page_edge
from app.schemas.bookpack import EvidenceTier, OcrSource, PageData, PagesDocument
from app.schemas.prelude import ChapterBrief, CitationEntry, GlossaryEntry
from app.schemas.qa import CitationRef

if TYPE_CHECKING:
    from app.storage.assets_readonly import ReadonlyAssetsGateway

# 规范化各类常见页码引用形式为统一内部锚点 [[p:N]]
_BRACKET_PAGE_RE = re.compile(
    r"\[\[p[:：]\s*(\d+)\]\]|\[p[.:：]?\s*(\d+)\](?!\()|\[页\s*(\d+)\]",
    re.IGNORECASE,
)
_ANY_PAGE_ANCHOR_RE = re.compile(r"\[\[p:(\d+)\]\]")
_ANY_EDITION_ANCHOR_RE = re.compile(r"\[\[ed:([^\]:]+):(\d+)\]\]")


@dataclass
class EditionVerificationContext:
    edition_id: str
    short_label: str
    pages_doc: PagesDocument
    page_label_map: dict[str, int] = field(default_factory=dict)
    ocr_sources: dict[int, OcrSource] = field(default_factory=dict)

    def resolve_physical_page(self, page_str: str) -> int | None:
        clean = page_str.strip()
        if not clean.isdigit():
            return None
        mapped = self.page_label_map.get(clean)
        if mapped is not None and 1 <= mapped <= self.pages_doc.page_count:
            return mapped
        num = int(clean)
        if 1 <= num <= self.pages_doc.page_count:
            return num
        return None

# 哲学原典常见标准引文正则（Phase 1 抽取并盘点，Phase 2 联动批判版数据库）
_CLASSICAL_CITATION_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("Kant", "Kritik der reinen Vernunft", re.compile(r"\b(?:KrV|CPR)\s+[AB]\s*\d+(?:\s*[/\-–]\s*[AB]?\s*\d+)?")),
    ("Kant", "Akademie-Ausgabe", re.compile(r"\bAA\s+(?:[IVX]+|\d+)\s*[,，]\s*\d+(?:\s*[-–]\s*\d+)?")),
    ("Hegel", "Gesammelte Werke", re.compile(r"\bGW\s+\d+(?:\s*[,，]\s*\d+)?")),
    ("Fichte", "Gesamtausgabe", re.compile(r"\bGA\s+[IVX]+(?:/\d+)?\s*[,，]\s*\d+")),
    ("Schelling", "Sämmtliche Werke", re.compile(r"\bSW\s+[IVX\d]+(?:/\d+)?\s*[,，]\s*\d+")),
    ("Heidegger", "Sein und Zeit", re.compile(r"\bSZ\s+\d+(?:\s*[-–]\s*\d+)?")),
]


def normalize_and_verify_edition_anchors(
    text: str,
    edition_contexts: dict[str, EditionVerificationContext] | None,
) -> str:
    """在通用主本正则之前，按已注册版本短标签规范化并校验跨版本页码锚点。"""
    if not edition_contexts:
        return text
    by_label = {
        ctx.short_label.strip().lower(): ctx
        for ctx in edition_contexts.values()
        if ctx.short_label.strip()
    }
    if not by_label:
        return text
    sorted_labels = sorted(by_label.keys(), key=len, reverse=True)
    alt = "|".join(re.escape(lbl) for lbl in sorted_labels)
    pattern = re.compile(
        rf"\[\[ed:({alt})[:：]\s*(\d+)\]\]|\[({alt})\s+p[.:：]?\s*(\d+)\](?!\()",
        re.IGNORECASE,
    )

    def _repl(m: re.Match[str]) -> str:
        raw_lbl = m.group(1) or m.group(3) or ""
        page_str = m.group(2) or m.group(4) or ""
        ctx = by_label.get(raw_lbl.lower())
        if ctx is None or not page_str:
            return m.group(0)
        phys = ctx.resolve_physical_page(page_str)
        if phys is not None:
            return f"[[ed:{ctx.short_label}:{page_str}]]"
        return f"[页码越界已剥离: {ctx.short_label} p.{page_str}]"

    return pattern.sub(_repl, text)


def normalize_and_verify_page_anchors(text: str, page_count: int) -> str:
    """将方括号页码规范化为 [[p:N]] 并拦截所有越界页码。"""

    def _repl(m: re.Match[str]) -> str:
        num_str = m.group(1) or m.group(2) or m.group(3)
        if not num_str:
            return m.group(0)
        pnum = int(num_str)
        if 1 <= pnum <= page_count:
            return f"[[p:{pnum}]]"
        return f"[页码越界已剥离: p.{pnum}]"

    return _BRACKET_PAGE_RE.sub(_repl, text)


_ADJACENT_QUOTE = re.compile(
    r'(?:「([^」]{2,512})」|“([^”]{2,512})”|"([^"]{2,512})")\s*(?:[（(]\s*)?$'
)


def _coerce_allowed_scope(
    allowed_pages: set[int] | set[tuple[str, int]] | None,
    primary_edition_id: str,
) -> set[tuple[str, int]] | None:
    if allowed_pages is None:
        return None
    scope: set[tuple[str, int]] = set()
    for item in allowed_pages:
        if isinstance(item, tuple):
            scope.add((str(item[0]), int(item[1])))
        else:
            scope.add((primary_edition_id, int(item)))
    return scope


def _verify_single_anchor(
    *,
    edition_id: str,
    edition_short_label: str | None,
    printed_page_label: str | None,
    pnum: int,
    candidate: str,
    pages_by_num: dict[int, PageData],
    allowed_scope: set[tuple[str, int]] | None,
    stored_edition_id: str | None,
    ocr_source: OcrSource | None = None,
    next_ocr_source: OcrSource | None = None,
) -> CitationRef:
    phrase = None
    segments = None
    page = pages_by_num.get(pnum)
    in_context = allowed_scope is None or (edition_id, pnum) in allowed_scope
    snippet = ""
    bbox: list[float] | None = None
    verified = page is not None and in_context and bool(page.text.strip() or candidate)
    if page is not None and candidate and verified:
        bbox = locate_quote(page, candidate)
        if bbox is None and (allowed_scope is None or (edition_id, pnum + 1) in allowed_scope):
            segments = adjacent_quote(page, pages_by_num.get(pnum + 1), candidate)
        verified = bbox is not None or segments is not None
        if verified:
            phrase = snippet = candidate
    elif verified and page is not None:
        for blk in page.blocks:
            if blk.kind != "header_footer" and blk.text.strip():
                snippet = blk.text.replace("\n", " ").strip()[:120]
                bbox = blk.bbox
                break
    was_verified = verified
    tier = EvidenceTier.BOOK_TEXT if was_verified else EvidenceTier.MODEL_INFERENCE
    if was_verified and (ocr_source is not None or (segments and next_ocr_source is not None)):
        verified = False
        ocr_used = [s for s in (ocr_source, next_ocr_source if segments else None) if s is not None]
        if segments and ocr_used:
            tier = (
                EvidenceTier.REVIEWED
                if all(s.quality == "reviewed" for s in ocr_used)
                else EvidenceTier.OCR
            )
            phrase = bbox = segments = None
        elif ocr_source is not None:
            tier = EvidenceTier.REVIEWED if ocr_source.quality == "reviewed" else EvidenceTier.OCR
            if not phrase:
                bbox = None
    return CitationRef(
        page_num=pnum,
        edition_id=stored_edition_id,
        edition_short_label=edition_short_label,
        printed_page_label=printed_page_label,
        verified=verified,
        phrase=phrase,
        segments=segments,
        requested_quote=candidate or None,
        snippet=snippet,
        bbox=bbox,
        tier=tier,
    )


def verify_qa_citations(
    answer_text: str,
    pages_doc: PagesDocument,
    allowed_pages: set[int] | set[tuple[str, int]] | None = None,
    edition_contexts: dict[str, EditionVerificationContext] | None = None,
    primary_edition_id: str = "primary",
) -> tuple[str, list[CitationRef]]:
    """校验问答输出中的所有 [[p:N]] 与 [[ed:LABEL:N]] 锚点，返回修正后文本及可点击引用列表。"""
    normalized = normalize_and_verify_edition_anchors(answer_text, edition_contexts)
    normalized = normalize_and_verify_page_anchors(normalized, pages_doc.page_count)
    allowed_scope = _coerce_allowed_scope(allowed_pages, primary_edition_id)

    primary_pages_by_num = {p.page_num: p for p in pages_doc.pages}
    ctx_by_label: dict[str, EditionVerificationContext] = {}
    pages_by_edition: dict[str, dict[int, PageData]] = {}
    if edition_contexts:
        for ctx in edition_contexts.values():
            ctx_by_label[ctx.short_label.strip().lower()] = ctx
            pages_by_edition[ctx.edition_id] = {p.page_num: p for p in ctx.pages_doc.pages}

    occurrences: list[tuple[int, str, re.Match[str]]] = []
    for m in _ANY_PAGE_ANCHOR_RE.finditer(normalized):
        occurrences.append((m.start(), "primary", m))
    for m in _ANY_EDITION_ANCHOR_RE.finditer(normalized):
        occurrences.append((m.start(), "edition", m))
    occurrences.sort(key=lambda item: item[0])

    refs: list[CitationRef] = []
    seen: set[tuple[str, int, str | None]] = set()
    for _, kind, m in occurrences:
        quote = _ADJACENT_QUOTE.search(normalized[max(0, m.start() - 540):m.start()])
        candidate = " ".join(next(g for g in quote.groups() if g).split()) if quote else ""

        if kind == "primary":
            pnum = int(m.group(1))
            key = (primary_edition_id, pnum, candidate or None)
            if key in seen:
                continue
            seen.add(key)
            primary_ctx = (edition_contexts or {}).get(primary_edition_id)
            refs.append(
                _verify_single_anchor(
                    edition_id=primary_edition_id,
                    edition_short_label=(
                        primary_ctx.short_label
                        if primary_ctx and primary_edition_id != "primary"
                        else None
                    ),
                    printed_page_label=None,
                    pnum=pnum,
                    candidate=candidate,
                    pages_by_num=primary_pages_by_num,
                    allowed_scope=allowed_scope,
                    stored_edition_id=primary_edition_id if primary_edition_id != "primary" else None,
                    ocr_source=primary_ctx.ocr_sources.get(pnum) if primary_ctx else None,
                    next_ocr_source=primary_ctx.ocr_sources.get(pnum + 1) if primary_ctx else None,
                )
            )
            continue

        raw_lbl = m.group(1)
        page_str = m.group(2)
        ctx = ctx_by_label.get(raw_lbl.strip().lower())
        if ctx is None:
            continue
        phys = ctx.resolve_physical_page(page_str)
        if phys is None:
            continue
        key = (ctx.edition_id, phys, candidate or None)
        if key in seen:
            continue
        seen.add(key)
        ed_pages = pages_by_edition.get(ctx.edition_id) or primary_pages_by_num
        refs.append(
            _verify_single_anchor(
                edition_id=ctx.edition_id,
                edition_short_label=ctx.short_label,
                printed_page_label=page_str if page_str != str(phys) else None,
                pnum=phys,
                candidate=candidate,
                pages_by_num=ed_pages,
                allowed_scope=allowed_scope,
                stored_edition_id=ctx.edition_id,
                ocr_source=ctx.ocr_sources.get(phys),
                next_ocr_source=ctx.ocr_sources.get(phys + 1),
            )
        )
    return normalized, refs


def verify_glossary(
    entries: list[GlossaryEntry],
    pages_doc: PagesDocument,
    assets: ReadonlyAssetsGateway | None = None,
) -> list[GlossaryEntry]:
    """核查术语的首次出现页与关键页，并联动本地术语翻译记忆主库。"""
    pages_by_num = {p.page_num: p for p in pages_doc.pages}
    page_count = pages_doc.page_count

    verified: list[GlossaryEntry] = []
    seen_terms: set[str] = set()

    for idx, entry in enumerate(entries, start=1):
        term_key = entry.original_term.strip().lower()
        if not term_key or term_key in seen_terms:
            continue
        seen_terms.add(term_key)

        safe_first = max(1, min(page_count, entry.first_page or 1))
        safe_keys = sorted(
            {p for p in entry.key_pages if 1 <= p <= page_count}
        )
        if safe_first not in safe_keys:
            safe_keys.insert(0, safe_first)

        # 原文字符串实证核查（检查 first_page 或 ±1 页是否真实出现原词或标准译名）
        needles = [
            n.strip().lower()
            for n in (entry.original_term, entry.standard_zh)
            if n and len(n.strip()) >= 2
        ]

        def _hit_on(pnum: int) -> bool:
            pg = pages_by_num.get(pnum)
            if not pg:
                return False
            hay = pg.text.lower()
            return any(ndl in hay for ndl in needles)

        matched_page: int | None = None
        for cand in [safe_first, safe_first - 1, safe_first + 1, *safe_keys]:
            if 1 <= cand <= page_count and _hit_on(cand):
                matched_page = cand
                break

        if matched_page is None and needles:
            # 全书轻量扫描兜底
            for p in pages_doc.pages:
                if _hit_on(p.page_num):
                    matched_page = p.page_num
                    break

        term_match = entry.term_bank_match
        if term_match is None and assets is not None:
            hits = assets.lookup_term_bank(
                f"{entry.original_term} {entry.standard_zh}", limit=1
            )
            if hits:
                term_match = hits[0]

        if term_match is not None:
            tier = EvidenceTier.TERM_BANK
            if matched_page is not None:
                safe_first = matched_page
                if matched_page not in safe_keys:
                    safe_keys.insert(0, matched_page)
        elif matched_page is not None:
            safe_first = matched_page
            if matched_page not in safe_keys:
                safe_keys.insert(0, matched_page)
            tier = (
                entry.evidence_tier
                if entry.evidence_tier != EvidenceTier.MODEL_INFERENCE
                else EvidenceTier.BOOK_TEXT
            )
        else:
            tier = EvidenceTier.MODEL_INFERENCE

        verified.append(
            GlossaryEntry(
                id=entry.id or f"term-{idx:03d}",
                original_term=entry.original_term.strip(),
                language=entry.language or "de",
                standard_zh=entry.standard_zh.strip(),
                book_specific_sense=normalize_and_verify_page_anchors(
                    entry.book_specific_sense, page_count
                ),
                first_page=safe_first,
                key_pages=safe_keys[:12],
                evidence_tier=tier,
                term_bank_match=term_match,
            )
        )
    return verified


def verify_chapter_briefs(
    briefs: list[ChapterBrief], page_count: int
) -> list[ChapterBrief]:
    out: list[ChapterBrief] = []
    for b in briefs:
        s = max(1, min(page_count, b.start_page))
        e = max(s, min(page_count, b.end_page))
        out.append(
            ChapterBrief(
                node_id=b.node_id,
                title=b.title,
                start_page=s,
                end_page=e,
                core_thesis=normalize_and_verify_page_anchors(b.core_thesis, page_count),
                argument_steps=[
                    normalize_and_verify_page_anchors(step, page_count)
                    for step in b.argument_steps
                ],
                polemical_targets=b.polemical_targets,
                key_terms=b.key_terms,
                key_pages=sorted({p for p in b.key_pages if 1 <= p <= page_count}) or [s],
                evidence_tier=b.evidence_tier,
            )
        )
    return out


def reverify_entry(c: CitationEntry, pages: dict[int, PageData]) -> CitationEntry:
    """Rebuild only PDF evidence. Preserve edition metadata and stable IDs."""
    valid = sorted(set(c.mentioned_pages).intersection(pages))
    boxes = {
        n: box for n in valid if (box := locate_quote(pages[n], c.raw_ref)) is not None
    }
    segments = {
        n: pair for n in valid if n not in boxes
        and (pair := adjacent_quote(pages[n], pages.get(n + 1), c.raw_ref))
    }
    tier = EvidenceTier.BOOK_TEXT if boxes or segments else EvidenceTier.MODEL_INFERENCE
    return c.model_copy(update={
        "mentioned_pages": [
            n for n in valid if n - 1 not in segments or n in boxes or n in segments
        ],
        "page_bboxes": boxes,
        "page_segments": segments,
        "evidence_tier": c.evidence_tier if c.local_status == "matched_local" else tier,
    })


def extract_and_merge_citations(
    llm_citations: list[CitationEntry],
    pages_doc: PagesDocument,
    assets: ReadonlyAssetsGateway | None = None,
) -> list[CitationEntry]:
    """结合正则实证抽取经典哲学原典引文，并直查本地批判版数据源。"""
    merged: dict[str, CitationEntry] = {}
    page_count = pages_doc.page_count

    pages = {p.page_num: p for p in pages_doc.pages}
    for idx, c in enumerate(llm_citations, start=1):
        norm_key = re.sub(r"\s+", " ", c.normalized_key or c.raw_ref).strip()
        if not norm_key:
            continue
        valid_pages = sorted({p for p in c.mentioned_pages if 1 <= p <= page_count})
        # Different quotations can share one edition/lookup key.
        key = fold_text(c.raw_ref or norm_key).lower()
        if key in merged:
            valid_pages = sorted(set(valid_pages + merged[key].mentioned_pages))
        merged[key] = reverify_entry(CitationEntry(
            id=c.id or f"cit-{idx:03d}",
            raw_ref=c.raw_ref.strip(),
            normalized_key=norm_key,
            author=c.author.strip(),
            work=c.work.strip(),
            mentioned_pages=valid_pages,
        ), pages)

    # 在全书页正文上运行正则补充
    for page in pages_doc.pages:
        if not page.text:
            continue
        # Keep spaces before Latin abbreviations after Chinese characters.
        body = page.text
        following = pages.get(page.page_num + 1)
        tail = page_edge(page, tail=True)[-96:] if following else ""
        seam = tail + "\n" + page_edge(following, tail=False)[:96] if following else ""
        for author, work, pattern in _CLASSICAL_CITATION_PATTERNS:
            matches = list(pattern.finditer(body))
            # Supplement page-local citations only with matches crossing the seam.
            matches.extend(m for m in pattern.finditer(seam)
                           if m.start() < len(tail) and m.end() > len(tail) + 1)
            if not matches:
                continue
            # 仅信任 PDF 文本块，完整匹配以免把 GW 90 当作 GW 9。
            boxes: dict[str, list[float]] = {}
            for block in page.blocks:
                for hit in pattern.finditer(block.text):
                    key = " ".join(hit.group().split()).lower()
                    boxes.setdefault(key, block.bbox)
            for match in matches:
                raw_ref = re.sub(r"\s+", " ", match.group(0)).strip()
                k = raw_ref.lower()
                if k in merged:
                    if page.page_num not in merged[k].mentioned_pages:
                        merged[k].mentioned_pages.append(page.page_num)
                        merged[k].mentioned_pages.sort()
                    merged[k].evidence_tier = EvidenceTier.BOOK_TEXT
                else:
                    merged[k] = CitationEntry(
                        id=f"cit-re-{len(merged) + 1:03d}",
                        raw_ref=raw_ref,
                        normalized_key=raw_ref,
                        author=author,
                        work=work,
                        mentioned_pages=[page.page_num],
                        local_status="unverified_phase1",
                        evidence_tier=EvidenceTier.BOOK_TEXT,
                    )

                box = boxes.get(k) or locate_quote(page, raw_ref)
                if box is not None:
                    merged[k].page_bboxes[page.page_num] = box
                elif pair := adjacent_quote(page, following, raw_ref):
                    merged[k].page_segments[page.page_num] = pair

    if assets is not None:
        for entry in merged.values():
            hit = assets.lookup_critical_edition(entry.normalized_key)
            if hit is not None:
                entry.local_status = "matched_local"
                entry.local_locator = hit
                entry.evidence_tier = EvidenceTier.LOCAL_LIBRARY
            else:
                try:
                    if assets.settings.library_data_dir.exists():
                        entry.local_status = "missing_local"
                except OSError:
                    pass

    return sorted(merged.values(), key=lambda x: (min(x.mentioned_pages, default=page_count + 1), x.raw_ref))
