from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.ingest.chunker import build_chapter_chunks
from app.llm.router import resolve_provider
from app.pipelines.ocr_book import reading_copy
from app.pipelines.page_repair import RepairConflict, check_source
from app.pipelines.citation_index import CitationIndex
from app.pipelines.prelude_pipeline import PreludeProgressEvent, run_prelude_pipeline
from app.schemas.prelude import PreludeBundle
from app.storage.pack_store import PackStore

router = APIRouter(prefix="/api/v1/books", tags=["prelude"])


@dataclass
class _PreludeJob:
    task: asyncio.Task
    events: list[PreludeProgressEvent] = field(default_factory=list)
    subscribers: list[asyncio.Queue] = field(default_factory=list)
    finished: bool = False
    pause_requested: bool = False
    immediate_stop: bool = False

    def publish(self, event: PreludeProgressEvent):
        self.events.append(event)
        for queue in self.subscribers:
            queue.put_nowait(event)


_PRELUDE_JOBS: dict[str, _PreludeJob] = {}


def is_running(book_id: str) -> bool:
    job = _PRELUDE_JOBS.get(book_id)
    return job is not None and not job.task.done()


def visible_status(book_id: str, status: str) -> str:
    if status == "running" and not is_running(book_id):
        return "paused"
    return status


class PauseRequest(BaseModel):
    immediate: bool = False


@router.post("/{book_id}/prelude/pause")
async def pause_prelude(book_id: str, req: PauseRequest):
    job = _PRELUDE_JOBS.get(book_id)
    if not job or job.task.done():
        raise HTTPException(409, "当前没有正在生成的导读")
    job.pause_requested = True
    if req.immediate:
        job.immediate_stop = True
        job.task.cancel()
        try:
            await job.task
        except asyncio.CancelledError:
            pass
    else:
        last = job.events[-1] if job.events else PreludeProgressEvent("", "", 0)
        job.publish(PreludeProgressEvent("pausing", "本批完成后将暂停（当前已落盘章节将保留）…",
                                        last.progress, last.completed_chapters, last.total_chapters))
    return {"stage": "paused" if req.immediate else "pausing"}


def get_store(settings: Settings = Depends(get_settings)) -> PackStore:
    return PackStore(settings)


class GeneratePreludeRequest(BaseModel):
    profile: Literal["auto", "article", "monograph"] | None = None
    provider: str | None = None
    model: str | None = None
    chapter_node_ids: list[str] | None = None
    force: bool = False
    include_ocr: bool = False
    reviewed_only: bool = False


@router.get("/{book_id}/prelude", response_model=PreludeBundle)
def get_prelude(book_id: str, store: PackStore = Depends(get_store)) -> PreludeBundle:
    try:
        bundle = store.get_prelude_bundle(book_id)
        bundle.status = visible_status(book_id, bundle.status)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if bundle.citations or bundle.reading_map_md or bundle.context_memo_md or bundle.chapter_briefs:
        try:
            return CitationIndex(store, book_id).prelude(bundle)
        except (OSError, ValueError):
            # Missing extraction data must not prevent reading the source.
            pass
    return bundle


