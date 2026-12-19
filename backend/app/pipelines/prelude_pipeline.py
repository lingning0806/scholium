from __future__ import annotations

from app.pipelines.ocr_book import RULES, Sources, mark_prelude, marked_pages, safe_labels

import asyncio
import hashlib
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, Field, model_validator

from app.config import Settings
from app.ingest.chunker import (
    ChapterBatch,
    build_monograph_batches,
    estimate_tokens,
    format_pages_with_markers,
)
from app.llm.base import JsonOutputTruncatedError, LLMProvider, LLMUsage
from app.llm.router import resolve_provider
from app.pipelines.reading_modes import guide_instruction, prompt_text, source_rules
from app.pipelines.verifier import (
    extract_and_merge_citations,
    normalize_and_verify_page_anchors,
    verify_chapter_briefs,
    verify_glossary,
)
from app.schemas.bookpack import (
    BookManifest,
    EvidenceTier,
    PagesDocument,
    StructureChapterItem,
    StructureMap,
    TocDocument,
)
from app.schemas.prelude import (
    ChapterBrief,
    CitationEntry,
    GlossaryEntry,
    PreludeBundle,
)
from app.storage.assets_readonly import ReadonlyAssetsGateway
from app.storage.pack_store import PackStore, atomic_write_json, utc_now_iso


class ChapterBriefDraft(BaseModel):
    node_id: str = "ch-01"
    title: str = "章节导读"
    start_page: int = 1
    end_page: int = 1
    core_thesis: str
    argument_steps: list[str] = Field(default_factory=list)
    polemical_targets: list[str] = Field(default_factory=list)
    key_terms: list[str] = Field(default_factory=list)
    key_pages: list[int] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("node_id"):
            out["node_id"] = str(out.get("chapter_id") or out.get("id") or "ch-01")
        kpages = [int(p) for p in (out.get("key_pages") or []) if str(p).isdigit()]
        if not out.get("start_page"):
            out["start_page"] = min(kpages) if kpages else 1
        if not out.get("end_page"):
            out["end_page"] = max(kpages) if kpages else out["start_page"]
        return out


class ChapterBatchBriefOutput(BaseModel):
    briefs: list[ChapterBriefDraft] = Field(default_factory=list)


class ArticleFullOutput(BaseModel):
    book_summary: str
    chapter_briefs: list[ChapterBriefDraft] = Field(default_factory=list)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    citations: list[CitationEntry] = Field(default_factory=list)
    reading_map_md: str
    context_memo_md: str


class ReduceGlobalOutput(BaseModel):
    book_summary: str
    reading_map_md: str
    context_memo_md: str
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    citations: list[CitationEntry] = Field(default_factory=list)


class ReduceNarrativeOutput(BaseModel):
    book_summary: str
    reading_map_md: str
    context_memo_md: str


class ReduceIndexOutput(BaseModel):
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    citations: list[CitationEntry] = Field(default_factory=list)


async def _reduce_global(
    llm: LLMProvider,
    reduce_sys: str,
    reduce_user: str,
    base_context: str,
    partial: bool,
    emit: Callable[[str, str, float, int, int], Awaitable[None]],
    total_batches: int,
) -> tuple[ReduceGlobalOutput, LLMUsage]:
    try:
        return await llm.complete_json(reduce_sys, prompt_text(reduce_user), ReduceGlobalOutput)
    except JsonOutputTruncatedError:
        await emit(
            "reduce",
            "单次综合输出较长，自动切换为分步生成通读脉络与术语引文索引…",
            0.78,
            total_batches,
            total_batches,
        )
        constraint = (
            "仅基于已选且已覆盖的章节综合，严禁推测或补全未覆盖章节的内容。"
            if partial
            else ""
        )
        narrative_user = (
            f"{base_context}\n\n"
            "请输出 ReduceNarrativeOutput JSON（本步仅生成总纲与两篇导读，勿输出术语表与引文索引）：\n"
            "1) `book_summary`：220字以内的全书总纲；\n"
            "2) `reading_map_md`：《通读脉络.md》完整 Markdown（用 ## 分节、每段约 120-200 字并用空行分段，含论证弧线、逐章功能、跨章呼应，附 `[[p:N]]`）；\n"
            "3) `context_memo_md`：《语境与研究备忘.md》完整 Markdown（用 ## 分节、每段约 120-200 字并用空行分段，仅就有据可查的背景与争议说明它们如何影响读法）。"
            + constraint
        )
        if partial:
            narrative_user = narrative_user.replace("全书", "已覆盖章节")
        narrative, u_nar = await llm.complete_json(
            reduce_sys, prompt_text(narrative_user), ReduceNarrativeOutput
        )

        index_user = (
            f"{base_context}\n\n"
            "请输出 ReduceIndexOutput JSON（本步仅生成术语表与引文索引，勿重复生成导读正文）：\n"
            "1) `glossary`：核心术语表（12-24条，每条释义精炼在 40-80 字以内，含 first_page 与 book_specific_sense，优先采用上方本地术语主库译名）；\n"
            "2) `citations`：高频原典引文索引（最多 24 条，按重要度排序）。"
            + constraint
        )
        index, u_idx = await llm.complete_json(
            reduce_sys, prompt_text(index_user), ReduceIndexOutput
        )
        return (
            ReduceGlobalOutput(
                book_summary=narrative.book_summary,
                reading_map_md=narrative.reading_map_md,
                context_memo_md=narrative.context_memo_md,
                glossary=index.glossary,
                citations=index.citations,
            ),
            _add_usage(u_nar, u_idx),
        )


