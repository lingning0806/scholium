"""Read-only PDF discovery and exact, per-manifest path replacement."""
from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import stat
from pathlib import Path

from pydantic import BaseModel, Field

from app.storage.local_files import is_placeholder
from app.ingest.pdf_extractor import compute_sha256
from app.pipelines.page_repair import RepairConflict, check_source
from app.schemas.bookpack import BookManifest
from app.storage.pack_store import PackStore, atomic_write_json

log = logging.getLogger(__name__)
_KEY = secrets.token_bytes(32)
SOURCE_ISSUES = {"pdf_missing", "pdf_changed", "unavailable"}


class Search(BaseModel):
    run_id: str
    alert_run_id: str = ""
    book_ids: list[str] = Field(min_length=1)
    paths: list[str] = Field(min_length=1)
    recursive: bool = False


class Link(BaseModel):
    previous: str
    path: str
    token: str

    def signature(self, root: Path, run: str, alert: str, bid: str, sha: str) -> str:
        message = json.dumps([str(root), run, alert, bid, sha, self.previous, self.path])
        return hmac.digest(_KEY, message.encode(), "sha256").hex()

    def valid(self, root: Path, run: str, alert: str, bid: str, sha: str) -> bool:
        return hmac.compare_digest(self.token.encode(), self.signature(root, run, alert, bid, sha).encode())


def _local(path: Path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or is_placeholder(info):
        raise RepairConflict("已跳过符号链接或云端占位文件")
    return info


def _pdf_digest(path: Path) -> str:
    before = _local(path)
    if not stat.S_ISREG(before.st_mode) or path.suffix.lower() not in {".pdf", ".epub", ".md", ".markdown"}:
        raise RepairConflict("候选原件必须是本地 PDF、EPUB 或 Markdown 文件")
    digest = compute_sha256(path)
    after = _local(path)
    if not os.path.samestat(before, after) or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise RepairConflict("核验期间文件发生变化，请重新匹配")
    return digest


def _manifest(store: PackStore, bid: str, sha: str) -> BookManifest:
    root = store.pack_dir(bid)
    _local(root)
    _local(root / "manifest.json")
    book = store.get_manifest(bid)
    if book.book_id != bid or not sha or book.primary_doc.sha256 != sha:
        raise RepairConflict("书包原件记录已变化，请重新检查书库")
    return book


def discover(store: PackStore, query: Search, expected: dict[str, str]) -> dict:
    targets = [_manifest(store, bid, sha) for bid, sha in expected.items()]
    sizes = {m.primary_doc.file_size_bytes for m in targets}
    wanted = set(expected.values())
    matches: dict[str, list[str]] = {}
    names = set()
    visited = set()
    count = skipped = hashed = 0
    stack = []
    for value in query.paths:
        path = Path(value.strip()).expanduser()
        if not path.is_absolute() or path.parent == path:
            raise ValueError("请指定本地 PDF 或具体目录的绝对路径")
        # Resolve parent aliases (e.g. /var -> /private/var) without following
        # a symlink in the actual candidate or selected directory.
        path = path.parent.resolve() / path.name
        if path.name in ("", ".", ".."):
            raise ValueError("请指定具体目录")
        stack.append((path, True))
    while stack:
        path, explicit = stack.pop()
        if path in visited:
            continue
        visited.add(path)
        try:
            info = _local(path)
            if stat.S_ISDIR(info.st_mode):
                if path.name.endswith(".bookpack") or not (explicit or query.recursive):
                    continue
                with os.scandir(path) as entries:
                    for entry in entries:
                        if not entry.name.startswith(".") and (
                            entry.name.lower().endswith((".pdf", ".epub", ".md", ".markdown")) or
                            (query.recursive and entry.is_dir(follow_symlinks=False))
                        ):
                            stack.append((Path(entry.path), False))
                continue
            if not stat.S_ISREG(info.st_mode) or path.suffix.lower() not in {".pdf", ".epub", ".md", ".markdown"}:
                continue
            count += 1
            if info.st_size not in sizes and 0 not in sizes:
                names.add(path.name.casefold())
                continue
            digest = _pdf_digest(path)
            names.add(path.name.casefold())
            hashed += 1
            if digest in wanted:
                matches.setdefault(digest, []).append(str(path))
        except (OSError, RepairConflict):
            skipped += 1

    results = []
    for book in targets:
        source = book.primary_doc
        options = []
        for candidate in sorted(matches.get(source.sha256, [])):
            link = Link(previous=source.abs_path, path=candidate, token="")
            link.token = link.signature(store.root, query.run_id, query.alert_run_id,
                                        book.book_id, source.sha256)
            options.append(link)
        results.append({"book_id": book.book_id, "title": book.title, "previous": source.abs_path,
                        "options": options, "same_name": Path(source.abs_path).name.casefold() in names})
    return {"results": results, "scanned": count, "hashed": hashed, "skipped": skipped}


def apply_link(store: PackStore, bid: str, sha: str, link: Link):
    book = _manifest(store, bid, sha)
    if book.primary_doc.abs_path == link.path:
        check_source(book, fresh=True)
        return
    if book.primary_doc.abs_path != link.previous:
        raise RepairConflict("原件路径已变化，请重新匹配")
    candidate = Path(link.path)
    if _pdf_digest(candidate) != sha:
        raise RepairConflict("候选 PDF 指纹不匹配，已拦截错版，请重新匹配")
    update_source_path(store, book, candidate)


def update_source_path(store: PackStore, book: BookManifest, candidate: Path) -> BookManifest:
    """Change only the path after the caller has verified the PDF fingerprint."""
    bid, sha = book.book_id, book.primary_doc.sha256
    _local(store.pack_dir(bid))
    _local(store.pack_dir(bid) / "manifest.json")
    # Re-read the raw record so old and extension fields survive unchanged.
    path = store.pack_dir(bid) / "manifest.json"
    raw = json.loads(path.read_bytes())
    current = BookManifest.model_validate(raw)
    if current.book_id != bid or current.primary_doc != book.primary_doc:
        raise RepairConflict("书包原件记录已变化，请重新匹配")
    raw["primary_doc"]["abs_path"] = str(candidate)
    atomic_write_json(path, raw)
    # The catalog is derived data. Updating a pointer must not traverse
    # other packs or require access to their reading-state files.
    try:
        _local(store.index_path)
        catalog = json.loads(store.index_path.read_bytes())
        for entry in catalog:
            local_ext = ".md" if book.primary_doc.source_type == "markdown" else (".epub" if book.primary_doc.source_type == "epub" else ".pdf")
            if entry["book_id"] == bid:
                entry.update(source_abs_path=str(candidate), source_exists=True,
                             local_copy=candidate == store.local_source(sha, local_ext))
                atomic_write_json(store.index_path, catalog)
                break
    except FileNotFoundError:
        # A restored bookpack may be the first book in a fresh library.
        # list_books reads manifests directly; the next index rebuild includes it.
        pass
    except (OSError, RepairConflict, ValueError, TypeError, KeyError):
        log.warning("Could not refresh the optional catalog entry for %s", bid)
    current.primary_doc.abs_path = str(candidate)
    return current
