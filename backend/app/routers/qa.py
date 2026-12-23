from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.citation_text import fold_text
from app.ingest.segments import build_segments_document
from app.pipelines.citation_index import CitationIndex
from app.pipelines.content_refresh import sync_edition_segments
from app.pipelines.ocr_book import RULES, description, mark_refs, materialize_ocr_pages, reading_copy
from app.pipelines.ocr_reading import ocr_citations, ocr_stream, selection_matches, transcript
from app.pipelines.page_ocr import read_cached, source
from app.pipelines.page_repair import RepairConflict, check_source
from app.llm.protocol_filter import strip_protocol_tags
from app.llm.router import resolve_provider
from app.pipelines.context_assembler import (
    AssembledContext,
    ParallelContextExcerpt,
    assemble_qa_context,
)
from app.pipelines.reading_modes import mode_label, prompt_text
from app.pipelines.verifier import EditionVerificationContext, verify_qa_citations
from app.schemas.alignment import SegmentGroupLink
from app.schemas.bookpack import BookManifest, HighlightItem, PagesDocument, StructureMap, StudyNote
from app.schemas.qa import QaMessage, QaStreamRequest, QaThread, SelectionContext, ToolTraceItem
from app.storage.assets_readonly import ReadonlyAssetsGateway
from app.storage.pack_store import PackStore, default_short_label, utc_now_iso
from app.storage.runtime_config import AiRuntimeConfig, RuntimeConfigStore

router = APIRouter(prefix="/api/v1/books", tags=["qa"])


def get_store(settings: Settings = Depends(get_settings)) -> PackStore:
    return PackStore(settings)


class CreateThreadRequest(BaseModel):
    title: str = "新伴读对话"


_highlights_lock = Lock()


class CreateHighlightRequest(BaseModel):
    study: StudyNote | None = None
    ocr_revision: str | None = None
    doc_slot: str = "primary"
    edition_id: str | None = None
    block_id: str | None = None
    segment_id: str | None = None
    page_num: int
    text: str
    rects: list[list[float]] = []
    note: str = ""
    color: str = "gold"


def _highlight_edition_id(h: HighlightItem) -> str:
    return h.edition_id or ("companion" if h.doc_slot == "companion" else "primary")


def _build_harness_prompts(
    book_title: str,
    pages_doc: PagesDocument,
    assembled: AssembledContext,
    cfg: AiRuntimeConfig,
) -> tuple[str, str]:
    """构建原生 CLI Agent 模式的首轮全量指令与 --resume 续轮增量指令。"""
    pack_notes = (
        "只读查询本书已授权的正文、目录；导读资料限于本轮提供的摘录。不得查看个人工作区、配置、其他对话或无关文件，不披露文件路径。"
        if cfg.allow_bookpack_tools
        else "- 本次未开放工作区文件读取权限，请仅依据下文提供文本作答。"
    )
    mcp_notes = (
        "- **本地学术文献库 MCP（可选）**：已授权只读调用。若本机已挂载兼容的只读文献库 MCP，可按需检索原典、词典或研究手册实查。"
        if cfg.allow_library_mcp
        else "- 本次已关闭外部文献库 MCP 自主调用，请勿调用任何外部 MCP 工具。"
    )

    rules_block = (
        "【Scholium 原生学术伴读 Agent 协议（严格只读）】\n"
        f"你正在伴读学术文献《{book_title}》（共 {pages_doc.page_count} 页）。\n"
        "1. **绝对只读红线**：严禁创建、修改或删除任何文件，严禁执行任何破坏性 shell 命令。\n"
        f"2. **可用工具边界**：\n{pack_notes}\n{mcp_notes}\n"
        "逐字引用时，将短语与页码紧邻写成「原文短语」[[p:N]]，跨页原文仅标起始页且须同时读到下一页，意译只标页码。\n"
        "3. 按本轮实际提供的材料区分来源。工具权限不是实查证据，只有本轮工具确实返回了相关条目，"
        "才能另据该条目标注来源。禁止虚报命中。\n"
    )

    # Reuse the same focus excerpt and history as the stateless request.
    transcript = "\n\n".join(f"{m['role']}: {m['content']}" for m in assembled.messages)
    initial_prompt = f"{rules_block}\n{assembled.system_prompt}\n\n{transcript}"
    manifest = assembled.manifest
    turn_prompt = (
        f"{rules_block}\n本轮焦点第 {manifest.focus_page} 页。{assembled.system_prompt}\n"
        + transcript
    )
    return prompt_text(initial_prompt), prompt_text(turn_prompt)


def _get_segments_ro(store: PackStore, book_id: str, edition_id: str, doc_info):
    seg_doc, _, _ = sync_edition_segments(
        store, book_id, edition_id, doc_info, persist=False, sync_ocr=True
    )
    return seg_doc