@dataclass
class PreludeProgressEvent:
    stage: str
    message: str
    progress: float  # 0.0 .. 1.0
    completed_chapters: int = 0
    total_chapters: int = 0


ProgressCallback = Callable[[PreludeProgressEvent], Awaitable[None]]

def _evidence_rules(packet: str = "") -> str:
    return "用简体中文，保留关键原词并注明译名。条数目标以证据为限，可少列或返回空数组，禁止为凑数杜撰引文。" + source_rules(
        terms="[术语库命中]" in packet, library="[本地库原典实查]" in packet
    )


def _build_local_reference_packet(
    title: str,
    pages_doc: PagesDocument,
    assets: ReadonlyAssetsGateway,
    extra_terms: list[str] | None = None,
) -> str:
    """从本地术语主库、权威词典、评注手册与批判版抽样构建只读导读参考包（约 <= 2,200 tokens）。"""
    sample_text = f"{title}\n" + "\n".join(p.text[:1600] for p in pages_doc.pages[:6])
    if extra_terms:
        sample_text += "\n" + " ".join(extra_terms)

    sections: list[str] = []

    term_hits = assets.lookup_term_bank(sample_text, limit=18)
    if term_hits:
        lines = [
            f"- `{' / '.join(h['original_terms'][:2])}` → **{h['standard_zh']}**"
            for h in term_hits
        ]
        sections.append("#### 1) 命中本地术语与人名主库（优先遵守其统一译名，引用标 `[术语库命中]`）\n" + "\n".join(lines))

    query_seeds: list[str] = [h["original_terms"][0] for h in term_hits[:6] if h.get("original_terms")]
    if extra_terms:
        query_seeds.extend(extra_terms[:6])
    query_seeds.append(title)

    lex_hits = assets.lookup_lexicon(query_seeds, max_hits=3, max_chars=480)
    if lex_hits:
        lines = [
            f"- **{lx['lexicon_title']} · `{lx['headword']}` ({lx['pages']})**：{lx['excerpt'] or '（已定位词条页码）'}"
            for lx in lex_hits
        ]
        sections.append("#### 2) 命中本地权威哲学词典（引用标 `[本地库原典实查]`）\n" + "\n".join(lines))

    hb_hits = assets.lookup_handbooks(
        query_seeds,
        subject_hint="Kant" if ("康德" in sample_text or "kant" in sample_text.lower()) else "",
        max_hits=2,
        max_chars=450,
    )
    if hb_hits:
        lines = [
            f"- **{hb['handbook_title']} · {hb['entry_title']}**：{hb['excerpt'] or '（已定位评注章节）'}"
            for hb in hb_hits
        ]
        sections.append("#### 3) 命中本地评注手册（引用标 `[本地库原典实查]`）\n" + "\n".join(lines))

    # 全书抽检原典引文并直接提取批判版原文
    pre_citations = extract_and_merge_citations([], pages_doc, assets=assets)
    matched_cits = [c for c in pre_citations if c.local_status == "matched_local" and c.local_locator and c.mentioned_pages][:4]
    if matched_cits:
        lines = [
            f"- **{c.raw_ref}**（{c.local_locator.get('volume_key')} p.{c.local_locator.get('page')}，文内见 p.{c.mentioned_pages[0]}）：{str(c.local_locator.get('excerpt', ''))[:320]}"
            for c in matched_cits
            if c.local_locator
        ]
        sections.append("#### 4) 命中本地批判版原典实文（引用标 `[本地库原典实查]`）\n" + "\n".join(lines))

    if not sections:
        return ""
    return (
        "=== 本地馆藏工具书与术语库实查（只读挂载） ===\n"
        + "\n\n".join(sections)
    )[:7500]


def decide_profile(
    requested_profile: Literal["auto", "article", "monograph"],
    pages_doc: PagesDocument,
) -> Literal["article", "monograph"]:
    if requested_profile in ("article", "monograph"):
        return requested_profile
    total_tokens = sum(estimate_tokens(p.text) for p in pages_doc.pages)
    if pages_doc.page_count <= 60 and total_tokens <= 45_000:
        return "article"
    return "monograph"


