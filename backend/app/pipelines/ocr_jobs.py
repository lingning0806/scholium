"""One local worker per library. The durable cursor always points to unfinished work."""
from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.pipelines import page_ocr
from app.pipelines.ocr_archive import engine_slot, publish_batch_record, recognize_page
from app.pipelines.page_ocr import (
    Engine,
    OcrError,
    cached_page_numbers,
    read_cached,
    recognize_batch_vision,
)
from app.pipelines.page_repair import RepairConflict, check_source
from app.storage.pack_store import PackStore, atomic_write_json


def _job_key(book: str, edition_id: str = "primary") -> str:
    return book if not edition_id or edition_id == "primary" else f"{book}::{edition_id}"


class Batch(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    book: str
    edition_id: str = "primary"
    sha: str
    engine: Engine
    language: str
    pages: list[int]
    native: int
    start_page: int | None = None
    end_page: int | None = None
    auto_align: bool = False
    override_text_layer: bool = False
    state: Literal["running", "paused", "finished"] = "running"
    cursor: int = 0
    skipped: int = 0
    failed: dict[int, str] = Field(default_factory=dict)
    low: list[int] = Field(default_factory=list)
    error: str = ""
    align_status: Literal["idle", "running", "done", "error"] = "idle"
    align_error: str = ""
    align_summary: dict | None = None

    @property
    def key(self) -> str:
        return _job_key(self.book, self.edition_id)

    def summary(self):
        return {**self.model_dump(exclude={"pages", "sha"}), "total": len(self.pages),
                "next_page": self.pages[self.cursor] if self.cursor < len(self.pages) else None}


class OcrJobs:
    def __init__(self, store: PackStore):
        self.store = store
        self.directory = store.root / ".ocr-jobs"
        self.jobs: dict[str, Batch] = {}
        self.lock = threading.Condition()
        self.stopping = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="book-ocr")
        self.active: str | None = None
        self._deleting: set[str] = set()

    def _path(self, job_key: str):
        return self.directory / (hashlib.sha256(job_key.encode()).hexdigest() + ".json")

    def _save(self, job: Batch):
        atomic_write_json(self._path(job.key), job)
        self.jobs[job.key] = job
        self.lock.notify_all()

    def start(self):
        for path in self.directory.glob("*.json"):
            try:
                if getattr(path.stat(), "st_flags", 0) & 0x40000000:
                    continue
                job = Batch.model_validate_json(path.read_bytes())
                if self._path(job.key) == path and 0 <= job.cursor <= len(job.pages):
                    self.jobs[job.key] = job
            except (ValueError, OSError):
                logging.warning("Skipping unreadable local OCR checkpoint")
        self.thread.start()

    def close(self):
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
        self.thread.join()

    def assert_not_active(self, book: str, edition_id: str = "primary") -> None:
        key = _job_key(book, edition_id)
        with self.lock:
            job = self.jobs.get(key)
            if self.active == key or key in self._deleting or (job and job.state == "running"):
                raise RepairConflict("该版本正在执行后台识别，请先暂停任务后再操作。")

    def begin_delete(self, book: str, edition_id: str = "primary") -> None:
        key = _job_key(book, edition_id)
        with self.lock:
            job = self.jobs.get(key)
            if self.active == key or key in self._deleting or (job and job.state == "running"):
                raise RepairConflict("该版本正在执行后台识别，请先暂停任务后再操作。")
            self._deleting.add(key)

    def end_delete(self, book: str, edition_id: str = "primary", *, deleted: bool = False) -> None:
        key = _job_key(book, edition_id)
        with self.lock:
            self._deleting.discard(key)
            if deleted:
                self.jobs.pop(key, None)
                try:
                    self._path(key).unlink(missing_ok=True)
                except OSError:
                    pass
            self.lock.notify_all()

    def clear_edition(self, book: str, edition_id: str = "primary") -> None:
        self.end_delete(book, edition_id, deleted=True)

    def status(self, book: str, edition_id: str = "primary"):
        key = _job_key(book, edition_id)
        with self.lock:
            job = self.jobs.get(key)
            if not job:
                return None
            return {**job.summary(), "in_flight": self.active == key}

    def change(
        self,
        book: str,
        action: str,
        job_id: str | None,
        engine: Engine | None,
        language: str | None,
        *,
        edition_id: str = "primary",
        start_page: int | None = None,
        end_page: int | None = None,
        auto_align: bool = False,
        override_text_layer: bool = False,
    ):
        prelim_key = _job_key(book, edition_id or "primary")
        with self.lock:
            if self.stopping or prelim_key in self._deleting:
                raise RepairConflict("该版本正在删除或服务停止中，请稍后再试。")
            manifest, resolved = self.store.resolve_edition(book, edition_id)
            target_eid = resolved.edition_id
            doc = resolved.doc
            if doc.source_type != "pdf":
                raise OcrError("仅 PDF 版本支持本地 OCR 识别。")
            if action != "pause":
                check_source(manifest, edition_id=target_eid)
            if action in ("start", "retry"):
                if not engine or not language or language not in page_ocr.engines(
                    self.store.settings.tesseract_bin
                ).get(engine, []):
                    raise OcrError("请先选择本机可用的引擎和语言。")
            key = _job_key(book, target_eid)
            old = self.jobs.get(key)
            if (
                self.stopping
                or key in self._deleting
                or (
                    old
                    and old.id != job_id
                    and not (action == "start" and old.state == "finished" and job_id is None and target_eid != "primary")
                )
                or (not old and action != "start")
            ):
                raise RepairConflict("任务状态已更新，请刷新。")
            if action in ("start", "retry"):
                if self.active == key or (old and old.state != "finished"):
                    raise RepairConflict("本书任务尚未结束。")
                eff_override = old.override_text_layer if (action == "retry" and old) else override_text_layer
                all_scan_pages = (
                    list(range(1, doc.page_count + 1))
                    if (eff_override or not doc.has_text_layer)
                    else doc.textless_pages
                )
                native = doc.page_count - len(all_scan_pages)
                eff_start = old.start_page if (action == "retry" and old) else start_page
                eff_end = old.end_page if (action == "retry" and old) else end_page
                eff_auto = old.auto_align if (action == "retry" and old) else auto_align
                pages = list(all_scan_pages)
                if eff_start is not None or eff_end is not None:
                    lo = eff_start if eff_start is not None else 1
                    hi = eff_end if eff_end is not None else doc.page_count
                    if not (1 <= lo <= hi <= doc.page_count):
                        raise OcrError("请填写有效的起止页码区间。")
                    pages = [p for p in pages if lo <= p <= hi]
                    eff_start, eff_end = lo, hi
                if action == "retry":
                    if not old or old.sha != doc.sha256:
                        raise RepairConflict("没有可重试的同版任务。")
                    pages = [p for p in pages if p in old.failed]
                if not pages:
                    raise RepairConflict("没有待处理的扫描页。")
                job = Batch(
                    book=book,
                    edition_id=target_eid,
                    sha=doc.sha256,
                    engine=engine,
                    language=language,
                    pages=pages,
                    native=native,
                    start_page=eff_start,
                    end_page=eff_end,
                    auto_align=eff_auto and target_eid != "primary",
                    override_text_layer=eff_override,
                )
            else:
                if not old or old.state != ("running" if action == "pause" else "paused"):
                    raise RepairConflict("当前状态无法执行此操作。")
                job = old.model_copy(
                    update={
                        "state": "paused" if action == "pause" else "running",
                        "error": "",
                    }
                )
            self._save(job)
            return self.status(book, target_eid)

    def _run(self):
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.stopping or any(j.state == "running" for j in self.jobs.values()))
                if self.stopping:
                    return
                job = next(j for j in self.jobs.values() if j.state == "running")
                self.active = job.key
            cached = False
            try:
                cached = self._step(job)
            except Exception:
                # Disk errors must not cause a hot loop or destroy the last checkpoint.
                with self.lock:
                    current = self.jobs.get(job.key)
                    if current is not None:
                        current.state = "paused"
                        current.error = "进度未能写入，请检查书库权限和剩余空间后继续。"
            finally:
                with self.lock:
                    self.active = None
                    # Yield after engine work, not an extra 36 seconds for 300 cached pages.
                    if not cached and not self.stopping:
                        self.lock.wait(timeout=.12)

    def _step(self, job: Batch) -> bool:
        key = job.key
        error = fatal = ""
        cached = low = False
        outcomes: list[tuple[int, bool, bool, str]] = []
        run_auto_align = False

        if job.cursor >= len(job.pages):
            with self.lock:
                existing = self.jobs.get(key)
                if existing is None or existing.id != job.id or key in self._deleting:
                    return True
                current = existing.model_copy(deep=True)
                current.cursor = len(current.pages)
                if self.stopping or current.state != "running":
                    return True
                if current.edition_id != "primary" and current.auto_align and current.align_status != "done":
                    current.align_status = "running"
                    current.align_error = ""
                    current.align_summary = None
                    run_auto_align = True
                else:
                    current.state = "finished"
                self._save(current)
            if run_auto_align:
                self._execute_auto_align(job)
            return True

        page = job.pages[job.cursor]

        try:
            manifest, resolved = self.store.resolve_edition(job.book, job.edition_id)
            doc = resolved.doc
            ocr_root = self.store.ocr_root(job.book, job.edition_id)
            if (
                doc.sha256 != job.sha
                or not 1 <= page <= doc.page_count
                or (
                    not job.override_text_layer
                    and doc.has_text_layer
                    and page not in doc.textless_pages
                )
            ):
                raise RepairConflict("书包或页序已变化，请检查原件。")
            pdf = check_source(manifest, edition_id=job.edition_id)
            with engine_slot:
                with self.lock:
                    cur = self.jobs.get(key)
                    if self.stopping or key in self._deleting or not cur or cur.id != job.id or cur.state != "running":
                        return False

                use_vision_batch = (
                    job.engine == "vision"
                    and page_ocr.recognize is page_ocr._DEFAULT_RECOGNIZE
                )
                first_rec = read_cached(ocr_root, job.sha, page)
                if first_rec is not None and (not job.override_text_layer or first_rec.override_native):
                    cached = True
                    low = first_rec.quality == "low"
                    outcomes.append((page, True, low, ""))
                elif use_vision_batch:
                    chunk_pages: list[int] = []
                    for pg in job.pages[job.cursor : job.cursor + 8]:
                        ex_rec = read_cached(ocr_root, job.sha, pg)
                        if ex_rec is not None and (not job.override_text_layer or ex_rec.override_native):
                            break
                        chunk_pages.append(pg)
                    batch_res = recognize_batch_vision(pdf, chunk_pages, batch_size=8)
                    for pg in chunk_pages:
                        item = batch_res.get(pg)
                        if isinstance(item, OcrError):
                            outcomes.append((pg, False, False, str(item)))
                        elif item:
                            try:
                                pub_kwargs = {"pdf": pdf}
                                if job.override_text_layer:
                                    pub_kwargs["override_native"] = True
                                rec = publish_batch_record(
                                    self.store,
                                    manifest,
                                    job.edition_id,
                                    pg,
                                    job.engine,
                                    job.language,
                                    item,
                                    **pub_kwargs,
                                )
                                outcomes.append((pg, False, rec.quality == "low", ""))
                            except RepairConflict as exc:
                                fatal = str(exc)
                                break
                            except OcrError as exc:
                                outcomes.append((pg, False, False, str(exc)))
                            except (ValueError, RuntimeError, OSError, KeyError, TypeError):
                                outcomes.append((pg, False, False, "识别或保存失败，请检查文件及引擎。"))
                        else:
                            outcomes.append((pg, False, False, "本页未识别到文字，请核对原图和识别语言。"))
                else:
                    rec = recognize_page(
                        self.store,
                        manifest,
                        page,
                        job.engine,
                        job.language,
                        batch=True,
                        override_native=job.override_text_layer,
                        edition_id=job.edition_id,
                    )
                    outcomes.append((page, False, rec.quality == "low", ""))
        except RepairConflict as exc:
            fatal = str(exc)
        except FileNotFoundError:
            fatal = "无法读取书包或原件，请先恢复文件。"
        except OcrError as exc:
            error = str(exc)
            outcomes.append((page, False, False, error))
        except (ValueError, RuntimeError, OSError, KeyError, TypeError):
            error = "识别或保存失败，请检查文件及引擎。"
            outcomes.append((page, False, False, error))

        with self.lock:
            existing = self.jobs.get(key)
            if existing is None or existing.id != job.id or key in self._deleting:
                return cached
            current = existing.model_copy(deep=True)
            for pg, was_cached, was_low, pg_err in outcomes:
                if pg_err:
                    current.failed[pg] = pg_err
                elif pg in current.failed:
                    current.failed.pop(pg, None)
                if was_low and pg not in current.low:
                    current.low.append(pg)
                current.skipped += int(was_cached)
                current.cursor += 1
            if current.cursor > len(current.pages):
                current.cursor = len(current.pages)
            if fatal:
                current.state, current.error = "paused", fatal
            elif current.cursor >= len(current.pages):
                current.cursor = len(current.pages)
                if current.edition_id != "primary" and current.auto_align:
                    if current.state == "running" and not self.stopping:
                        current.align_status = "running"
                        current.align_error = ""
                        current.align_summary = None
                        run_auto_align = True
                else:
                    current.state = "finished"
            self._save(current)

        if run_auto_align:
            self._execute_auto_align(job)
        elif cached > 0:
            try:
                from app.pipelines.content_refresh import refresh_after_ocr_change

                refresh_after_ocr_change(
                    self.store,
                    job.book,
                    job.edition_id,
                    auto_local_realign=False,
                )
            except Exception:
                pass

        return cached

    def _execute_auto_align(self, job: Batch) -> None:
        key = job.key
        align_status: Literal["idle", "running", "done", "error"] = "error"
        align_error = ""
        align_summary: dict | None = None
        try:
            _, resolved = self.store.resolve_edition(job.book, job.edition_id)
            ocr_pages = cached_page_numbers(
                self.store.ocr_root(job.book, job.edition_id),
                resolved.doc.sha256,
                resolved.doc.page_count,
            )
            if not ocr_pages:
                align_error = "没有可用于对齐的有效 OCR 页面。"
            else:
                from app.routers.editions import run_edition_align_pipeline

                res = run_edition_align_pipeline(
                    self.store,
                    job.book,
                    job.edition_id,
                    force_rebuild_segments=True,
                )
                if res.strategy == "scan_only_pending_ocr" or res.status == "none":
                    align_error = "已识别页未提取到足够正文段落，暂无法自动对齐。"
                else:
                    align_status = "done"
                    align_summary = {
                        "strategy": res.strategy,
                        **res.stats.model_dump(mode="json"),
                    }
        except Exception as exc:
            align_error = str(exc) or "OCR 后自动对齐失败。"

        with self.lock:
            existing = self.jobs.get(key)
            if existing is not None and existing.id == job.id and key not in self._deleting:
                done = existing.model_copy(deep=True)
                done.align_status = align_status
                done.align_error = align_error
                done.align_summary = align_summary
                # Preserve pause if requested while alignment was running.
                if existing.state == "running":
                    done.state = "finished"
                self._save(done)
