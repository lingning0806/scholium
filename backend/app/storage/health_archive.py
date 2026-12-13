"""Historical snapshots and notifications share the checkpoint transaction."""
from __future__ import annotations

import json
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path


def _update_alerts(db, event_id, meta, rows, changed):
    """Only a completed check can close an incident. Closed incidents stay closed."""
    selected = [r for r in rows if r["batch_id"] == meta["run_id"]]
    db.executemany("INSERT INTO alert_items(event_id,book_id,status,data) VALUES(?,?, 'open','{}')",
                   ((event_id, book_id) for book_id in changed))
    active = {r[0] for r in db.execute(
        "SELECT DISTINCT book_id FROM alert_items WHERE status NOT IN ('resolved','removed')")}
    updates = []
    for row in selected:
        book_id = row["book_id"]
        if book_id not in active:
            continue
        active.remove(book_id)
        if row["issue"] == "removed":
            status = "removed"
        elif row["state"] in ("blocked", "failed"):
            status = row["state"]
        else:
            status = "resolved" if row["issue"] == "ok" else "open"
        info = {"issue": row["issue"], "detail": row["detail"], "checked_at": meta["updated_at"],
                "last_run_id": meta["run_id"], "report": row.get("report")}
        updates.append((status, json.dumps(info, ensure_ascii=False), book_id))
    if meta["action"] == "scan":
        for book_id in active:
            updates.append(("removed", json.dumps({"detail": "书包已移出书库", "issue": "removed",
                            "checked_at": meta["updated_at"], "last_run_id": meta["run_id"]}), book_id))
    db.executemany("""UPDATE alert_items SET status=?, data=? WHERE book_id=?
                      AND status NOT IN ('resolved','removed')""", updates)


