"""One durable batch per library. Commit a row and its progress in one transaction."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from app.storage.health_archive import Archive, archive, initialize


@contextmanager
def maintenance_owner(root: Path):
    """Only one local server may resume jobs. The OS releases this lock on exit."""
    try:
        handle = (root / ".library-health.lock").open("a+b")
    except OSError:
        yield False
        return
    with handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


class HealthJournal:
    def __init__(self, root: Path):
        self.path = root / "library_health.sqlite3"

    @property
    def archive(self) -> Archive:
        self._require_local()
        return Archive(self.path)

    def _require_local(self):
        if self.path.exists() and getattr(self.path.stat(), "st_flags", 0) & 0x40000000:
            raise OSError("Maintenance journal is offline")

    def load(self) -> tuple[str, list[str]] | None:
        if not self.path.exists():
            return None
        self._require_local()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='batch'").fetchone():
                return None
            record = db.execute("SELECT data FROM batch WHERE id=1").fetchone()
            if not record:
                return None
            if record[0] is None:
                raise ValueError("Invalid maintenance journal")
            return record[0], [r[0] for r in db.execute("SELECT data FROM items ORDER BY pos")]

    def save(self, metadata: str, *, rows: list[str] | None = None,
             item: tuple[int, str] | None = None, schedule: str | None = None) -> None:
        self._require_local()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if rows is not None:
                initialize(db)
                db.execute("CREATE TABLE IF NOT EXISTS batch(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS items(pos INTEGER PRIMARY KEY, data TEXT NOT NULL)")
                db.execute("DELETE FROM items")
                db.executemany("INSERT INTO items VALUES (?,?)", enumerate(rows))
            if item is not None:
                pos, data = item
                if db.execute("UPDATE items SET data=? WHERE pos=?", (data, pos)).rowcount != 1:
                    raise ValueError("Missing maintenance row")
            db.execute("INSERT OR REPLACE INTO batch VALUES (1,?)", (metadata,))
            if schedule is not None:
                db.execute("INSERT OR REPLACE INTO schedule VALUES(1,?)", (schedule,))
            archive(db, json.loads(metadata))