def _add_usage(acc: LLMUsage, u: LLMUsage) -> LLMUsage:
    return LLMUsage(
        input_tokens=acc.input_tokens + u.input_tokens,
        output_tokens=acc.output_tokens + u.output_tokens,
        total_tokens=acc.total_tokens + u.total_tokens,
    )


async def run_prelude_pipeline(
    book_id: str,
    settings: Settings,
    store: PackStore,
    profile_override: Literal["auto", "article", "monograph"] | None = None,
    provider_override: str | None = None,
    model_override: str | None = None,
    force: bool = False,
    on_progress: ProgressCallback | None = None,
    provider: LLMProvider | None = None,
    snapshot: tuple[PagesDocument, Sources] | None = None,
    chapter_node_ids: list[str] | None = None,
) -> PreludeBundle:
    manifest = store.get_manifest(book_id)
    toc: TocDocument = store.get_toc(book_id, slot="primary")
    pages_doc, sources = snapshot or (store.get_pages(book_id, slot="primary"), {})
    prompt_pages = marked_pages(pages_doc, sources)
    isolate = sources != manifest.prelude_state.ocr_sources

    state = manifest.prelude_state
    requested = "monograph" if chapter_node_ids else profile_override or manifest.profile
    state.selected_node_ids = list(chapter_node_ids or [])
    state.completed_batches = state.total_batches = 0
    actual_profile = decide_profile(requested, pages_doc)
    if actual_profile == "article":
        state.scope = "full"
        state.covered_node_ids = []
    llm = provider or resolve_provider(
        settings,
        role="prelude",
        provider_override=provider_override,
        model_override=model_override,
    )

    manifest.prelude_state.status = "running"
    manifest.prelude_state.profile_used = actual_profile
    manifest.prelude_state.provider = llm.provider_name
    manifest.prelude_state.model = llm.model
    manifest.prelude_state.error_message = None
    if actual_profile == "article":
        store.save_manifest(manifest)

    async def emit(
        stage: str, msg: str, prog: float, done_ch: int = 0, total_ch: int = 0
    ) -> None:
        if on_progress is not None:
            await on_progress(
                PreludeProgressEvent(
                    stage=stage,
                    message=msg,
                    progress=prog,
                    completed_chapters=done_ch,
                    total_chapters=total_ch,
                )
            )

    assets = ReadonlyAssetsGateway(settings)
    total_usage = LLMUsage()
    try:
        if actual_profile == "article":
            result = await _run_article_pipeline(
                book_id, manifest.title, toc, prompt_pages, llm, assets, emit, bool(sources)
            )
            briefs, glossary, citations, reading_map_md, context_memo_md, book_summary, total_usage = result
        else:
            result = await _run_monograph_pipeline(
                book_id, manifest.title, toc, prompt_pages, store, llm, assets, force, emit,
                manifest, chapter_node_ids, sources, isolate
            )
            briefs, glossary, citations, reading_map_md, context_memo_md, book_summary, total_usage = result

        if actual_profile == "article":
            state.covered_node_ids = list(dict.fromkeys(b.node_id for b in briefs))
        await emit("verify", "正在执行页码实证核查、术语库对齐与本地原典回查…", 0.92)
        page_count = pages_doc.page_count
        verified_briefs = verify_chapter_briefs(briefs, page_count)
        evidence = _covered_pages(pages_doc, toc, state.covered_node_ids) if state.scope == "partial" else pages_doc
        verified_glossary = verify_glossary(glossary, evidence, assets=assets)
        verified_citations = extract_and_merge_citations(citations, evidence, assets=assets)
        verified_reading_map = normalize_and_verify_page_anchors(
            reading_map_md, page_count
        )
        verified_context_memo = normalize_and_verify_page_anchors(
            context_memo_md, page_count
        )

        mark_prelude(verified_briefs, verified_glossary, verified_citations, sources)
        verified_reading_map = safe_labels(verified_reading_map, sources)
        verified_context_memo = safe_labels(verified_context_memo, sources)
        book_summary = safe_labels(book_summary, sources)

        # 保存所有导读产物与轻量 structure_map.json
        if actual_profile == "monograph":
            previous = {card.node_id: card for card in store.get_chapter_briefs(book_id)}
            active = set(state.selected_node_ids or state.covered_node_ids)
            verified_briefs = [b if b.node_id in active else previous.get(b.node_id, b) for b in verified_briefs]
        store.save_chapter_briefs(book_id, verified_briefs)
        store.save_glossary(book_id, verified_glossary)
        store.save_citations(book_id, verified_citations)
        store.save_prelude_markdown(
            book_id, verified_reading_map, verified_context_memo
        )

        brief_map = {b.node_id: b for b in verified_briefs}
        structure_items = [
            StructureChapterItem(
                node_id=b.node_id,
                title=b.title,
                start_page=b.start_page,
                end_page=b.end_page,
                role_summary=b.core_thesis[:180],
            )
            for b in verified_briefs
            if actual_profile == "article" or b.node_id in state.covered_node_ids
        ]
        if not structure_items:
            structure_items = [
                StructureChapterItem(
                    node_id=n.node_id,
                    title=n.title,
                    start_page=n.start_page,
                    end_page=n.end_page,
                    role_summary=brief_map[n.node_id].core_thesis[:180]
                    if n.node_id in brief_map
                    else "",
                )
                for n in toc.nodes
            ]
        # primary/ is the native CLI read grant. Keep OCR-derived summaries
        # out of that directory and of later native-only prompts.
        if not sources:
            store.save_structure_map(
                book_id,
                StructureMap(
                    book_id=book_id,
                    book_summary=book_summary[:600],
                    chapters=structure_items,
                ),
            )

        manifest.prelude_state.ocr_sources = sources
        manifest.prelude_state.status = "ready"
        manifest.prelude_state.generated_at = utc_now_iso()
        manifest.prelude_state.token_usage.input = total_usage.input_tokens
        manifest.prelude_state.token_usage.output = total_usage.output_tokens
        manifest.prelude_state.token_usage.total = total_usage.total_tokens
        store.save_manifest(manifest)

        await emit("done", "前置学术导读生成完成。", 1.0)
        return store.get_prelude_bundle(book_id)

    except asyncio.CancelledError:
        state.status = "paused"
        store.save_manifest(manifest)
        await emit("paused", "导读已暂停，已完成的章节已保留。",
                   state.completed_batches / max(1, state.total_batches),
                   state.completed_batches, state.total_batches)
        return store.get_prelude_bundle(book_id)
    except Exception as exc:
        err_msg = str(exc)
        if actual_profile == "monograph" and state.completed_batches > 0:
            err_msg = (
                f"{err_msg}（已完成 {state.completed_batches}/{state.total_batches} 批并保留进度，"
                "可直接重新生成从断点续跑）"
            )
        manifest.prelude_state.status = "error"
        manifest.prelude_state.error_message = err_msg
        store.save_manifest(manifest)
        await emit("error", f"导读生成失败：{err_msg}", 1.0)
        raise