def _build_parallel_excerpt(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    *,
    active_edition_id: str,
    parallel_edition_id: str | None,
    focus_page: int,
    selection: SelectionContext | None,
) -> ParallelContextExcerpt | None:
    if not manifest.editions:
        return None
    target_ed = parallel_edition_id or ("primary" if active_edition_id != "primary" else None)
    if not target_ed or target_ed == active_edition_id:
        return None
    pivot_id = manifest.alignment_pivot_id
    if pivot_id not in (active_edition_id, target_ed):
        return None

    try:
        _, src_res = store.resolve_edition(book_id, active_edition_id)
        _, dst_res = store.resolve_edition(book_id, target_ed)
    except (ValueError, FileNotFoundError):
        return None

    reverse = active_edition_id != pivot_id
    aligned_entry = src_res.entry if reverse else dst_res.entry
    if aligned_entry is None:
        return None
    alignment = store.get_edition_alignment(book_id, aligned_entry.edition_id)
    if not alignment.segment_links:
        return None

    try:
        src_segs = _get_segments_ro(store, book_id, src_res.edition_id, src_res.doc)
        dst_segs = _get_segments_ro(store, book_id, dst_res.edition_id, dst_res.doc)
    except (FileNotFoundError, ValueError, OSError):
        return None

    src_by_id = {s.segment_id: s for s in src_segs.segments}
    dst_by_id = {s.segment_id: s for s in dst_segs.segments}

    chosen_src_ids: list[str] = []
    if selection and selection.segment_id and selection.segment_id in src_by_id:
        chosen_src_ids.append(selection.segment_id)
    else:
        page_segs = [
            s for s in src_segs.segments
            if s.kind != "footnote" and any(f.page_num == focus_page for f in s.fragments)
        ]
        sel_folded = fold_text(selection.selected_text).lower() if selection and selection.selected_text else ""
        if sel_folded and len(sel_folded) >= 4:
            for s in page_segs:
                if sel_folded[:24] in fold_text(s.text).lower():
                    chosen_src_ids.append(s.segment_id)
                    break
        if not chosen_src_ids:
            chosen_src_ids = [s.segment_id for s in page_segs[:4]]

    if not chosen_src_ids:
        return None

    link_by_src: dict[str, SegmentGroupLink] = {}
    for lnk in alignment.segment_links:
        keys = lnk.edition_segment_ids if reverse else lnk.pivot_segment_ids
        for sid in keys:
            prev = link_by_src.get(sid)
            if prev is None or (lnk.locked and not prev.locked) or lnk.confidence > prev.confidence:
                link_by_src[sid] = lnk

    phys_to_printed: dict[int, str] = {}
    if not reverse:
        phys_to_printed = {phys: prt for prt, phys in alignment.page_label_map.items()}
    else:
        try:
            dst_pages = store.get_pages(book_id, slot=dst_res.edition_id)
            for pg in dst_pages.pages:
                if pg.page_label and pg.page_label != str(pg.page_num):
                    phys_to_printed[pg.page_num] = pg.page_label
        except FileNotFoundError:
            pass

    target_texts: list[str] = []
    used_targets = []
    seen_target_ids: set[str] = set()
    pages_set: set[int] = set()
    labels_seen: list[str] = []
    min_conf = 1.0
    any_low = False
    any_stale = False

    pivot_segs_rev = src_segs.source_revision if not reverse else dst_segs.source_revision
    target_segs_rev = dst_segs.source_revision if not reverse else src_segs.source_revision
    revisions_match = (
        (not alignment.pivot_revision or alignment.pivot_revision == pivot_segs_rev)
        and (not alignment.target_revision or alignment.target_revision == target_segs_rev)
    )

    for sid in chosen_src_ids:
        lnk = link_by_src.get(sid)
        if lnk is None or lnk.stale:
            continue
        if not lnk.locked:
            if not revisions_match or lnk.confidence < 0.60:
                continue
        dst_ids = lnk.pivot_segment_ids if reverse else lnk.edition_segment_ids
        matched_any = False
        for tid in dst_ids:
            if tid in seen_target_ids:
                continue
            tr = dst_by_id.get(tid)
            if tr is None:
                continue
            seen_target_ids.add(tid)
            used_targets.append(tr)
            target_texts.append(tr.text)
            matched_any = True
            for frag in tr.fragments:
                pages_set.add(frag.page_num)
                lbl = phys_to_printed.get(frag.page_num) or frag.page_label or str(frag.page_num)
                if lbl not in labels_seen:
                    labels_seen.append(lbl)
        if matched_any:
            min_conf = min(min_conf, lnk.confidence)
            if lnk.confidence < 0.52:
                any_low = True
            if lnk.stale:
                any_stale = True

    if not target_texts:
        return None

    has_ocr = any(t.text_source != "native" for t in used_targets)
    ocr_reviewed_only = has_ocr and all(
        t.text_source == "ocr_reviewed" for t in used_targets if t.text_source != "native"
    )
    ocr_low = any(t.ocr_low_confidence for t in used_targets)

    return ParallelContextExcerpt(
        edition_id=dst_res.edition_id,
        label=dst_res.label,
        short_label=dst_res.short_label,
        language=dst_res.doc.language,
        text="\n\n".join(target_texts),
        pages=sorted(pages_set),
        page_labels=labels_seen,
        confidence=min_conf,
        low_confidence=any_low,
        stale=any_stale,
        has_ocr=has_ocr,
        ocr_reviewed_only=ocr_reviewed_only,
        ocr_low_confidence=ocr_low,
    )