def initialize(db: sqlite3.Connection):
    db.execute("""CREATE TABLE IF NOT EXISTS history(
        id INTEGER PRIMARY KEY, run_id TEXT UNIQUE NOT NULL, action TEXT NOT NULL,
        summary TEXT NOT NULL, snapshot BLOB NOT NULL, notice TEXT, seen INTEGER DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS history_action ON history(action, id)")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='alert_items'").fetchone():
        db.execute("""CREATE TABLE alert_items(event_id INTEGER NOT NULL, book_id TEXT NOT NULL,
                   status TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(event_id,book_id))""")
        db.execute("""CREATE INDEX open_alerts ON alert_items(book_id,event_id)
                   WHERE status NOT IN ('resolved','removed')""")
        # Replay old snapshots once, in commit order, without changing their contents.
        for event_id, payload, notice in db.execute("SELECT id,snapshot,notice FROM history ORDER BY id"):
            data = _decode(payload)
            _update_alerts(db, event_id, data, data["rows"], json.loads(notice or "[]"))
    db.execute("CREATE TABLE IF NOT EXISTS schedule(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")


def _issues(rows):
    return {row["book_id"]: "failed" if row["state"] == "failed" else row["issue"]
            for row in rows}


def _decode(blob):
    return json.loads(zlib.decompress(blob))


def archive(db: sqlite3.Connection, meta: dict):
    if not meta["run_id"] or meta["running"] or meta["paused"] or meta["done"] != meta["total"]:
        return
    if db.execute("SELECT 1 FROM history WHERE run_id=?", (meta["run_id"],)).fetchone():
        return
    rows = [json.loads(r[0]) for r in db.execute("SELECT data FROM items ORDER BY pos")]
    for row in rows:
        row.pop("source_sha256", None)
        row.pop("link", None)
    previous = db.execute("SELECT snapshot FROM history ORDER BY id DESC LIMIT 1").fetchone()
    before = _issues(_decode(previous[0])["rows"]) if previous else {}
    current = _issues(rows)
    selected = [r for r in rows if r["batch_id"] == meta["run_id"]]
    # A single-book repair can resolve a case between two library snapshots.
    outstanding = {r[0] for r in db.execute(
        "SELECT DISTINCT book_id FROM alert_items WHERE status NOT IN ('resolved','removed')")}
    changed = [bid for row in selected if (bid := row["book_id"])
               and current[bid] not in ("ok", "removed")
               and (bid not in outstanding or current[bid] != before.get(bid))]
    summary = {
        **meta, "books": len(rows), "healthy": sum(v == "ok" for v in current.values()),
        "failed": sum(r["state"] == "failed" for r in selected),
        "repaired": sum(r["state"] == "repaired" for r in selected),
        "blocked": sum(r["state"] == "blocked" for r in selected),
        "linked": sum(r["operation"] == "relink" and r["state"] == "checked" for r in selected),
        "alerts": len(changed),
    }
    if meta["action"] == "scan":
        prior = db.execute("SELECT snapshot FROM history WHERE action='scan' ORDER BY id DESC LIMIT 1").fetchone()
        if prior:
            base = _decode(prior[0])
            old = _issues(base["rows"])
            common = old.keys() & current.keys()
            summary["comparison"] = {
                "baseline": base["run_id"],
                "added": len(current.keys() - old.keys()), "removed": len(old.keys() - current.keys()),
                "new_issues": sum(old[k] == "ok" and current[k] != "ok" for k in common),
                "resolved": sum(old[k] != "ok" and current[k] == "ok" for k in common),
                "changed": sum(old[k] != current[k] and "ok" not in (old[k], current[k]) for k in common),
            }
    payload = json.dumps({**meta, "rows": rows}, ensure_ascii=False).encode()
    cursor = db.execute("INSERT INTO history(run_id,action,summary,snapshot,notice) VALUES(?,?,?,?,?)",
               (meta["run_id"], meta["action"], json.dumps(summary), zlib.compress(payload),
                json.dumps(changed) if changed else None))
    _update_alerts(db, cursor.lastrowid, meta, rows, changed)


class Archive:
    def __init__(self, path: Path):
        self.path = path

    def setup(self, completed: dict | None):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            initialize(db)
            if completed:
                archive(db, completed)

    def configure(self, settings: str):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO schedule VALUES(1,?)", (settings,))

    def settings(self):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT data FROM schedule WHERE id=1").fetchone()
            return json.loads(row[0]) if row else None

    def dashboard(self, offset: int, limit: int):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            count, unread = db.execute(
                "SELECT count(*),count(CASE WHEN notice IS NOT NULL AND seen=0 THEN 1 END) FROM history"
            ).fetchone()
            history = [dict(json.loads(row), unread=bool(unseen)) for row, unseen in db.execute(
                "SELECT summary,notice IS NOT NULL AND seen=0 FROM history ORDER BY id DESC LIMIT ? OFFSET ?",
                (limit, offset))]
            scans = [json.loads(r[0]) for r in db.execute(
                "SELECT summary FROM history WHERE action='scan' ORDER BY id DESC LIMIT 8")]
            notices = [json.loads(r[0]) for r in db.execute(
                "SELECT summary FROM history WHERE notice IS NOT NULL AND seen=0 ORDER BY id DESC LIMIT ? OFFSET ?",
                (limit, offset))]
            # A book can appear in several alerts as its failure changes.
            # Show it only in its newest outstanding batch in the work list.
            pending = db.execute("""
                WITH latest AS (
                    SELECT book_id, max(event_id) AS event_id FROM alert_items
                    WHERE status NOT IN ('resolved','removed') GROUP BY book_id
                )
                SELECT history.summary, count(*) FROM latest JOIN history ON history.id=latest.event_id
                GROUP BY history.id ORDER BY history.id DESC
            """).fetchall()
            return {"total": count, "unread": unread, "history": history,
                    "pending_books": sum(n for _, n in pending), "pending_total": len(pending),
                    "pending": [dict(json.loads(s), outstanding=n) for s,n in pending[offset:offset + limit]],
                    "scans": scans, "notices": notices}

    def detail(self, run_id: str):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            row = db.execute("SELECT snapshot,notice,seen,id FROM history WHERE run_id=?", (run_id,)).fetchone()
            if row:
                items = db.execute("""
                    SELECT a.book_id, a.status, a.data, NOT EXISTS(
                        SELECT 1 FROM alert_items b WHERE b.book_id=a.book_id AND b.event_id>a.event_id
                    ) FROM alert_items a WHERE event_id=?
                """, (row[3],))
                statuses = {bid: {**json.loads(data), "status": state, "latest": bool(latest)}
                            for bid, state, data, latest in items}
                return {**_decode(row[0]), "alert_ids": json.loads(row[1] or "[]"),
                        "alert_status": statuses,
                        "unread": bool(row[1] and not row[2])}

    def resolve_book(self, book_id: str, checked_at: str, report: dict):
        """A verified reader-side repair closes cases without editing a past batch."""
        data = json.dumps({"issue": "ok", "detail": "单书修复后复查正常",
                           "checked_at": checked_at, "last_run_id": None, "report": report})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""UPDATE alert_items SET status='resolved',data=?
                          WHERE book_id=? AND status NOT IN ('resolved','removed')""",
                       (data, book_id))

    def acknowledge(self, run_id: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db, db:
            return bool(db.execute("UPDATE history SET seen=1 WHERE run_id=? AND notice IS NOT NULL",
                                   (run_id,)).rowcount)