async def _run_article_pipeline(
    book_id: str,
    title: str,
    toc: TocDocument,
    pages_doc: PagesDocument,
    llm,
    assets: ReadonlyAssetsGateway,
    emit,
    with_ocr: bool = False,
):
    _ = book_id
    await emit("extract", f"以论文轻量版单次直读《{title}》（共 {pages_doc.page_count} 页）并匹配本地工具书…", 0.18)
    full_text = format_pages_with_markers(pages_doc.pages)
    local_ref_packet = _build_local_reference_packet(title, pages_doc, assets)
    toc_lines = "\n".join(
        f"- {n.node_id}: {n.title} (p.{n.start_page}-{n.end_page})"
        for n in toc.nodes
    ) or "- ch-01: 全文"

    sys_prompt = (
        "你是一位严谨的哲学与人文学科研究助手。请通读以下带有 `[PAGE N]` 标记的学术文献全文，"
        "结合本地馆藏工具书与术语记忆，一次性生成完整导读 JSON。\n"
        + _evidence_rules(local_ref_packet) + guide_instruction("article") + (RULES if with_ocr else "")
    )
    user_json = (
        f"文献标题：《{title}》（共 {pages_doc.page_count} 页）\n"
        f"目录骨架：\n{toc_lines}\n\n"
        + (f"{local_ref_packet}\n\n" if local_ref_packet else "")
        + "请严格输出 ArticleFullOutput JSON：\n"
        "1) `book_summary`（200字以内全文总纲）；\n"
        "2) `chapter_briefs`（对应目录节的 core_thesis（120-260字，1-2个短自然段并用空行分段）、argument_steps 3-5条、polemical_targets、key_terms、key_pages）；\n"
        "3) `glossary`（8-14个核心术语，含 original_term、language、standard_zh、book_specific_sense、first_page、key_pages、evidence_tier，优先遵守本地术语主库译名）；\n"
        "4) `citations`（最核心 3-8 条原典引文，含 raw_ref、normalized_key、author、work、mentioned_pages）；\n"
        "5) `reading_map_md`（《通读脉络.md》：用 ## 分节、短自然段空行分段，含全文论证弧线、逐节功能、跨节呼应，附 `[[p:N]]` 与来源标签）；\n"
        "6) `context_memo_md`（《语境与研究备忘.md》：用 ## 分节、短自然段空行分段，仅就有据可查的学术背景和阐释争议说明它们如何影响当前读法，善用上方本地工具书）。\n\n"
        f"正文内容：\n{full_text[:90000]}"
    )

    await emit("reading_map", "正在综合生成《通读脉络》《语境备忘》与核心术语表…", 0.45)
    try:
        out, usage = await llm.complete_json(sys_prompt, prompt_text(user_json), ArticleFullOutput)
    except JsonOutputTruncatedError:
        await emit("reading_map", "论文单次综合输出较长，自动切换为分步生成章节卡片与通读脉络…", 0.52)
        brief_sys = (
            "你是一位严谨的哲学与人文学科研究助手。请通读以下文献并输出各节微导读 JSON。\n"
            + _evidence_rules(local_ref_packet) + guide_instruction("chapter") + (RULES if with_ocr else "")
        )
        brief_user = (
            f"文献标题：《{title}》（共 {pages_doc.page_count} 页）\n"
            f"目录骨架（briefs 数组请尽量对应以下节）：\n{toc_lines}\n\n"
            "请输出 ChapterBatchBriefOutput JSON（`briefs` 每项含 node_id、title、start_page、end_page、"
            "core_thesis、argument_steps、polemical_targets、key_terms、key_pages）。\n\n"
            f"正文内容：\n{full_text[:90000]}"
        )
        brief_out, u_brief = await llm.complete_json(
            brief_sys, prompt_text(brief_user), ChapterBatchBriefOutput
        )
        base_context = (
            f"文献标题：《{title}》（共 {pages_doc.page_count} 页）\n"
            f"目录骨架：\n{toc_lines}\n\n"
            + (f"{local_ref_packet}\n\n" if local_ref_packet else "")
            + f"正文内容：\n{full_text[:60000]}"
        )
        reduce_sys = (
            "你是一位严谨的哲学与人文学科研究助手。请基于以下学术文献与本地工具书，生成通读脉络、语境备忘、术语表与引文索引。\n"
            + _evidence_rules(local_ref_packet) + guide_instruction("reduce") + (RULES if with_ocr else "")
        )
        reduce_user = (
            f"{base_context}\n\n"
            "请输出 ReduceGlobalOutput JSON：\n"
            "1) `book_summary`（200字以内全文总纲）；\n"
            "2) `reading_map_md`（《通读脉络.md》）；\n"
            "3) `context_memo_md`（《语境与研究备忘.md》）；\n"
            "4) `glossary`（8-14个核心术语）；\n"
            "5) `citations`（最核心 3-8 条原典引文）。"
        )
        reduced, u_red = await _reduce_global(
            llm, reduce_sys, reduce_user, base_context, False, emit, 1
        )
        out = ArticleFullOutput(
            book_summary=reduced.book_summary,
            chapter_briefs=brief_out.briefs,
            glossary=reduced.glossary,
            citations=reduced.citations,
            reading_map_md=reduced.reading_map_md,
            context_memo_md=reduced.context_memo_md,
        )
        usage = _add_usage(u_brief, u_red)
    toc_by_id = {n.node_id: n for n in toc.nodes}
    briefs = []
    for d in out.chapter_briefs:
        toc_node = toc_by_id.get(d.node_id)
        sp = toc_node.start_page if toc_node else d.start_page
        ep = toc_node.end_page if toc_node else d.end_page
        briefs.append(
            ChapterBrief(
                node_id=d.node_id,
                title=d.title,
                start_page=sp,
                end_page=max(sp, ep),
                core_thesis=d.core_thesis,
                argument_steps=d.argument_steps,
                polemical_targets=d.polemical_targets,
                key_terms=d.key_terms,
                key_pages=d.key_pages,
                evidence_tier=EvidenceTier.BOOK_TEXT,
            )
        )

    return (
        briefs,
        out.glossary,
        out.citations,
        out.reading_map_md,
        out.context_memo_md,
        out.book_summary,
        usage,
    )