def _build_edition_contexts(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    *,
    active_edition_id: str,
    active_pages_doc: PagesDocument,
) -> dict[str, EditionVerificationContext]:
    if not manifest.editions and active_edition_id == "primary":
        return {}
    _, active_res = store.resolve_edition(book_id, active_edition_id)
    eff_active_pages, active_ocr_sources = materialize_ocr_pages(
        store.ocr_root(book_id, active_edition_id),
        active_res.doc,
        active_pages_doc,
        include_low=True,
    )
    contexts: dict[str, EditionVerificationContext] = {
        active_edition_id: EditionVerificationContext(
            edition_id=active_edition_id,
            short_label=(
                default_short_label(manifest.primary_doc.language)
                if active_edition_id == "primary"
                else next(
                    (ed.short_label for ed in manifest.editions if ed.edition_id == active_edition_id),
                    active_edition_id,
                )
            ),
            pages_doc=eff_active_pages,
            page_label_map=(
                store.get_edition_alignment(book_id, active_edition_id).page_label_map
                if active_edition_id != "primary"
                else {}
            ),
            ocr_sources=active_ocr_sources,
        )
    }
    if active_edition_id != "primary":
        try:
            p_pages = store.get_pages(book_id, slot="primary")
            p_pages_eff, p_ocr_sources = materialize_ocr_pages(
                store.ocr_root(book_id, "primary"),
                manifest.primary_doc,
                p_pages,
                include_low=True,
            )
            contexts["primary"] = EditionVerificationContext(
                edition_id="primary",
                short_label=default_short_label(manifest.primary_doc.language),
                pages_doc=p_pages_eff,
                ocr_sources=p_ocr_sources,
            )
        except (FileNotFoundError, ValueError, OSError):
            pass
    for ed in manifest.editions:
        if ed.edition_id == active_edition_id:
            continue
        try:
            ed_pages = store.get_pages(book_id, slot=ed.edition_id)
            ed_pages_eff, ed_ocr_sources = materialize_ocr_pages(
                store.ocr_root(book_id, ed.edition_id),
                ed.doc,
                ed_pages,
                include_low=True,
            )
            ed_align = store.get_edition_alignment(book_id, ed.edition_id)
            contexts[ed.edition_id] = EditionVerificationContext(
                edition_id=ed.edition_id,
                short_label=ed.short_label,
                pages_doc=ed_pages_eff,
                page_label_map=ed_align.page_label_map,
                ocr_sources=ed_ocr_sources,
            )
        except (FileNotFoundError, ValueError, OSError):
            continue
    return contexts


@router.get("/{book_id}/threads", response_model=list[QaThread])
def list_threads(book_id: str, store: PackStore = Depends(get_store)) -> list[QaThread]:
    try:
        store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    threads = store.get_threads(book_id)
    if threads:
        try:
            return CitationIndex(store, book_id).history(threads)
        except (OSError, ValueError):
            pass
    return threads


@router.post("/{book_id}/threads", response_model=QaThread)
def create_thread(
    book_id: str,
    req: CreateThreadRequest,
    store: PackStore = Depends(get_store),
) -> QaThread:
    try:
        store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    now = utc_now_iso()
    thread = QaThread(
        thread_id=f"th-{uuid.uuid4().hex[:10]}",
        title=req.title.strip() or "新伴读对话",
        created_at=now,
        updated_at=now,
        messages=[],
    )
    threads = store.get_threads(book_id)
    threads.insert(0, thread)
    store.save_threads(book_id, threads)
    return thread


@router.delete("/{book_id}/threads/{thread_id}")
def delete_thread(
    book_id: str, thread_id: str, store: PackStore = Depends(get_store)
) -> dict:
    threads = store.get_threads(book_id)
    remaining = [t for t in threads if t.thread_id != thread_id]
    if len(remaining) == len(threads):
        raise HTTPException(status_code=404, detail="对话不存在")
    CitationIndex.forget_history(store, book_id)
    store.save_threads(book_id, remaining)
    return {"deleted": True, "thread_id": thread_id}


