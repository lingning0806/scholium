"""Serial library maintenance with book-level restart checkpoints."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.pipelines.page_repair import RepairConflict, check_source, inspect_pages, repair_pages
from app.pipelines.source_relink import SOURCE_ISSUES, Link, Search, apply_link, discover
from app.routers.books import get_store
from app.storage.health_journal import HealthJournal
from app.storage.pack_store import PackStore

router = APIRouter(prefix="/api/v1/library/health", tags=["library"])
log = logging.getLogger(__name__)
Action = Literal["scan", "repair", "recheck", "relink", "retry"]


SHANGHAI = timezone(timedelta(hours=8))
POLL_SECONDS = 15


def schedule_time() -> datetime:
    return datetime.now(SHANGHAI)


class Schedule(BaseModel):
    frequency: Literal["off", "daily", "weekly"] = "off"
    at: str = Field(default="09:00", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    weekday: int = Field(default=0, ge=0, le=6)

    def following(self, now: datetime) -> datetime | None:
        if self.frequency == "off":
            return None
        hour, minute = map(int, self.at.split(":"))
        candidate = now.astimezone(SHANGHAI).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if self.frequency == "weekly":
            candidate += timedelta(days=(self.weekday - candidate.weekday()) % 7)
        if candidate <= now:
            candidate += timedelta(days=7 if self.frequency == "weekly" else 1)
        return candidate


class Plan(Schedule):
    next_at: datetime | None = None


class Command(BaseModel):
    action: Literal["scan", "repair", "recheck", "relink", "retry", "pause", "resume"]
    run_id: str = ""
    alert_run_id: str = ""
    book_ids: list[str] = Field(default_factory=list)
    links: dict[str, Link] = Field(default_factory=dict)


class Row(BaseModel):
    book_id: str
    title: str
    issue: str = "pending"
    detail: str = ""
    eligible: bool = False
    state: Literal["queued", "working", "checked", "blocked", "failed", "repaired", "skipped"] = "queued"
    operation: Literal["scan", "repair", "relink"] = "scan"
    report: dict[str, int] | None = None
    batch_id: str = ""
    source_sha256: str = ""
    initial_issue: str = ""
    interrupted: bool = False
    link: Link | None = Field(default=None, exclude=True)

    def checkpoint(self) -> str:
        if self.link is None:
            return self.model_dump_json()
        # Keep the chosen target only while queued, never in the API or archives.
        return json.dumps({**self.model_dump(), "link": self.link.model_dump()})


class Snapshot(BaseModel):
    run_id: str = ""
    alert_run_id: str = ""
    action: Action = "scan"
    scheduled: bool = False
    running: bool = False
    paused: bool = False
    pause_requested: bool = False
    recoveries: int = 0
    started_at: str = ""
    updated_at: str = ""
    error: str = ""
    total: int = 0
    done: int = 0
    rows: list[Row] = Field(default_factory=list)


def _check(store: PackStore, row: Row) -> None:
    root = store.pack_dir(row.book_id)
    if root.is_symlink():
        raise RepairConflict("书包为符号链接，未读取")
    for path in (root, root / "manifest.json"):
        if getattr(path.stat(), "st_flags", 0) & 0x40000000:
            raise RepairConflict("书包尚未下载到本机")
    manifest = store.get_manifest(row.book_id)
    if manifest.book_id != row.book_id:
        raise RepairConflict("书包标识不匹配")
    if row.source_sha256 and row.source_sha256 != manifest.primary_doc.sha256:
        raise RepairConflict("该书包的原件记录已更换，请重新检查全库")
    row.source_sha256 = manifest.primary_doc.sha256
    row.title = manifest.title
    health = inspect_pages(store, manifest)
    row.issue = health.source_issue or health.status
    if not row.initial_issue:
        row.initial_issue = row.issue
    row.detail = health.source_error or health.detail
    row.eligible = health.can_repair and health.status in ("missing", "corrupt", "stale", "legacy")
    row.state = "checked" if health.can_repair else "blocked"


def _process(store: PackStore, row: Row) -> None:
    if not store.pack_dir(row.book_id).exists() and row.initial_issue:
        row.issue, row.state = "removed", "skipped"
        row.detail = "书包已移出书库"
        row.eligible = False
        return
    _check(store, row)
    if row.operation == "relink":
        if row.link is None:
            raise RepairConflict("请重新匹配原件")
        if row.issue not in SOURCE_ISSUES:
            row.detail = "原件已可用，未重复改写。" + row.detail
            return
        if row.issue == "unavailable":
            try:
                check_source(store.get_manifest(row.book_id))
            except (OSError, RepairConflict):
                pass
            else:
                row.detail = "原件可用，未改写路径。" + row.detail
                return
        try:
            apply_link(store, row.book_id, row.source_sha256, row.link)
        except (OSError, RepairConflict) as exc:
            row.state = "blocked"
            row.detail = str(exc) if isinstance(exc, RepairConflict) else "候选原件不可读或路径更新失败，请重新匹配"
            return
        _check(store, row)
        if row.issue in SOURCE_ISSUES:
            row.detail = "关联复查未通过。" + row.detail
        else:
            row.detail = "已重新关联原件。" + row.detail
        return
    if row.operation == "scan" or row.state == "blocked":
        return
    if not row.eligible:
        row.state = "skipped"
        if row.interrupted:
            row.detail = "中断后复查正常，未重复修复"
        return
    # Do not trigger downloads of auxiliary files on a synced volume.
    root = store.pack_dir(row.book_id)
    for name in ("primary/toc.json", "prelude/citations.json", "prelude/reading_map.md",
                 "prelude/context_memo.md", "prelude/chapter_briefs.json",
                 "prelude/glossary.json", "workspace/threads.json"):
        path = root / name
        if path.exists() and getattr(path.stat(), "st_flags", 0) & 0x40000000:
            raise RepairConflict("书包资料尚未下载，请先在本地保留副本")
    row.report = repair_pages(store, row.book_id)
    _check(store, row)
    if row.issue != "ok":
        raise RepairConflict("修复后复查未通过：" + row.detail)
    row.state = "repaired"
    row.detail = f"已修复 {row.report['pages']} 页，未核实引文 {row.report['unverified']} 条"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LibraryHealth:
    def __init__(self):
        self.lock = RLock()
        self.plan = Plan()
        self.schedule_error = ""
        self.snapshot = Snapshot()
        self.root = None
        self.stopping = False

    def _save(self, *, replace=False, pos=None, plan: Plan | None = None):
        snap = self.snapshot
        snap.updated_at = _now()
        HealthJournal(self.root).save(
            snap.model_dump_json(exclude={"rows"}),
            rows=[r.checkpoint() for r in snap.rows] if replace else None,
            item=(pos, snap.rows[pos].checkpoint()) if pos is not None else None,
            schedule=plan.model_dump_json() if plan else None,
        )

    def restore(self, store: PackStore) -> bool:
        """Return whether the application lifespan should restart a worker."""
        with self.lock:
            self.root = store.root
            self.stopping = False
            try:
                saved = HealthJournal(store.root).load()
                archive = HealthJournal(store.root).archive
                if not saved:
                    archive.setup(None)
                    self.plan = Plan.model_validate(archive.settings() or {})
                    self.snapshot = Snapshot()
                    return False
                meta, items = saved
                snap = Snapshot.model_validate({**json.loads(meta), "rows": [json.loads(x) for x in items]})
                selected = [r for r in snap.rows if r.batch_id == snap.run_id]
                pending = [r for r in selected if r.state in ("queued", "working")]
                if (not snap.run_id or len(selected) != snap.total or
                        snap.done + len(pending) != snap.total or
                        (snap.running and snap.paused) or
                        bool(pending) != (snap.running or snap.paused) or
                        any(r.operation in ("repair", "relink") and not r.source_sha256 for r in pending) or
                        len({r.book_id for r in snap.rows}) != len(snap.rows)):
                    raise ValueError("Inconsistent task counters")
                # Import the last completed pre-archive checkpoint once.
                archive.setup(json.loads(meta) if not snap.running and not snap.paused else None)
                self.plan = Plan.model_validate(archive.settings() or {})
                self.snapshot = snap
                if snap.running:
                    for row in pending:
                        row.interrupted |= row.state == "working"
                        row.state = "queued"
                    snap.recoveries += 1
                    snap.paused = bool(snap.pause_requested and pending)
                    snap.running = bool(pending and not snap.paused)
                    snap.pause_requested = False
                    self._save(replace=True)
                return snap.running
            except (OSError, sqlite3.Error, ValueError, TypeError):
                log.exception("Could not restore library maintenance")
                self.plan = Plan()
                self.snapshot = Snapshot(error="无法恢复任务记录，请检查书库目录或重新检查全库。")
                return False

    def read(self, store: PackStore) -> Snapshot:
        with self.lock:
            return self.snapshot.model_copy(deep=True) if self.root == store.root else Snapshot()

    def configure(self, store: PackStore, settings: Schedule) -> Plan:
        with self.lock:
            if self.stopping:
                raise HTTPException(409, "当前进程未接管书库维护")
            plan = Plan(**settings.model_dump(), next_at=settings.following(schedule_time()))
            HealthJournal(store.root).archive.configure(plan.model_dump_json())
            self.plan = plan
            self.schedule_error = ""
            return plan

    def run_due(self, store: PackStore):
        with self.lock:
            now = schedule_time()
            if (self.stopping or self.snapshot.running or self.snapshot.paused or
                    not self.plan.next_at or self.plan.next_at > now):
                return
            # Advance the deadline in the same SQLite commit as the new task.
            # Several missed intervals result in one read-only catch-up scan.
            plan = self.plan.model_copy(update={"next_at": self.plan.following(now)})
            started = self.start(store, Command(action="scan"), None, plan=plan)
            self.schedule_error = ""
        if started.running:
            self.run(store)

    async def scheduler(self, store: PackStore, stop: asyncio.Event):
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.run_due, store)
            except Exception:
                self.schedule_error = "定期检查启动失败，请检查书库权限或磁盘空间。"
                log.exception("Could not start scheduled library check")
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except asyncio.TimeoutError:
                pass

    def link_targets(self, store: PackStore, run_id: str, alert: str, ids: set[str]) -> dict[str, str]:
        with self.lock:
            snap = self.snapshot
            if (self.stopping or snap.running or snap.paused or not run_id or
                    snap.run_id != run_id or self.root != store.root):
                raise HTTPException(409, "书库任务已变化，请刷新后重新匹配")
            expected = {r.book_id: r.source_sha256 for r in snap.rows
                        if r.book_id in ids and r.issue in SOURCE_ISSUES and r.source_sha256}
            if alert:
                data = HealthJournal(store.root).archive.detail(alert)
                if not data:
                    raise HTTPException(404, "提醒不存在")
                expected = {bid: sha for bid, sha in expected.items()
                            if data["alert_status"].get(bid, {}).get("issue") in SOURCE_ISSUES}
            if not ids or ids != set(expected):
                raise HTTPException(409, "只能关联当前提醒或检查结果中原件异常的书目")
            return expected

    def start(self, store: PackStore, command: Command, tasks: BackgroundTasks | None,
              *, plan: Plan | None = None) -> Snapshot:
        with self.lock:
            previous = self.snapshot
            if command.action != "scan" and (
                self.root != store.root or not command.run_id or previous.run_id != command.run_id
            ):
                raise HTTPException(409, "检查结果已更新，请刷新后重试")
            if self.stopping:
                raise HTTPException(409, previous.error or "后端正在退出")
            if command.action == "pause":
                if not previous.running or previous.pause_requested:
                    raise HTTPException(409, "当前任务无法暂停")
                candidate = previous.model_copy(update={"pause_requested": True})
            elif command.action == "resume":
                if not previous.paused:
                    raise HTTPException(409, "当前没有已暂停的任务")
                candidate = previous.model_copy(update={"paused": False, "running": True, "error": ""})
            else:
                if previous.running or previous.paused:
                    raise HTTPException(409, "请先完成当前书库维护")
                if command.alert_run_id and command.action not in ("repair", "recheck", "relink"):
                    raise HTTPException(422, "提醒只能用于修复、关联原件或复查")
                if command.action == "recheck" and not command.alert_run_id:
                    raise HTTPException(422, "请指定待复查的提醒")
                if command.action == "scan":
                    rows = [Row(book_id=p.stem, title=p.stem)
                            for p in sorted(store.root.glob("*.bookpack")) if p.is_dir()]
                    selected = rows
                else:
                    rows = previous.model_copy(deep=True).rows
                    ids = set(command.book_ids)
                    if command.action == "relink":
                        expected = self.link_targets(store, command.run_id, command.alert_run_id, ids)
                        if set(command.links) != ids or not all(
                            link.valid(store.root, command.run_id, command.alert_run_id, bid, expected[bid])
                            for bid, link in command.links.items()
                        ):
                            raise HTTPException(409, "匹配结果已失效，请重新匹配")
                        selected = [r for r in rows if r.book_id in ids]
                    elif command.alert_run_id:
                        alert = HealthJournal(store.root).archive.detail(command.alert_run_id)
                        if not alert:
                            raise HTTPException(404, "提醒不存在")
                        active = {bid for bid, state in alert["alert_status"].items()
                                  if state["status"] not in ("removed", "resolved")}
                        targets = ids & active
                        selected = [r for r in rows if r.book_id in targets and (
                            command.action == "recheck" or r.eligible or
                            (r.state == "failed" and r.issue in ("missing", "corrupt", "stale", "legacy"))
                        )]
                    elif command.action == "retry":
                        selected = [r for r in rows if r.state == "failed" and (not ids or r.book_id in ids)]
                    else:
                        selected = [r for r in rows if r.eligible and r.book_id in ids]
                    if not selected or ids - {r.book_id for r in selected}:
                        raise HTTPException(409, "所选书目不符合当前操作条件")
                batch_id = uuid4().hex
                for row in selected:
                    if command.action == "relink":
                        row.operation = "relink"
                        row.link = command.links[row.book_id]
                    elif command.action == "repair":
                        row.operation = "repair"
                    elif command.action == "recheck":
                        row.operation = "scan"
                    row.batch_id = batch_id
                    row.interrupted = False
                    row.state = "queued"
                    row.eligible = False
                    row.report = None
                candidate = Snapshot(run_id=batch_id, action=command.action, rows=rows,
                                     alert_run_id=command.alert_run_id, scheduled=plan is not None,
                                     running=bool(selected), total=len(selected), started_at=_now())
            self.root = store.root
            self.snapshot = candidate
            try:
                self._save(replace=command.action not in ("pause", "resume"), plan=plan)
            except (OSError, sqlite3.Error, ValueError) as exc:
                self.snapshot = previous
                raise HTTPException(503, "任务状态保存失败，请检查磁盘空间和书库权限") from exc
            if plan:
                self.plan = plan
            if tasks is not None and candidate.running and command.action != "pause":
                tasks.add_task(self.run, store)
            return candidate.model_copy(deep=True)

    def run(self, store: PackStore):
        try:
            self._work(store)
        except Exception:
            log.exception("Maintenance stopped before a checkpoint could be saved")
            with self.lock:
                snap = self.snapshot
                snap.running = False
                snap.paused = True
                snap.pause_requested = False
                snap.error = "进度保存失败，请检查磁盘和权限后继续。"

    def _work(self, store: PackStore):
        for pos, row in enumerate(self.snapshot.rows):
            if row.state not in ("queued", "working") or row.batch_id != self.snapshot.run_id:
                continue
            with self.lock:
                snap = self.snapshot
                if snap.pause_requested:
                    snap.running = snap.pause_requested = False
                    snap.paused = True
                    self._save()
                    return
                if self.stopping:
                    return  # durable running state is resumed on the next startup
                row.state = "working"
                self._save(pos=pos)
                result = row.model_copy()
            try:
                _process(store, result)
            except Exception as exc:
                result.state = "failed"
                result.eligible = False
                if result.issue == "pending":
                    result.issue = "unavailable"
                if isinstance(exc, RepairConflict):
                    result.detail = str(exc)
                elif isinstance(exc, OSError):
                    result.detail = "读取或写入失败，请检查本地文件、权限和磁盘空间"
                elif isinstance(exc, ValueError):
                    result.detail = "书包格式或 PDF 校验失败"
                else:
                    log.exception("Library maintenance failure for %s", row.book_id)
                    result.detail = "处理失败，详见本地日志"
            with self.lock:
                snap = self.snapshot
                if result.operation == "relink":
                    result.link = None
                    if result.state == "failed":
                        result.state = "blocked"
                snap.rows[pos] = result
                snap.done += 1
                if snap.done == snap.total:
                    snap.running = snap.pause_requested = False
                try:
                    self._save(pos=pos)
                except Exception:
                    snap.rows[pos] = row
                    snap.done -= 1
                    raise


@router.get("", response_model=Snapshot)
def status(request: Request, store: PackStore = Depends(get_store)):
    return request.app.state.library_health.read(store)


@router.post("", response_model=Snapshot, status_code=202)
def start(command: Command, request: Request, tasks: BackgroundTasks,
          store: PackStore = Depends(get_store)):
    return request.app.state.library_health.start(store, command, tasks)


def _csv_cell(value):
    if isinstance(value, str) and (value.startswith(("\t", "\n", "\r")) or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


@router.post("/relink/preview")
def preview(query: Search, request: Request, store: PackStore = Depends(get_store)):
    queue = request.app.state.library_health
    expected = queue.link_targets(store, query.run_id, query.alert_run_id, set(query.book_ids))
    try:
        return discover(store, query, expected)
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(422, "无法匹配，请检查书包和本地 PDF 或目录绝对路径") from exc


@router.get("/report")
def report(request: Request, run_id: str, format: Literal["csv", "json"] = "csv",
           store: PackStore = Depends(get_store)) -> Response:
    snap = request.app.state.library_health.read(store)
    if not snap.run_id or run_id != snap.run_id:
        raise HTTPException(409, "报告已更新，请刷新任务状态")
    return _report(snap, format)


def _report(snap: Snapshot, format: str) -> Response:
    headers = {"Content-Disposition": f'attachment; filename="scholium-health-{snap.run_id}.{format}"',
               "Cache-Control": "no-store"}
    if format == "json":
        data = snap.model_dump(mode="json", exclude={"rows": {"__all__": {"source_sha256"}}})
        data["exported_at"] = _now()
        return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                        headers=headers)
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["批次", "更新时间 UTC", "任务状态", "本批次选中", "书包编号", "书名",
                     "最初检查结果", "当前结果", "操作", "处理状态", "说明", "修复页数", "导读引文", "问答引文", "未核实"])
    states = {"queued": "排队中", "working": "处理中", "checked": "已检查", "blocked": "暂不可修复",
              "failed": "失败", "repaired": "已修复", "skipped": "已跳过"}
    issues = {"removed": "已移出", "ok": "正常", "missing": "文本缺失", "corrupt": "文本损坏", "stale": "文本过期",
              "legacy": "旧版未标记", "pdf_missing": "原件缺失", "pdf_changed": "原件不符",
              "unavailable": "不可读取", "pending": "待检查"}
    phase = ("暂停中" if snap.pause_requested else "已暂停" if snap.paused
             else "运行中" if snap.running else "完成")
    for row in snap.rows:
        stats = row.report or {}
        writer.writerow(map(_csv_cell, [
            snap.run_id, snap.updated_at, phase, "是" if row.batch_id == snap.run_id else "否",
            row.book_id, row.title, issues.get(row.initial_issue, "未检查"), issues.get(row.issue, row.issue),
            {"scan": "检查", "repair": "修复", "relink": "重新关联"}[row.operation], states[row.state], row.detail,
            *[stats.get(key, "") for key in ("pages", "prelude", "qa", "unverified")],
        ]))
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv", headers=headers)


@router.get("/history")
def history(request: Request, offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=100),
            store: PackStore = Depends(get_store)):
    queue = request.app.state.library_health
    result = HealthJournal(store.root).archive.dashboard(offset, limit)
    return {**result, "plan": queue.plan, "schedule_error": queue.schedule_error}


@router.get("/history/{run_id}")
def history_detail(run_id: str, store: PackStore = Depends(get_store)):
    data = HealthJournal(store.root).archive.detail(run_id)
    if not data:
        raise HTTPException(404, "档案不存在")
    return data


@router.get("/history/{run_id}/report")
def history_report(run_id: str, format: Literal["csv", "json"] = "csv",
                   store: PackStore = Depends(get_store)):
    return _report(Snapshot.model_validate(history_detail(run_id, store)), format)


@router.put("/schedule")
def schedule(settings: Schedule, request: Request, store: PackStore = Depends(get_store)):
    return request.app.state.library_health.configure(store, settings)


@router.post("/history/{run_id}/acknowledge")
def acknowledge(run_id: str, request: Request, store: PackStore = Depends(get_store)):
    if request.app.state.library_health.stopping:
        raise HTTPException(409, "当前进程未接管书库维护")
    if not HealthJournal(store.root).archive.acknowledge(run_id):
        raise HTTPException(404, "未找到这条提醒")
    return {"read": True}
