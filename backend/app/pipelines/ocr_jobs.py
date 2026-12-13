"""One local worker per library. The durable cursor always points to unfinished work."""
from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.pipelines import page_ocr
from app.pipelines.ocr_archive import engine_slot, recognize_page
from app.pipelines.page_ocr import Engine, OcrError, read_cached
from app.pipelines.page_repair import RepairConflict, check_source
from app.storage.pack_store import PackStore, atomic_write_json


class Batch(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    book: str
    sha: str
    engine: Engine
    language: str
    pages: list[int]
    native: int
    state: Literal["running", "paused", "finished"] = "running"
    cursor: int = 0
    skipped: int = 0
    failed: dict[int, str] = Field(default_factory=dict)
    low: list[int] = Field(default_factory=list)
    error: str = ""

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

    def _path(self, book: str):
        return self.directory / (hashlib.sha256(book.encode()).hexdigest() + ".json")

    def _save(self, job: Batch):
        atomic_write_json(self._path(job.book), job)
        self.jobs[job.book] = job
        self.lock.notify_all()

    def start(self):
        for path in self.directory.glob("*.json"):
            try:
                if getattr(path.stat(), "st_flags", 0) & 0x40000000:
                    continue
                job = Batch.model_validate_json(path.read_bytes())
                if self._path(job.book) == path and 0 <= job.cursor <= len(job.pages):
                    self.jobs[job.book] = job
            except (ValueError, OSError):
                logging.warning("Skipping unreadable local OCR checkpoint")
        self.thread.start()

    def close(self):
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
        self.thread.join()

    def status(self, book: str):
        with self.lock:
            job = self.jobs.get(book)
            if not job:
                return None
            return {**job.summary(), "in_flight": self.active == book}

    def change(self, book: str, action: str, job_id: str | None,
               engine: Engine | None, language: str | None):
        manifest = self.store.get_manifest(book)
        doc = manifest.primary_doc
        if action != "pause":
            check_source(manifest)
        if action in ("start", "retry"):
            if not engine or not language or language not in page_ocr.engines(
                self.store.settings.tesseract_bin
            ).get(engine, []):
                raise OcrError("请先选择本机可用的引擎和语言。")
        with self.lock:
            old = self.jobs.get(book)
            if self.stopping or (old and old.id != job_id) or (not old and action != "start"):
                raise RepairConflict("任务状态已更新，请刷新。")
            if action in ("start", "retry"):
                if self.active == book or (old and old.state != "finished"):
                    raise RepairConflict("本书任务尚未结束。")
                pages = doc.textless_pages if doc.has_text_layer else list(range(1, doc.page_count+1))
                native = doc.page_count - len(pages)
                if action == "retry":
                    if not old or old.sha != doc.sha256:
                        raise RepairConflict("没有可重试的同版任务。")
                    pages = [p for p in pages if p in old.failed]
                if not pages:
                    raise RepairConflict("没有待处理的扫描页。")
                job = Batch(book=book, sha=doc.sha256, engine=engine, language=language,
                            pages=pages, native=native)
            else:
                if not old or old.state != ("running" if action == "pause" else "paused"):
                    raise RepairConflict("当前状态无法执行此操作。")
                job = old.model_copy(update={"state": "paused" if action == "pause" else "running",
                                              "error": ""})
            self._save(job)
            return self.status(book)

    def _run(self):
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.stopping or any(j.state == "running" for j in self.jobs.values()))
                if self.stopping:
                    return
                job = next(j for j in self.jobs.values() if j.state == "running")
                self.active = job.book
            cached = False
            try:
                cached = self._step(job)
            except Exception:
                # Disk errors must not cause a hot loop or destroy the last checkpoint.
                with self.lock:
                    current = self.jobs[job.book]
                    current.state = "paused"
                    current.error = "进度未能写入，请检查书库权限和剩余空间后继续。"
            finally:
                with self.lock:
                    self.active = None
                    # Yield after engine work, not an extra 36 seconds for 300 cached pages.
                    if not cached and not self.stopping:
                        self.lock.wait(timeout=.12)

    def _step(self, job: Batch) -> bool:
        error = fatal = ""
        cached = low = False
        page = job.pages[job.cursor] if job.cursor < len(job.pages) else 0
        try:
            manifest = self.store.get_manifest(job.book)
            doc = manifest.primary_doc
            if doc.sha256 != job.sha or not 1 <= page <= doc.page_count or (
                    doc.has_text_layer and page not in doc.textless_pages):
                raise RepairConflict("书包或页序已变化，请检查原件。")
            check_source(manifest)
            with engine_slot:
                with self.lock:
                    if self.stopping or self.jobs[job.book].state != "running":
                        return False
                record = read_cached(self.store.pack_dir(job.book), job.sha, page)
                cached = record is not None
                if not record:
                    record = recognize_page(self.store, manifest, page, job.engine, job.language, batch=True)
                low = record.quality == "low"
        except RepairConflict as exc:
            fatal = str(exc)
        except FileNotFoundError:
            fatal = "无法读取书包或原件，请先恢复文件。"
        except OcrError as exc:
            error = str(exc)
        except (ValueError, RuntimeError, OSError, KeyError, TypeError):
            error = "识别或保存失败，请检查文件及引擎。"
        with self.lock:
            current = self.jobs[job.book].model_copy(deep=True)
            if fatal:
                current.state, current.error = "paused", fatal
            else:
                if error:
                    current.failed[page] = error
                if low:
                    current.low.append(page)
                current.skipped += int(cached)
                current.cursor += 1
                if current.cursor == len(current.pages):
                    current.state = "finished"
            self._save(current)
        return cached