@router.post("/{book_id}/threads/{thread_id}/reset-session")
def reset_thread_native_session(
    book_id: str, thread_id: str, store: PackStore = Depends(get_store)
) -> dict:
    """清除当前对话绑定的原生 CLI conversation_id，下次提问将重开新原生会话。"""
    threads = store.get_threads(book_id)
    target: QaThread | None = None
    for t in threads:
        if t.thread_id == thread_id:
            target = t
            break
    if target is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    target.native_session_id = None
    target.native_provider = None
    target.native_model = None
    target.updated_at = utc_now_iso()
    store.save_threads(book_id, threads)
    return {"reset": True, "thread_id": thread_id}


@router.post("/{book_id}/qa/stream")
async def stream_qa(
    book_id: str,
    req: QaStreamRequest,
    settings: Settings = Depends(get_settings),
    store: PackStore = Depends(get_store),
) -> StreamingResponse:
    try:
        manifest = store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    focus = req.selection.page_num if req.selection and req.selection.selected_text.strip() else req.page_num
    active_ed = (
        req.selection.edition_id
        if req.selection and req.selection.edition_id
        else req.active_edition_id
    ) or "primary"
    try:
        _, active_res = store.resolve_edition(book_id, active_ed)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    doc = active_res.doc
    active_ed = active_res.edition_id
    if not 1 <= focus <= doc.page_count:
        raise HTTPException(422, "页码越界")
    scan = not doc.has_text_layer or focus in doc.textless_pages
    sources = {}
    scope = req.ocr_revision
    ocr_root = store.ocr_root(book_id, active_ed)
    if scan and not req.include_ocr:
        try:
            await asyncio.to_thread(check_source, manifest, edition_id=active_ed)
        except (RepairConflict, OSError) as exc:
            raise HTTPException(409, "请先恢复导入时的 PDF 原件。") from exc
        record = read_cached(ocr_root, doc.sha256, focus)
        if not req.ocr_revision:
            if active_ed == "primary":
                raise HTTPException(409, "本页没有可用的原文文本层，请在「本页 OCR」中识别并对照原图。")
            if not record or record.quality == "low":
                raise HTTPException(409, "该对照版本此页暂无可用文字层（或为低置信 OCR），请先识别或核对原图。")
            scope = record.revision
        elif not record or record.revision != req.ocr_revision:
            raise HTTPException(409, "本页识别结果已变化或不可用，请重新打开本书并核对。")
        if req.mode != "fast":
            raise HTTPException(409, "OCR 伴读仅支持本页快速问答。")
        if req.reviewed_only and not record.corrected:
            raise HTTPException(409, "本页尚未人工校订，请先核对原图。")
        if record.quality == "low":
            raise HTTPException(409, "本页 OCR 置信度低，请先对照原图人工校订。")
        sources[focus] = source(record)
        pages_doc = transcript(record, doc.page_count)
        if req.selection and (
            (active_ed == "primary" and req.selection.doc_slot != "primary")
            or (req.ocr_revision and req.selection.ocr_revision != record.revision)
            or not selection_matches(pages_doc, req.selection.selected_text)
        ):
            raise HTTPException(409, "选段与本页识别结果不一致，请重新划选。")
    elif not req.include_ocr and (req.ocr_revision or (req.selection and req.selection.ocr_revision)):
        raise HTTPException(409, "本页使用原生文本，请重新划选。")
    if not scan or req.include_ocr:
        try:
            pages_doc = store.get_pages(book_id, slot=active_ed)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "逐页文本不可用，请先修复") from exc

    if req.include_ocr:
        if req.mode != "fast":
            raise HTTPException(409, "包含 OCR 的问答使用快速伴读。")
        try:
            await asyncio.to_thread(check_source, manifest, edition_id=active_ed)
            pages_doc, sources = await asyncio.to_thread(
                reading_copy, ocr_root, doc, pages_doc, reviewed_only=req.reviewed_only
            )
        except (RepairConflict, OSError) as exc:
            raise HTTPException(409, "请先恢复导入时的 PDF 原件。") from exc
        if not sources and req.reviewed_only:
            raise HTTPException(409, "本书还没有可用的人工校订页。")
        if not sources or (
            scan
            and (
                focus not in sources
                or (req.ocr_revision is not None and sources[focus].revision != req.ocr_revision)
            )
        ):
            raise HTTPException(409, "本书 OCR 结果不可用或已变化，请刷新后再试。")
        signature = {
            "edition": active_ed,
            "sha": doc.sha256,
            "pages": [(n, m.revision) for n, m in sorted(sources.items())],
        }
        scope = "book:" + hashlib.sha256(json.dumps(signature).encode()).hexdigest()

    threads = store.get_threads(book_id)
    target_thread: QaThread | None = None
    if req.thread_id:
        for t in threads:
            if t.thread_id == req.thread_id:
                target_thread = t
                break
    if target_thread is None:
        now = utc_now_iso()
        title = req.question.strip()[:28] or "伴读问答"
        target_thread = QaThread(
            thread_id=req.thread_id or f"th-{uuid.uuid4().hex[:10]}",
            title=title,
            created_at=now,
            updated_at=now,
            messages=[],
            mode=req.mode,
        )
        threads.insert(0, target_thread)

    # A native-only request must not inherit summaries derived from scans.
    isolated = bool(sources or manifest.prelude_state.ocr_sources)
    structure_map = StructureMap(book_id=book_id) if isolated else store.get_structure_map(book_id)
    chapter_briefs = [] if isolated else store.get_chapter_briefs(book_id)
    glossary = [] if isolated else store.get_glossary(book_id)
    parallel_excerpt = (
        None
        if (isolated or req.include_ocr)
        else _build_parallel_excerpt(
            store,
            book_id,
            manifest,
            active_edition_id=active_ed,
            parallel_edition_id=req.parallel_edition_id,
            focus_page=focus,
            selection=req.selection,
        )
    )
    edition_contexts = (
        {}
        if (isolated or req.include_ocr)
        else _build_edition_contexts(
            store,
            book_id,
            manifest,
            active_edition_id=active_ed,
            active_pages_doc=pages_doc,
        )
    )

    all_highlights = store.get_highlights(book_id)
    edition_highlights = [
        h for h in all_highlights if _highlight_edition_id(h) == active_ed
    ]
    if sources:
        edition_highlights = [
            h
            for h in edition_highlights
            if h.ocr_revision is None
            or h.ocr_revision == scope
            or (h.page_num in sources and h.ocr_revision == sources[h.page_num].revision)
        ]

    assembled = assemble_qa_context(
        book_title=manifest.title,
        pages_doc=pages_doc,
        structure_map=structure_map,
        chapter_briefs=chapter_briefs,
        glossary=glossary,
        question=req.question,
        page_num=req.page_num,
        selection=req.selection,
        history=target_thread.messages,
        reading_mode=req.reading_mode,
        assets=None if sources else ReadonlyAssetsGateway(settings),
        ocr_revision=scope, book_ocr=req.include_ocr,
        active_edition_id=active_ed,
        parallel_excerpt=parallel_excerpt,
        highlights=edition_highlights,
    )
    label_source = "【OCR 转写】"
    if sources:
        used = {n: meta for n, meta in sources.items() if n in assembled.allowed_pages}
        assembled.manifest.ocr_sources = used
        details = "、".join(f"p.{n} {description(used[n])}" if n in used else f"p.{n} PDF 原生文字"
                            for n in sorted(assembled.allowed_pages))
        if req.include_ocr:
            label_source = "【材料摘录】"
            assembled.system_prompt += RULES
        elif sources[focus].quality == "reviewed":
            label_source = "【人工校订】"
            assembled.system_prompt = assembled.system_prompt.replace("【OCR 转写】", label_source).replace(
                "本页的机器转写", "读者对照原图校订的转写")
            assembled.messages[-1]["content"] = assembled.messages[-1]["content"].replace(
                "OCR 转写节选（未经校订）", "人工校订节选", 1)
        assembled.system_prompt += "\n本轮材料来源：" + details
        assembled.manifest.layers_summary.append(details)
        if req.include_ocr:
            assembled.manifest.layers_summary = [
                line.replace("焦点原文", "焦点材料") for line in assembled.manifest.layers_summary
                if not line.startswith("L1 ")
            ]


    cfg = RuntimeConfigStore(settings).load()
    # Respect explicit clients (including MCP). Use the resolved mode, not
    # just the dropdown: a question can specify a mode or continue a thread.
    mode = assembled.manifest.reading_mode
    choice = cfg.reading_models.get(mode) if mode and not (req.provider or req.model) else None
    provider = choice.provider if choice else req.provider
    model = choice.model if choice else req.model
    try:
        llm = resolve_provider(
            settings,
            role="qa",
            provider_override=provider,
            model_override=model,
            effort_override=req.effort,
            runtime_config=cfg,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    # An automatic mode change or another window may have selected a different
    # destination. No provider call or thread mutation until the reader agrees.
    if "expected_model" in req.model_fields_set and (
        req.expected_model is None or
        (req.expected_model.provider, req.expected_model.model) != (llm.provider_name, llm.model)
    ):
        raise HTTPException(409, detail={
            "code": "model_changed", "reading_mode": mode,
            "provider": llm.provider_name, "model": llm.model,
        })
    effective_effort = req.effort or cfg.qa_effort

    use_native_harness = req.mode == "agent" and bool(
        getattr(llm, "supports_native_harness", False)
    )

    async def sse_gen():
        # 1. 首帧推送上下文装配清单，透明化展示拼装详情
        yield (
            "event: context_manifest\n"
            f"data: {json.dumps({'thread_id': target_thread.thread_id, 'manifest': assembled.manifest.model_dump(mode='json')}, ensure_ascii=False)}\n\n"
        )

        label = mode_label(assembled.manifest.reading_mode or "close", assembled.manifest.previous_reading_mode)
        chunks: list[str] = []
        prefix = ""
        tool_traces: list[ToolTraceItem] = []
        traces_by_id: dict[str, ToolTraceItem] = {}
        thinking_tokens = 0
        thinking_seconds = 0.0
        final_usage_dict: dict | None = None
        new_session_id: str | None = None

        try:
            if req.mode == "agent" and not getattr(llm, "supports_native_harness", False):
                yield (
                    "event: status\n"
                    f"data: {json.dumps({'message': f'当前引擎（{llm.provider_name}）暂不支持原生 CLI 工具循环，已自动使用增强本地资产上下文作答。'}, ensure_ascii=False)}\n\n"
                )

            if use_native_harness:
                # Old CLI sessions may contain pre-migration filesystem hints.
                # Replay the sanitized history once instead of resuming those.
                last = target_thread.messages[-1] if target_thread.messages else None
                can_resume = (
                    not req.reset_native_session
                    and last is not None and last.mode == "agent"
                    and last.context_manifest is not None and last.context_manifest.reading_mode is not None
                    and bool(target_thread.native_session_id)
                    and target_thread.native_provider == llm.provider_name
                    and target_thread.native_model == llm.model
                )
                resume_id = target_thread.native_session_id if can_resume else None
                pack_dir = store.pack_dir(book_id)
                # Only the extracted text/TOC area is mounted as a CLI grant.
                # Prelude evidence is already in the sanitized context; its raw
                # glossary may contain private term-bank metadata.
                add_dirs = [pack_dir / "primary"] if cfg.allow_bookpack_tools else []
                if cfg.allow_bookpack_tools and active_ed != "primary":
                    ed_dir = store.edition_dir(book_id, active_ed)
                    if ed_dir.exists():
                        add_dirs.append(ed_dir)
                initial_prompt, turn_prompt = _build_harness_prompts(
                    book_title=manifest.title,
                    pages_doc=pages_doc,
                    assembled=assembled,
                    cfg=cfg,
                )
                stream_iter = llm.stream_harness(
                    initial_prompt=initial_prompt,
                    turn_prompt=turn_prompt,
                    fallback_system_prompt=assembled.system_prompt,
                    fallback_messages=assembled.messages,
                    resume_conversation_id=resume_id,
                    add_dirs=add_dirs,
                    temperature=0.2,
                )
            else:
                stream_iter = llm.stream_chat(
                    assembled.system_prompt, assembled.messages, temperature=0.2
                )

            if sources:
                stream_iter = ocr_stream(stream_iter, label_source)
            async for chunk in stream_iter:
                etype = getattr(chunk, "event_type", "delta")

                if etype == "session" and chunk.conversation_id:
                    new_session_id = chunk.conversation_id
                    yield (
                        "event: session\n"
                        f"data: {json.dumps({'thread_id': target_thread.thread_id, 'native_session_id': new_session_id, 'provider': llm.provider_name, 'model': llm.model}, ensure_ascii=False)}\n\n"
                    )
                elif etype == "status" and chunk.delta:
                    yield (
                        "event: status\n"
                        f"data: {json.dumps({'message': chunk.delta}, ensure_ascii=False)}\n\n"
                    )
                elif etype == "thinking":
                    if chunk.thinking_tokens > 0:
                        thinking_tokens += chunk.thinking_tokens
                    if chunk.duration_seconds:
                        thinking_seconds += chunk.duration_seconds
                    yield (
                        "event: thinking\n"
                        f"data: {json.dumps({'delta': chunk.delta, 'thinking_tokens': thinking_tokens, 'duration_seconds': chunk.duration_seconds}, ensure_ascii=False)}\n\n"
                    )
                elif etype == "tool_start":
                    tid = chunk.tool_id or f"tool-{len(tool_traces) + 1}"
                    args_str = (
                        json.dumps(chunk.tool_args, ensure_ascii=False)[:240]
                        if chunk.tool_args
                        else ""
                    )
                    item = ToolTraceItem(
                        tool_id=tid,
                        tool_name=chunk.tool_name or "tool",
                        args_preview=args_str,
                        status="running",
                    )
                    tool_traces.append(item)
                    traces_by_id[tid] = item
                    yield (
                        "event: tool_start\n"
                        f"data: {json.dumps(item.model_dump(mode='json'), ensure_ascii=False)}\n\n"
                    )
                elif etype == "tool_done":
                    tid = chunk.tool_id or f"tool-{len(tool_traces)}"
                    item = traces_by_id.get(tid)
                    if item is None:
                        item = ToolTraceItem(
                            tool_id=tid,
                            tool_name=chunk.tool_name or "tool",
                            args_preview=(
                                json.dumps(chunk.tool_args, ensure_ascii=False)[:240]
                                if chunk.tool_args
                                else ""
                            ),
                            status="done",
                        )
                        tool_traces.append(item)
                        traces_by_id[tid] = item
                    item.status = "done"
                    item.output_preview = (chunk.tool_output or "")[:500]
                    item.duration_seconds = chunk.duration_seconds
                    yield (
                        "event: tool_done\n"
                        f"data: {json.dumps(item.model_dump(mode='json'), ensure_ascii=False)}\n\n"
                    )
                elif chunk.delta and etype == "delta":
                    delta = chunk.delta
                    if not chunks:
                        # Some providers echo the mode, possibly across multiple
                        # chunks. Keep one authoritative label in stream and storage.
                        prefix = (prefix + delta).lstrip()
                        prefix = re.sub(r"^(?:【模式(?:切换)?[：:][^】]+】\s*)+", "", prefix)
                        partial = "【模式".startswith(prefix) or (
                            prefix.startswith("【模式") and "】" not in prefix and len(prefix) < 48
                        )
                        delta = "" if partial and not chunk.done else prefix
                        if delta:
                            yield "event: delta\ndata: " + json.dumps({"delta": label + "\n\n"}, ensure_ascii=False) + "\n\n"
                    if delta:
                        chunks.append(delta)
                        yield (
                            "event: delta\n"
                            f"data: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"
                        )

                if chunk.done:
                    if chunk.conversation_id and not new_session_id:
                        new_session_id = chunk.conversation_id
                    if chunk.thinking_tokens > thinking_tokens:
                        thinking_tokens = chunk.thinking_tokens
                    final_usage_dict = {
                        "input_tokens": chunk.usage.input_tokens,
                        "output_tokens": chunk.usage.output_tokens,
                        "total_tokens": chunk.usage.total_tokens,
                        "thinking_tokens": thinking_tokens or chunk.usage.thinking_tokens,
                        "cache_read_tokens": chunk.usage.cache_read_tokens,
                    }
        except Exception as exc:
            yield (
                "event: error\n"
                f"data: {json.dumps({'message': str(exc)}, ensure_ascii=False)}\n\n"
            )
            return

        raw_body = "".join(chunks).strip() or prefix.strip()
        cleaned_body = strip_protocol_tags(raw_body).strip() if raw_body else ""
        if cleaned_body:
            body = cleaned_body
        elif raw_body:
            body = "待核实，模型末轮仅返回了内部工具调用标记，未生成有效回答，请重试或切换模型。"
        else:
            body = "待核实，当前没有收到可用的回答。"
        raw_answer = f"{label}\n\n{body}"
        allowed_scope = (
            None
            if (use_native_harness and cfg.allow_bookpack_tools)
            else assembled.allowed_edition_pages
        )
        if scan and not req.include_ocr:
            verified_answer, citations = ocr_citations(raw_answer, pages_doc, focus)
            if active_ed != "primary":
                for ref in citations:
                    if not ref.edition_id:
                        ref.edition_id = active_ed
                        ref.edition_short_label = active_res.short_label
            allowed_pages_legacy: list[int] | None = sorted(assembled.allowed_pages)
            citation_ed_pages = (
                {active_ed: allowed_pages_legacy} if active_ed != "primary" else None
            )
        else:
            verified_answer, citations = verify_qa_citations(
                raw_answer,
                pages_doc,
                allowed_pages=allowed_scope,
                edition_contexts=edition_contexts or None,
                primary_edition_id=active_ed,
            )
            if allowed_scope is None:
                allowed_pages_legacy = None
                citation_ed_pages = None
            else:
                allowed_pages_legacy = sorted(
                    {pg for ed, pg in allowed_scope if ed == active_ed}
                )
                grouped: dict[str, list[int]] = {}
                for ed, pg in sorted(allowed_scope):
                    grouped.setdefault(ed, []).append(pg)
                citation_ed_pages = (
                    grouped if (active_ed != "primary" or len(grouped) > 1 or edition_contexts) else None
                )

        if sources:
            mark_refs(citations, assembled.manifest.ocr_sources, active_edition_id=active_ed)
        if active_ed != "primary":
            for ref in citations:
                if (ref.edition_id is None or ref.edition_id == active_ed) and not ref.edition_short_label:
                    ref.edition_id = active_ed
                    ref.edition_short_label = active_res.short_label
        now = utc_now_iso()
        user_msg = QaMessage(
            ocr_revision=scope,
            message_id=f"msg-{uuid.uuid4().hex[:10]}",
            role="user",
            content=req.question.strip(),
            created_at=now,
            selection=req.selection,
            mode=req.mode,
        )
        assistant_msg = QaMessage(
            message_id=f"msg-{uuid.uuid4().hex[:10]}",
            role="assistant",
            content=verified_answer,
            created_at=now,
            context_manifest=assembled.manifest,
            citations=citations,
            citation_pages=allowed_pages_legacy,
            citation_edition_pages=citation_ed_pages,
            provider=llm.provider_name,
            model=llm.model,
            effort=effective_effort,
            mode=req.mode,
            thinking_tokens=thinking_tokens,
            thinking_seconds=round(thinking_seconds, 2) if thinking_seconds > 0 else None,
            tool_traces=tool_traces,
            usage=final_usage_dict,
        )
        if not target_thread.messages and req.question.strip():
            target_thread.title = req.question.strip()[:28]
        target_thread.mode = req.mode
        if use_native_harness and new_session_id:
            target_thread.native_session_id = new_session_id
            target_thread.native_provider = llm.provider_name
            target_thread.native_model = llm.model
        target_thread.messages.extend([user_msg, assistant_msg])
        target_thread.updated_at = now
        store.save_threads(book_id, threads)

        yield (
            "event: citations_verified\n"
            f"data: {json.dumps({'content': verified_answer, 'citations': [c.model_dump(mode='json') for c in citations]}, ensure_ascii=False)}\n\n"
        )
        yield (
            "event: done\n"
            f"data: {json.dumps({'thread_id': target_thread.thread_id, 'native_session_id': target_thread.native_session_id, 'message': assistant_msg.model_dump(mode='json')}, ensure_ascii=False)}\n\n"
        )

    return StreamingResponse(sse_gen(), media_type="text/event-stream")


@router.get("/{book_id}/highlights", response_model=list[HighlightItem])
def list_highlights(
    book_id: str, store: PackStore = Depends(get_store)
) -> list[HighlightItem]:
    try:
        store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return store.get_highlights(book_id)


@router.post("/{book_id}/highlights", response_model=HighlightItem)
def add_highlight(
    book_id: str,
    req: CreateHighlightRequest,
    store: PackStore = Depends(get_store),
) -> HighlightItem:
    try:
        store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    resolved_edition_id: str | None = None
    doc_slot = req.doc_slot if req.doc_slot in ("primary", "companion") else "primary"
    req_ed = (req.edition_id or "").strip()
    if req_ed and req_ed != "primary":
        try:
            _, resolved_ed = store.resolve_edition(book_id, req_ed)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        resolved_edition_id = resolved_ed.edition_id
        if resolved_edition_id == "companion":
            doc_slot = "companion"
    elif doc_slot == "companion":
        resolved_edition_id = "companion"

    item = HighlightItem(
        study=req.study,
        ocr_revision=req.ocr_revision,
        highlight_id=f"hl-{uuid.uuid4().hex[:10]}",
        doc_slot=doc_slot,  # type: ignore[arg-type]
        edition_id=resolved_edition_id,
        block_id=(req.block_id or "").strip() or None,
        segment_id=(req.segment_id or "").strip() or None,
        page_num=req.page_num,
        text=req.text.strip(),
        rects=req.rects,
        note=req.note.strip(),
        color=req.color if req.color in ("gold", "vermilion", "slate") else "gold",  # type: ignore[arg-type]
        created_at=utc_now_iso(),
    )
    with _highlights_lock:
        items = store.get_highlights(book_id)
        items.append(item)
        store.save_highlights(book_id, items)
    return item


class ReviseNote(BaseModel):
    note: str
    previous: str
    color: Literal["gold", "vermilion", "slate"] | None = None
    kind: Literal["摘录", "疑问", "解释", "假说", "反例", "待核查", "译文"] | None = None
    locator: str | None = None


@router.patch("/{book_id}/highlights/{highlight_id}")
def revise_note(book_id: str, highlight_id: str, req: ReviseNote,
                store: PackStore = Depends(get_store)) -> HighlightItem:
    cleaned = req.note.strip()
    has_meta_update = req.color is not None or req.kind is not None or req.locator is not None
    with _highlights_lock:
        items = store.get_highlights(book_id)
        item = next((i for i in items if i.highlight_id == highlight_id), None)
        if not item:
            raise HTTPException(404, "笔记不存在。")
        if item.note != req.previous:
            raise HTTPException(409, "此条笔记已在另一处修改，请保留草稿并重新打开书目。")
        if not cleaned:
            if not item.text.strip() or (not has_meta_update and not item.note.strip()):
                raise HTTPException(422, "请输入笔记内容。")
        item.note = cleaned
        if req.color is not None:
            item.color = req.color
        if req.kind is not None or req.locator is not None:
            if item.study is None:
                item.study = StudyNote(
                    kind=req.kind or ("摘录" if not cleaned else "解释"),
                    locator=(req.locator or "").strip()[:160],
                )
            else:
                if req.kind is not None:
                    item.study.kind = req.kind
                if req.locator is not None:
                    item.study.locator = req.locator.strip()[:160]
        store.save_highlights(book_id, items)
        return item


@router.delete("/{book_id}/highlights/{highlight_id}")
def delete_highlight(
    book_id: str, highlight_id: str, store: PackStore = Depends(get_store)
) -> dict:
    with _highlights_lock:
        items = store.get_highlights(book_id)
        remaining = [h for h in items if h.highlight_id != highlight_id]
        if len(remaining) == len(items):
            raise HTTPException(status_code=404, detail="高亮不存在")
        store.save_highlights(book_id, remaining)
    return {"deleted": True, "highlight_id": highlight_id}
