from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.citation_text import adjacent_quote, fold_text, locate_quote, page_edge
from app.schemas.bookpack import EvidenceTier, PageData, PagesDocument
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

# 哲学原典常见标准引文正则（Phase 1 抽取并盘点，Phase 2 联动批判版数据库）
_CLASSICAL_CITATION_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("Kant", "Kritik der reinen Vernunft", re.compile(r"\b(?:KrV|CPR)\s+[AB]\s*\d+(?:\s*[/\-–]\s*[AB]?\s*\d+)?")),
    ("Kant", "Akademie-Ausgabe", re.compile(r"\bAA\s+(?:[IVX]+|\d+)\s*[,，]\s*\d+(?:\s*[-–]\s*\d+)?")),
    ("Hegel", "Gesammelte Werke", re.compile(r"\bGW\s+\d+(?:\s*[,，]\s*\d+)?")),
    ("Fichte", "Gesamtausgabe", re.compile(r"\bGA\s+[IVX]+(?:/\d+)?\s*[,，]\s*\d+")),
    ("Schelling", "Sämmtliche Werke", re.compile(r"\bSW\s+[IVX\d]+(?:/\d+)?\s*[,，]\s*\d+")),
    ("Heidegger", "Sein und Zeit", re.compile(r"\bSZ\s+\d+(?:\s*[-–]\s*\d+)?")),
]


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


def verify_qa_citations(
    answer_text: str,
    pages_doc: PagesDocument,
    allowed_pages: set[int] | None = None,
) -> tuple[str, list[CitationRef]]:
    """校验问答输出中的所有 [[p:N]] 锚点，返回修正后文本及可点击引用列表。"""
    normalized = normalize_and_verify_page_anchors(answer_text, pages_doc.page_count)
    pages_by_num = {p.page_num: p for p in pages_doc.pages}

    refs: list[CitationRef] = []
    seen: set[tuple[int, str | None]] = set()
    for m in _ANY_PAGE_ANCHOR_RE.finditer(normalized):
        pnum = int(m.group(1))
        quote = _ADJACENT_QUOTE.search(normalized[max(0, m.start() - 540):m.start()])
        candidate = " ".join(next(g for g in quote.groups() if g).split()) if quote else ""
        key = (pnum, candidate or None)
        if key in seen:
            continue
        seen.add(key)
        phrase = None
        segments = None
        page = pages_by_num.get(pnum)
        in_context = allowed_pages is None or pnum in allowed_pages
        snippet = ""
        bbox: list[float] | None = None
        verified = page is not None and in_context and bool(page.text.strip() or candidate)
        if page is not None and candidate and verified:
            bbox = locate_quote(page, candidate)
            if bbox is None and (allowed_pages is None or pnum + 1 in allowed_pages):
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
        refs.append(
            CitationRef(
                page_num=pnum,
                verified=verified,
                phrase=phrase,
                segments=segments,
                requested_quote=candidate or None,
                snippet=snippet,
                bbox=bbox,
                tier=(
                    EvidenceTier.BOOK_TEXT
                    if verified
                    else EvidenceTier.MODEL_INFERENCE
                ),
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