@router.post("/{book_id}/prelude/generate")
async def generate_prelude(
    book_id: str,
    req: GeneratePreludeRequest,
    settings: Settings = Depends(get_settings),
    store: PackStore = Depends(get_store),
) -> dict:
    try:
        manifest = store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    state = manifest.prelude_state
    if visible_status(book_id, state.status) == "paused" and not req.force:
        if req.chapter_node_ids is None:
            req.chapter_node_ids = state.selected_node_ids or None
        if req.profile is None:
            req.profile = state.profile_used

    if not manifest.primary_doc.has_text_layer and not req.include_ocr:
        raise HTTPException(409, "扫描件没有可用于导读的原文，请在精读台按页识别。")

    if is_running(book_id):
        return {"started": False, "already_running": True, "book_id": book_id}

    if (
        not req.chapter_node_ids
        and not req.force
        and manifest.prelude_state.status == "ready"
        and req.profile is None
    ):
        return {"started": False, "already_ready": True, "book_id": book_id}

    snapshot = None
    if req.include_ocr:
        def prepare():
            check_source(manifest)
            return reading_copy(store.pack_dir(book_id), manifest.primary_doc, store.get_pages(book_id),
                                reviewed_only=req.reviewed_only)
        try:
            snapshot = await asyncio.to_thread(prepare)
        except (ValueError, OSError, RepairConflict) as exc:
            raise HTTPException(409, "请先确认原件和逐页文本可用。") from exc
        if not snapshot[1] and req.reviewed_only:
            raise HTTPException(409, "暂时没有人工校订页，请先逐行校订或取消该限制。")
        if not snapshot[1]:
            raise HTTPException(409, "没有可用的 OCR 页，请先识别或校订低置信度页面。")

    # Resolve before starting a background job or changing an existing prelude.
    try:
        if req.chapter_node_ids:
            build_chapter_chunks(store.get_toc(book_id), snapshot[0] if snapshot else store.get_pages(book_id),
                                 selected_node_ids=req.chapter_node_ids)
        provider = resolve_provider(settings, "prelude", req.provider, req.model)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc

    if is_running(book_id):
        return {"started": False, "already_running": True, "book_id": book_id}
    async def on_progress(ev: PreludeProgressEvent) -> None:
        job.publish(ev)
        if ev.stage in ("map", "reduce", "verify"):
            await asyncio.sleep(0)
            if job.pause_requested:
                raise asyncio.CancelledError

    async def runner() -> None:
        try:
            await run_prelude_pipeline(
                book_id=book_id,
                settings=settings,
                store=store,
                profile_override=req.profile,
                provider=provider,
                force=req.force,
                chapter_node_ids=req.chapter_node_ids,
                on_progress=on_progress,
                snapshot=snapshot,
            )
        finally:
            job.finished = True
            for q in list(job.subscribers):
                await q.put(None)

    job = _PreludeJob(task=asyncio.create_task(runner()))
    _PRELUDE_JOBS[book_id] = job
    await asyncio.sleep(0)  # Enter the runner before accepting cancellation.
    return {"started": True, "book_id": book_id}


@router.get("/{book_id}/prelude/stream")
async def stream_prelude_progress(
    book_id: str,
    store: PackStore = Depends(get_store),
) -> StreamingResponse:
    try:
        manifest = store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    async def event_generator():
        job = _PRELUDE_JOBS.get(book_id)
        if job is None or (job.task.done() and manifest.prelude_state.status == "running"):
            manifest.prelude_state.status = visible_status(book_id, manifest.prelude_state.status)
            payload = {
                "stage": "done" if manifest.prelude_state.status == "ready" else manifest.prelude_state.status,
                "message": "导读已就绪"
                if manifest.prelude_state.status == "ready"
                else "导读已暂停" if manifest.prelude_state.status == "paused"
                else (manifest.prelude_state.error_message or "尚未启动导读生成"),
                "progress": 1.0 if manifest.prelude_state.status == "ready" else 0.0,
                "completed_chapters": manifest.prelude_state.completed_batches,
                "total_chapters": manifest.prelude_state.total_batches,
            }
            yield f"event: progress\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            return

        queue: asyncio.Queue = asyncio.Queue()
        for past in list(job.events):
            await queue.put(past)
        if job.finished:
            await queue.put(None)
        else:
            job.subscribers.append(queue)

        try:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                payload = {
                    "stage": ev.stage,
                    "message": ev.message,
                    "progress": ev.progress,
                    "completed_chapters": ev.completed_chapters,
                    "total_chapters": ev.total_chapters,
                }
                yield f"event: progress\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        finally:
            if queue in job.subscribers:
                job.subscribers.remove(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