def _covered_pages(pages: PagesDocument, toc: TocDocument, ids: list[str]) -> PagesDocument:
    """Keep absolute page numbers while excluding uncovered text from synthesis and verification."""
    covered = {p for n in toc.nodes if n.node_id in ids
               for p in range(n.start_page, min(n.end_page, pages.page_count) + 1)}
    return pages.model_copy(update={"pages": [
        p if p.page_num in covered else p.model_copy(update={"text": "", "blocks": []})
        for p in pages.pages
    ]})


async def _run_map_batch(
    llm: LLMProvider,
    title: str,
    batch: ChapterBatch,
    pages_doc: PagesDocument,
    with_ocr: bool,
    emit: Callable[[str, str, float, int, int], Awaitable[None]],
    idx: int,
    total_batches: int,
) -> tuple[ChapterBatchBriefOutput, LLMUsage]:
    batch_node_ids = [n.node_id for n in batch.chapter_nodes] or ["ch-01"]
    chapters_outline = "\n".join(
        f"- [{n.node_id}] {n.title} (p.{n.start_page}-{n.end_page})"
        for n in batch.chapter_nodes
    ) or f"- [ch-01] 正文 (p.{batch.start_page}-{batch.end_page})"
    sys_prompt = (
        "你是一位严谨的学术文献编审。请为本批文本中每个 `=== CHAPTER [node_id] ... ===` 分别生成结构化微导读。\n"
        + _evidence_rules() + guide_instruction("chapter") + (RULES if with_ocr else "")
    )
    user_prompt = (
        f"书名：《{title}》\n"
        f"本批涵盖章节列表（briefs 数组必须逐一对应以下 node_id）：\n{chapters_outline}\n\n"
        f"请输出 ChapterBatchBriefOutput JSON（`briefs` 数组每项精确提炼该节的 node_id、title、start_page、end_page、"
        f"core_thesis（精炼 120-260 字，1-2 个短自然段并用空行分段）、argument_steps（2-5步）、polemical_targets、key_terms、key_pages）。\n\n"
        f"本批原文：\n{batch.text_with_markers}"
    )

    try:
        batch_out, u = await llm.complete_json(sys_prompt, prompt_text(user_prompt), ChapterBatchBriefOutput)
        if sorted(b.node_id for b in batch_out.briefs) == sorted(batch_node_ids):
            return batch_out, u
        if len(batch.chapter_nodes) <= 1:
            raise ValueError("本批导读返回的章节与所选目录不符，请重试")
        usage = u
    except JsonOutputTruncatedError:
        if len(batch.chapter_nodes) <= 1:
            raise
        usage = LLMUsage()

    await emit(
        "map",
        f"第 {idx}/{total_batches} 批合批输出异常，自动拆分为单章逐节重试…",
        0.1 + 0.55 * ((idx - 1) / max(1, total_batches)),
        idx - 1,
        total_batches,
    )
    merged_briefs: list[ChapterBriefDraft] = []
    for node in batch.chapter_nodes:
        start_p = max(1, node.start_page)
        end_p = min(pages_doc.page_count, max(start_p, node.end_page))
        node_pages = [p for p in pages_doc.pages if start_p <= p.page_num <= end_p]
        node_text = (
            f"=== CHAPTER [{node.node_id}] {node.title} (p.{start_p}-{end_p}) ===\n"
            + format_pages_with_markers(node_pages)
            if node_pages
            else batch.text_with_markers
        )
        single_prompt = (
            f"书名：《{title}》\n"
            f"本批涵盖章节列表（briefs 数组必须仅包含以下 1 个 node_id）：\n"
            f"- [{node.node_id}] {node.title} (p.{node.start_page}-{node.end_page})\n\n"
            f"请输出 ChapterBatchBriefOutput JSON（`briefs` 数组仅含 1 项，精确提炼该节的 node_id、title、start_page、end_page、"
            f"core_thesis（精炼 120-260 字，1-2 个短自然段并用空行分段）、argument_steps（2-5步）、polemical_targets、key_terms、key_pages）。\n\n"
            f"本批原文：\n{node_text}"
        )
        single_out, single_usage = await llm.complete_json(
            sys_prompt, prompt_text(single_prompt), ChapterBatchBriefOutput
        )
        usage = _add_usage(usage, single_usage)
        if sorted(b.node_id for b in single_out.briefs) != [node.node_id]:
            raise ValueError(f"单章重试「{node.title}」返回的章节与目录不符，请重试")
        merged_briefs.extend(single_out.briefs)

    return ChapterBatchBriefOutput(briefs=merged_briefs), usage


