import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings
from app.pipelines import ocr_refine, page_ocr
from app.pipelines.page_ocr import Engine, OcrError, PageOcr, read_cached
from app.pipelines.page_repair import RepairConflict, check_source
from app.pipelines.content_refresh import refresh_after_ocr_change
from app.pipelines.ocr_archive import archive_candidate, engine_slot, recognize_page, revise, versions
from app.pipelines.ocr_jobs import OcrJobs
from app.storage.pack_store import PackStore

router = APIRouter(prefix="/api/v1", tags=["local-ocr"])



class RequestOcr(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: Engine
    language: str = Field(min_length=1, max_length=90)
    force: bool = False
    override_native: bool = False


@router.get("/system/ocr")
def capabilities(settings: Settings = Depends(get_settings)):
    return page_ocr.engines(settings.tesseract_bin)


@router.get("/system/ocr/refiners")
def refiner_capabilities(settings: Settings = Depends(get_settings)):
    return {"refiners": ocr_refine.list_refiners(settings)}


def _target(store: PackStore, book_id: str, page_num: int, edition: str = "primary"):
    try:
        manifest, resolved = store.resolve_edition(book_id, edition)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "未找到书包或版本") from exc
    if not 1 <= page_num <= resolved.doc.page_count:
        raise HTTPException(404, "页码越界")
    return manifest, resolved.doc, store.ocr_root(book_id, resolved.edition_id), resolved.edition_id


@router.get("/books/{book_id}/ocr/{page_num}", response_model=PageOcr | None)
def cached(
    book_id: str,
    page_num: int,
    edition: str = Query(default="primary"),
    settings: Settings = Depends(get_settings),
):
    _, doc, root, _ = _target(PackStore(settings), book_id, page_num, edition)
    return page_ocr.read_cached(root, doc.sha256, page_num)


@router.post("/books/{book_id}/ocr/{page_num}", response_model=PageOcr)
def run(
    book_id: str,
    page_num: int,
    req: RequestOcr,
    edition: str = Query(default="primary"),
    settings: Settings = Depends(get_settings),
):
    store = PackStore(settings)
    manifest, _, _, eid = _target(store, book_id, page_num, edition)
    if not engine_slot.acquire(blocking=False):
        raise HTTPException(409, "另有页面正在识别，请稍后再试。")
    try:
        updated = recognize_page(
            store,
            manifest,
            page_num,
            req.engine,
            req.language,
            force=req.force,
            override_native=req.override_native,
            edition_id=eid,
        )
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except OcrError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        raise HTTPException(422, "页面识别或保存失败，已有结果未替换。") from exc
    finally:
        engine_slot.release()
    if req.override_native:
        try:
            refresh_after_ocr_change(store, book_id, eid, auto_local_realign=False)
        except Exception:
            logging.getLogger(__name__).exception(
                "双层 PDF OCR 覆盖后派生刷新失败: book=%s edition=%s page=%s",
                book_id,
                eid,
                page_num,
            )
    return updated


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected: str
    lines: list[str] | None = None
    version: str | None = None


@router.get("/books/{book_id}/ocr/{page_num}/versions")
def history(
    book_id: str,
    page_num: int,
    edition: str = Query(default="primary"),
    settings: Settings = Depends(get_settings),
):
    _, doc, root, _ = _target(PackStore(settings), book_id, page_num, edition)
    rows = versions(root, doc.sha256, page_num)
    return [{"key": key, "record": record} for key, record in sorted(
        rows.items(), key=lambda pair: pair[1].created_at, reverse=True
    )]


@router.post("/books/{book_id}/ocr/{page_num}/versions", response_model=PageOcr)
def choose(
    book_id: str,
    page_num: int,
    req: RevisionRequest,
    edition: str = Query(default="primary"),
    settings: Settings = Depends(get_settings),
):
    manifest, doc, root, eid = _target(PackStore(settings), book_id, page_num, edition)
    if bool(req.version) == bool(req.lines):
        raise HTTPException(422, "请提交校订或选择版本。")
    try:
        check_source(manifest, edition_id=eid)
        updated = revise(root, doc.sha256, page_num, req.expected, req.lines, req.version)
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except OcrError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(409, "无法读写版本，请检查原件和书包权限。") from exc
    try:
        refresh_after_ocr_change(PackStore(settings), book_id, eid, auto_local_realign=True)
    except Exception:
        logging.getLogger(__name__).exception(
            "OCR 校订后派生刷新失败: book=%s edition=%s page=%s", book_id, eid, page_num
        )
    return updated


class RefineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected: str = ""
    line_indices: list[int] | None = None
    region_bbox: tuple[float, float, float, float] | None = None
    mode: Literal["auto", "line", "block"] = "auto"
    refiner: str | None = None


@router.post("/books/{book_id}/ocr/{page_num}/refine")
def refine(
    book_id: str,
    page_num: int,
    req: RefineRequest,
    edition: str = Query(default="primary"),
    settings: Settings = Depends(get_settings),
):
    store = PackStore(settings)
    manifest, doc, root, eid = _target(store, book_id, page_num, edition)
    if bool(req.line_indices) == bool(req.region_bbox):
        raise HTTPException(422, "请指定行号列表或手动区域框（二者择一）。")
    if not engine_slot.acquire(blocking=False):
        raise HTTPException(409, "另有页面正在识别，请稍后再试。")
    try:
        pdf = check_source(manifest, edition_id=eid)
        refiner = ocr_refine.get_refiner(settings, req.refiner)
        prev = read_cached(root, doc.sha256, page_num)

        def check_current():
            _, latest_res = store.resolve_edition(book_id, eid)
            if latest_res.doc != doc or check_source(store.get_manifest(book_id), edition_id=eid) != pdf:
                raise RepairConflict("原件已变化，请重新打开后再精读。")
            if req.expected:
                latest = read_cached(root, latest_res.doc.sha256, page_num)
                if not latest or latest.revision != req.expected:
                    raise RepairConflict("本页版本已变化，请刷新后重新核对。")

        if req.region_bbox is not None:
            check_current()
            output = ocr_refine.refine_page_region(pdf, page_num, req.region_bbox, refiner)
            check_current()
            return output
        if not prev:
            raise OcrError("请先对当前页运行第一阶段本地识别。")
        if prev.revision != req.expected:
            raise RepairConflict("本页版本已变化，请刷新后重新核对。")
        candidate, result = ocr_refine.refine_page_lines(
            pdf, prev, req.line_indices or [], refiner, mode=req.mode,
        )
        check_current()
        if candidate is not None:
            key, stored = archive_candidate(
                root, doc.sha256, page_num, req.expected, candidate,
            )
            result.candidate_key = key
            result.record = stored
        return result
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except OcrError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        raise HTTPException(422, "裁片精读或存档失败，已有结果未替换。") from exc
    finally:
        engine_slot.release()


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "pause", "resume", "retry"]
    job_id: str | None = None
    engine: Engine | None = None
    language: str | None = None
    edition_id: str = "primary"
    start_page: int | None = Field(default=None, ge=1)
    end_page: int | None = Field(default=None, ge=1)
    auto_align: bool = False
    override_text_layer: bool = False


def get_jobs(request: Request) -> OcrJobs:
    jobs = getattr(request.app.state, "ocr_jobs", None)
    if not jobs:
        raise HTTPException(409, "当前服务没有书库维护权限，请使用主服务。")
    return jobs


@router.get("/books/{book_id}/ocr-job")
def status(
    book_id: str,
    edition: str = Query(default="primary"),
    jobs: OcrJobs = Depends(get_jobs),
):
    return jobs.status(book_id, edition)


@router.post("/books/{book_id}/ocr-job")
def change(book_id: str, req: BatchRequest, jobs: OcrJobs = Depends(get_jobs)):
    try:
        return jobs.change(
            book_id,
            req.action,
            req.job_id,
            req.engine,
            req.language,
            edition_id=req.edition_id,
            start_page=req.start_page,
            end_page=req.end_page,
            auto_align=req.auto_align,
            override_text_layer=req.override_text_layer,
        )
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except OcrError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "无法读写当前书包或任务。") from exc