async def _run_monograph_pipeline(
    book_id: str,
    title: str,
    toc: TocDocument,
    pages_doc: PagesDocument,
    store: PackStore,
    llm,
    assets: ReadonlyAssetsGateway,
    force: bool,
    emit,
    manifest: BookManifest,
    selected: list[str] | None,
    sources: Sources,
    isolate: bool,
):
    with_ocr = bool(sources)
    state = manifest.prelude_state
    batches = build_monograph_batches(toc, pages_doc, selected_node_ids=selected)
    if not batches:
        batches = [
            ChapterBatch(
                batch_id="batch-001",
                chapter_nodes=[],
                start_page=1,
                end_page=pages_doc.page_count,
                text_with_markers=f"=== CHAPTER [ch-01] 全书正文 (p.1-{pages_doc.page_count}) ===\n"
                + format_pages_with_markers(pages_doc.pages[:40]),
                est_tokens=10000,
            )
        ]

    order = [n.node_id for n in toc.nodes] or ["ch-01"]
    last_batch = {node.node_id: i for i, batch in enumerate(batches, 1)
                  for node in batch.chapter_nodes}
    state.selected_node_ids = list(last_batch) if selected else []
    state.total_batches = total_batches = len(batches)
    usage = LLMUsage()
    cards = {} if force and not selected else {b.node_id: b for b in store.get_chapter_briefs(book_id)}
    if force and not selected:
        store.save_chapter_briefs(book_id, [])
    # Keep unrelated cards on disk, but never send stale OCR evidence to a new prompt.
    preserved = {nid: card for nid, card in cards.items()
                 if nid not in order or (nid not in last_batch and (
                     isolate or (state.scope == "partial" and nid not in state.covered_node_ids)
                 ))}
    cards = {nid: card for nid, card in cards.items() if nid not in preserved}
    if isolate:
        cards.clear()
    # A split chapter becomes covered only after its final part is committed.
    for batch in batches:
        if "#part" in batch.batch_id:
            cards.pop(batch.chapter_nodes[0].node_id, None)
    state.ocr_sources = sources

    def checkpoint(done: int) -> None:
        state.completed_batches = done
        state.covered_node_ids = [nid for nid in order if nid in cards]
        state.scope = "partial" if len(state.covered_node_ids) < len(order) else "full"
        store.save_manifest(manifest, update_index=done == 0)

    checkpoint(0)
    chunk_results: dict[str, list[ChapterBriefDraft]] = {}
    for idx, batch in enumerate(batches, start=1):
        batch_node_ids = [n.node_id for n in batch.chapter_nodes] or ["ch-01"]
        split = "#part" in batch.batch_id
        if not force and not split and all(nid in cards for nid in batch_node_ids):
            checkpoint(idx)
            await emit("map", f"复用已缓存导读第 {idx}/{total_batches} 批",
                       0.1 + 0.55 * idx / total_batches, idx, total_batches)
            continue

        await emit(
            "map",
            f"正在精读第 {idx}/{total_batches} 批（含 {len(batch_node_ids)} 节，p.{batch.start_page}–{batch.end_page}）…",
            0.1 + 0.55 * ((idx - 1) / total_batches),
            idx - 1,
            total_batches,
        )
        # Split drafts are keyed by content, independent of selection or batch order.
        digest = hashlib.sha256(batch.text_with_markers.encode()).hexdigest()
        part = store.pack_dir(book_id) / "prelude" / "parts" / f"{digest}.json"
        if split and not force and part.is_file():
            batch_out = ChapterBatchBriefOutput.model_validate_json(part.read_bytes())
            if sorted(b.node_id for b in batch_out.briefs) != sorted(batch_node_ids):
                raise ValueError("本批导读返回的章节与所选目录不符，请重试")
        else:
            batch_out, u = await _run_map_batch(
                llm, title, batch, pages_doc, with_ocr, emit, idx, total_batches
            )
            usage = _add_usage(usage, u)
        if split:
            atomic_write_json(part, batch_out)
        for draft in batch_out.briefs:
            chunk_results.setdefault(draft.node_id, []).append(draft)
        finished = {nid: chunk_results.pop(nid) for nid in batch_node_ids if last_batch.get(nid, idx) == idx}
        merged = _merge_chunk_drafts(finished, toc)
        mark_prelude(merged, [], [], sources)
        cards.update((b.node_id, b) for b in merged)
        in_progress = _merge_chunk_drafts(chunk_results, toc)
        mark_prelude(in_progress, [], [], sources)
        store.save_chapter_briefs(book_id, list((preserved | cards).values()) + in_progress)
        checkpoint(idx)
        await emit(
            "map",
            f"已完成第 {idx}/{total_batches} 批（含 {len(batch_node_ids)} 节）",
            0.1 + 0.55 * (idx / total_batches),
            idx,
            total_batches,
        )

    final_briefs = [cards[nid] for nid in order if nid in cards]
    partial = state.scope == "partial"
    if partial:
        pages_doc = _covered_pages(pages_doc, toc, state.covered_node_ids)

    # Reduce 阶段：综合全部微导读卡 + 前言精选页 + 本地工具书实查
    await emit("reduce", "正在融合本地工具书并综合已覆盖章节的论证弧线、语境备忘与术语体系…", 0.72, total_batches, total_batches)
    extra_terms: list[str] = []
    for b in final_briefs:
        extra_terms.extend(b.key_terms)
    local_ref_packet = _build_local_reference_packet(title, pages_doc, assets, extra_terms=extra_terms)

    # Give the synthesis prompt real return points beyond the introduction
    # without exceeding the original excerpt allowance.
    key_pages = sorted({n for brief in final_briefs for n in brief.key_pages
                        if 6 < n <= pages_doc.page_count})
    if len(key_pages) > 24:
        key_pages = [key_pages[round(i * (len(key_pages) - 1) / 23)] for i in range(24)]
    cap = min(850, 9000 // max(len(key_pages), 1))
    later = "\n\n".join(
        f"[PAGE {n}]\n{pages_doc.pages[n - 1].text[:cap]}"
        for n in key_pages if pages_doc.pages[n - 1].text.strip()
    )[:10000]
    intro_sample = format_pages_with_markers(pages_doc.pages[:6])[:22000 - len(later)]
    briefs_digest = "\n\n".join(
        f"### {b.node_id} · {b.title} (p.{b.start_page}-{b.end_page})\n"
        f"- 核心命题：{b.core_thesis}\n"
        f"- 推进步骤：{'；'.join(b.argument_steps)}\n"
        f"- 交锋对象：{', '.join(b.polemical_targets) or '无明确提及'}\n"
        f"- 关键术语：{', '.join(b.key_terms)}"
        for b in final_briefs
    )

    reduce_sys = (
        "你是一位顶尖哲学/人文学科学术主编。请基于全书逐章微导读、关键页原文与本地馆藏工具书实查，进行跨章综合，生成全书导读仪表盘数据。\n"
        + _evidence_rules(local_ref_packet) + guide_instruction("reduce") + (RULES if with_ocr else "")
    )
    base_context = (
        f"书名：《{title}》（共 {pages_doc.page_count} 页）\n\n"
        + (f"{local_ref_packet}\n\n" if local_ref_packet else "")
        + f"各章微导读汇总：\n{briefs_digest[:85000]}\n\n"
        f"开篇及章节关键页原文抽样：\n{intro_sample}\n\n{later}"
    )
    reduce_user = (
        f"{base_context}\n\n"
        f"请输出 ReduceGlobalOutput JSON：\n"
        f"1) `book_summary`：250字以内的全书总纲；\n"
        f"2) `reading_map_md`：《通读脉络.md》完整 Markdown（用 ## 分节、每段约 120-240 字并用空行分段，含全书论证弧线、逐章功能、跨章呼应，附 `[[p:N]]`）；\n"
        f"3) `context_memo_md`：《语境与研究备忘.md》完整 Markdown（用 ## 分节、每段约 120-240 字并用空行分段，仅就有据可查的学术背景和阐释争议说明它们如何影响当前读法）；\n"
        f"4) `glossary`：全书核心术语表（12-24条，每条释义精炼在 40-80 字以内，含 first_page 与 book_specific_sense，优先采用上方本地术语主库译名）；\n"
        f"5) `citations`：全书高频原典引文索引（最多 24 条，按重要度排序）。"
    )
    if partial:
        constraint = "仅基于已选且已覆盖的章节综合《通读脉络》《语境备忘》《术语表》，严禁推测或补全未覆盖章节的内容。"
        reduce_sys = reduce_sys.replace("全书", "已覆盖章节") + constraint
        base_context = base_context.replace("全书", "已覆盖章节")
        reduce_user = reduce_user.replace("全书", "已覆盖章节") + constraint
    reduced, u_red = await _reduce_global(
        llm, reduce_sys, reduce_user, base_context, partial, emit, total_batches
    )
    usage = _add_usage(usage, u_red)

    return (
        final_briefs + list(preserved.values()),
        reduced.glossary,
        reduced.citations,
        reduced.reading_map_md,
        reduced.context_memo_md,
        reduced.book_summary,
        usage,
    )


def _merge_chunk_drafts(
    chunk_results: dict[str, list[ChapterBriefDraft]],
    toc: TocDocument,
) -> list[ChapterBrief]:
    node_order = [n.node_id for n in toc.nodes]
    ordered_keys = [nid for nid in node_order if nid in chunk_results] + [
        nid for nid in chunk_results if nid not in node_order
    ]

    briefs: list[ChapterBrief] = []
    for nid in ordered_keys:
        drafts = chunk_results[nid]
        first = drafts[0]
        all_steps: list[str] = []
        all_targets: list[str] = []
        all_terms: list[str] = []
        all_pages: list[int] = []
        theses: list[str] = []
        for d in drafts:
            if d.core_thesis:
                theses.append(d.core_thesis)
            all_steps.extend(d.argument_steps)
            for t in d.polemical_targets:
                if t not in all_targets:
                    all_targets.append(t)
            for term in d.key_terms:
                if term not in all_terms:
                    all_terms.append(term)
            all_pages.extend(d.key_pages)
        clean_title = first.title.split("（第 ")[0].strip()
        briefs.append(
            ChapterBrief(
                node_id=nid,
                title=clean_title,
                start_page=min(d.start_page for d in drafts),
                end_page=max(d.end_page for d in drafts),
                core_thesis="\n\n".join(t.strip() for t in theses if t.strip()),
                argument_steps=all_steps[:10],
                polemical_targets=all_targets[:8],
                key_terms=all_terms[:10],
                key_pages=sorted(set(all_pages))[:12],
                evidence_tier=EvidenceTier.BOOK_TEXT,
            )
        )
    return briefs
