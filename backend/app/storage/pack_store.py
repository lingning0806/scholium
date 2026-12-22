from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import time
import zipfile
import zlib
from collections import OrderedDict
from threading import Lock
from pathlib import PureWindowsPath
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from app.storage.local_files import is_placeholder
from app.config import Settings
from app.schemas.alignment import AlignmentFile
from app.storage.page_integrity import payload_digest, validate_pages
from app.schemas.bookpack import (
    BookManifest,
    DocSlotInfo,
    EditionEntry,
    HighlightItem,
    InlineNoteItem,
    LibraryBookItem,
    PagesDocument,
    ReadingState,
    StructureMap,
    TocDocument,
)
from app.schemas.segments import SegmentsDocument
from app.schemas.prelude import (
    ChapterBrief,
    CitationEntry,
    GlossaryEntry,
    PreludeBundle,
)
from app.schemas.qa import QaThread

ModelT = TypeVar("ModelT", bound=BaseModel)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slugify_title(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", text.strip().lower()).strip("-")
    if not cleaned:
        cleaned = "book"
    return cleaned[:max_len].strip("-") or "book"


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        # Windows readers and virus scanners can briefly hold a non-sharing
        # handle. Never unlink the previous revision to work around a lock.
        for delay in (.02, .05, .10, .20, None):
            try:
                os.replace(tmp_name, target)
                break
            except PermissionError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def atomic_write_json(target: Path, data: object) -> None:
    if isinstance(data, BaseModel):
        payload = data.model_dump(mode="json")
    elif isinstance(data, list):
        payload = [
            item.model_dump(mode="json") if isinstance(item, BaseModel) else item
            for item in data
        ]
    else:
        payload = data
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    atomic_write_text(target, text)


ZIP_LIMIT = 200 * 1024 * 1024
# Serialize publication of both PDF imports and restored packs in the desktop server.
IMPORT_LOCK = Lock()


_EDITION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_RESERVED_EDITION_IDS = {"primary", "companion", "con", "prn", "aux", "nul"}
_LANG_SHORT_LABELS = {
    "zh": "中",
    "en": "EN",
    "de": "DE",
    "fr": "FR",
    "ja": "JA",
    "la": "LA",
    "el": "EL",
}


def validate_book_id(book_id: str) -> None:
    if not re.fullmatch(r"[\w-][\w.-]*", book_id) or ".." in book_id:
        raise ValueError("非法书包 ID")


class EditionNotFound(FileNotFoundError):
    """Raised when a requested edition or companion slot is absent."""


class InvalidEditionId(ValueError):
    """Raised when an edition identifier violates validation rules."""


def validate_edition_id(edition_id: str) -> None:
    if (
        not _EDITION_ID_RE.fullmatch(edition_id)
        or edition_id in _RESERVED_EDITION_IDS
        or ".." in edition_id
        or PureWindowsPath(edition_id).is_reserved()
    ):
        raise InvalidEditionId("非法版本 ID")


def default_short_label(language: str) -> str:
    code = (language or "").strip().lower().split("-")[0].split("_")[0]
    if code in _LANG_SHORT_LABELS:
        return _LANG_SHORT_LABELS[code]
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", language or "").upper()
    return cleaned[:4] or "ED"


@dataclass(frozen=True)
class ResolvedEdition:
    edition_id: str
    is_primary: bool
    is_companion: bool
    doc: DocSlotInfo
    label: str
    short_label: str
    storage_dir: Path
    entry: EditionEntry | None = None


def _is_prelude_markdown(rel_parts: tuple[str, ...] | list[str]) -> bool:
    """Only prelude/*.md generated summaries are allowed inside a bookpack; external .md drafts are sources."""
    return len(rel_parts) >= 2 and rel_parts[0].casefold() == "prelude" and rel_parts[-1].casefold().endswith(".md")


def _member_parts(info: zipfile.ZipInfo) -> list[str]:
    name = info.orig_filename
    parts = name.removesuffix("/").split("/")
    kind = stat.S_IFMT(info.external_attr >> 16)
    if (name != info.filename or "\\" in name or ":" in name
            or any(not part or part.casefold() == ".env" or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                   or any(ord(c) < 32 for c in part) for part in parts)
            or kind not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)
            or info.external_attr & 0x400 or info.flag_bits & 1
            or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or not parts[0].endswith(".bookpack") or (len(parts) == 1 and not info.is_dir())):
        raise ValueError("书包 ZIP 含非法路径、链接、特殊文件或不支持的格式")
    validate_book_id(parts[0].removesuffix(".bookpack"))
    if any(p.casefold().endswith((".pdf", ".epub")) or p.casefold() == "ai_config.json" for p in parts):
        raise ValueError("书包 ZIP 禁止包含原书文件或 ai_config.json")
    rel = parts[1:]
    if not info.is_dir() and rel and rel[-1].casefold().endswith((".md", ".markdown")):
        if not _is_prelude_markdown(rel):
            raise ValueError("书包 ZIP 禁止包含原稿 Markdown 文件")
    return parts


class BackupConflict(Exception):
    """A partial or inconsistent bookpack must never look like a successful backup."""


class ProgressBlocked(Exception):
    """Never replace an unreadable progress file with a new first page."""


def _snapshot(root: Path, *, removing: bool = False) -> dict[Path, tuple[int, ...]]:
    files = {}
    pending = [root]
    while pending:
        path = pending.pop()
        info = path.lstat()
        if is_placeholder(info):
            raise BackupConflict("书包中有未下载的文件，请先将整个书包保留在本机。")
        # Do not follow symbolic links or Windows directory junctions.
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
            raise BackupConflict("书包中含有链接，请检查后再备份。")
        if stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                name = child.name.casefold()
                rel_parts = child.relative_to(root).parts
                is_external_md = (
                    not child.is_dir()
                    and name.endswith((".md", ".markdown"))
                    and not _is_prelude_markdown(rel_parts)
                )
                if removing:
                    if name.endswith((".pdf", ".epub")) or is_external_md:
                        raise BackupConflict("书包目录里有原书文件或原稿 Markdown。请先另存并移出后再移除书包。")
                    pending.append(child)
                    continue
                if name.startswith(".") or name.endswith((".tmp", ".pdf", ".epub")) or is_external_md or name == "ai_config.json":
                    continue
                pending.append(child)
        elif stat.S_ISREG(info.st_mode):
            files[path] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        else:
            raise BackupConflict("书包中含有特殊文件，请检查后再备份。")
    return files


def _ext_for_source_type(source_type: str) -> str:
    if source_type == "epub":
        return ".epub"
    if source_type == "markdown":
        return ".md"
    return ".pdf"


class PackStore:
    """管理 .bookpack/ 伴生包目录、原子持久化与索引（绝不修改原始 PDF）。"""

    SUBDIRS = ("primary", "companion", "prelude", "marginalia", "workspace")

    _PAGES_CACHE_MAX = 8

    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.resolved_data_dir()
        self.index_path = self.root / "library_index.json"
        self._pages_cache_lock = Lock()
        self._pages_cache: OrderedDict[tuple[str, int, int, str, int, bool], PagesDocument] = OrderedDict()

    def local_source(self, digest: str, suffix: str = ".pdf") -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("无效原书指纹")
        low = suffix.lower()
        if low == ".epub":
            ext, folder = ".epub", "sources"
        elif low in {".md", ".markdown"}:
            ext, folder = ".md", "sources"
        else:
            ext, folder = ".pdf", "pdfs"
        return self.root / folder / digest / f"source{ext}"

    def local_pdf(self, digest: str) -> Path:
        return self.local_source(digest, ".pdf")

    def pack_dir(self, book_id: str) -> Path:
        safe_id = Path(book_id).name
        if safe_id != book_id or ".." in book_id:
            raise ValueError(f"非法 book_id: {book_id}")
        return self.root / f"{safe_id}.bookpack"

    def ensure_pack_layout(self, book_id: str) -> Path:
        pdir = self.pack_dir(book_id)
        pdir.mkdir(parents=True, exist_ok=True)
        for sub in self.SUBDIRS:
            (pdir / sub).mkdir(parents=True, exist_ok=True)
        return pdir

    def find_by_sha256(self, sha256: str) -> BookManifest | None:
        if not self.root.exists():
            return None
        for entry in sorted(self.root.glob("*.bookpack")):
            manifest_path = entry / "manifest.json"
            if not manifest_path.is_file() or is_placeholder(manifest_path.stat()):
                continue
            try:
                manifest = BookManifest.model_validate_json(
                    manifest_path.read_text(encoding="utf-8")
                )
            except Exception:
                continue
            if manifest.primary_doc.sha256 == sha256:
                return manifest
        return None

    def get_manifest(self, book_id: str) -> BookManifest:
        path = self.pack_dir(book_id) / "manifest.json"
        if not path.is_file():
            raise FileNotFoundError(f"未找到伴生包: {book_id}")
        return BookManifest.model_validate_json(path.read_text(encoding="utf-8"))

    def save_manifest(self, manifest: BookManifest, *, update_index: bool = True) -> None:
        manifest.updated_at = utc_now_iso()
        pdir = self.ensure_pack_layout(manifest.book_id)
        atomic_write_json(pdir / "manifest.json", manifest)
        if update_index:
            self.rebuild_index()

    def delete_pack(self, book_id: str) -> None:
        """仅删除 .bookpack/ 目录，严禁触碰原始 PDF 文件。"""
        pdir = self.pack_dir(book_id)
        if not pdir.exists():
            raise FileNotFoundError(f"未找到伴生包: {book_id}")
        files = _snapshot(pdir, removing=True)
        if pdir / "manifest.json" not in files or self.get_manifest(book_id).book_id != book_id:
            raise BackupConflict("书包清单与目录不符，请先确认备份。")
        self._evict_pages_cache(prefix=str(pdir) + os.sep)
        shutil.rmtree(pdir)
        self.rebuild_index()

    def list_books(self) -> list[LibraryBookItem]:
        items: list[LibraryBookItem] = []
        if not self.root.exists():
            return items
        for entry in self.root.glob("*.bookpack"):
            mpath = entry / "manifest.json"
            if not mpath.is_file() or is_placeholder(mpath.stat()):
                continue
            try:
                manifest = BookManifest.model_validate_json(
                    mpath.read_text(encoding="utf-8")
                )
            except Exception:
                continue
            blocked = False
            try:
                reading = self.get_reading_state(manifest.book_id)
            except ProgressBlocked:
                blocked = True
                reading = ReadingState()
            source_exists = Path(manifest.primary_doc.abs_path).is_file()
            items.append(
                LibraryBookItem(
                    book_id=manifest.book_id,
                    title=manifest.title,
                    authors=manifest.authors,
                    language=manifest.primary_doc.language,
                    page_count=manifest.primary_doc.page_count,
                    source_type=manifest.primary_doc.source_type,
                    profile=manifest.profile,
                    prelude_status=manifest.prelude_state.status,
                    prelude_profile_used=manifest.prelude_state.profile_used,
                    last_page=reading.last_page,
                    progress_blocked=blocked,
                    source_abs_path=manifest.primary_doc.abs_path,
                    local_copy=bool(re.fullmatch(r"[0-9a-f]{64}", manifest.primary_doc.sha256))
                    and Path(manifest.primary_doc.abs_path)
                    == self.local_source(
                        manifest.primary_doc.sha256,
                        _ext_for_source_type(manifest.primary_doc.source_type),
                    ),
                    source_exists=source_exists,
                    has_companion=manifest.companion_doc is not None,
                    edition_count=len(manifest.editions),
                    has_text_layer=manifest.primary_doc.has_text_layer,
                    textless_count=len(manifest.primary_doc.textless_pages),
                    updated_at=manifest.updated_at,
                )
            )
        items.sort(key=lambda item: item.updated_at, reverse=True)
        return items

    def rebuild_index(self) -> None:
        items = self.list_books()
        atomic_write_json(self.index_path, items)

    # === primary / companion / editions 文档缓存 ===

    def edition_dir(self, book_id: str, edition_id: str = "primary") -> Path:
        pdir = self.pack_dir(book_id)
        if edition_id == "primary":
            return pdir / "primary"
        if edition_id == "companion":
            return pdir / "companion"
        validate_edition_id(edition_id)
        return pdir / "editions" / edition_id

    def ocr_root(self, book_id: str, edition_id: str = "primary") -> Path:
        if edition_id == "primary":
            return self.pack_dir(book_id)
        if edition_id == "companion":
            return self.edition_dir(book_id, "companion")
        validate_edition_id(edition_id)
        return self.edition_dir(book_id, edition_id)

    def resolve_edition(
        self,
        book_id: str,
        edition_id: str | None = None,
        *,
        slot: str = "primary",
    ) -> tuple[BookManifest, ResolvedEdition]:
        manifest = self.get_manifest(book_id)
        target = edition_id if edition_id is not None else slot
        if target == "primary":
            return manifest, ResolvedEdition(
                edition_id="primary",
                is_primary=True,
                is_companion=False,
                doc=manifest.primary_doc,
                label=manifest.title,
                short_label=default_short_label(manifest.primary_doc.language),
                storage_dir=self.edition_dir(book_id, "primary"),
                entry=None,
            )
        if target == "companion":
            if manifest.companion_doc is None:
                raise EditionNotFound(f"未挂载 companion 文档: {book_id}")
            return manifest, ResolvedEdition(
                edition_id="companion",
                is_primary=False,
                is_companion=True,
                doc=manifest.companion_doc,
                label=f"{manifest.title}（对照）",
                short_label=default_short_label(manifest.companion_doc.language),
                storage_dir=self.edition_dir(book_id, "companion"),
                entry=None,
            )
        validate_edition_id(target)
        for entry in manifest.editions:
            if entry.edition_id == target:
                return manifest, ResolvedEdition(
                    edition_id=entry.edition_id,
                    is_primary=False,
                    is_companion=False,
                    doc=entry.doc,
                    label=entry.label,
                    short_label=entry.short_label,
                    storage_dir=self.edition_dir(book_id, entry.edition_id),
                    entry=entry,
                )
        raise EditionNotFound(f"未找到版本: {target}")

    def save_toc(self, book_id: str, toc: TocDocument, slot: str = "primary") -> None:
        self.ensure_pack_layout(book_id)
        atomic_write_json(self.edition_dir(book_id, slot) / "toc.json", toc)

    def get_toc(self, book_id: str, slot: str = "primary") -> TocDocument:
        path = self.edition_dir(book_id, slot) / "toc.json"
        if not path.is_file():
            return TocDocument(doc_slot=slot)
        return TocDocument.model_validate_json(path.read_text(encoding="utf-8"))

    def _evict_pages_cache(self, *, path_str: str | None = None, prefix: str | None = None) -> None:
        with self._pages_cache_lock:
            stale = [
                key
                for key in self._pages_cache
                if (path_str is not None and key[0] == path_str)
                or (prefix is not None and key[0].startswith(prefix))
            ]
            for key in stale:
                self._pages_cache.pop(key, None)

    def save_pages(
        self, book_id: str, pages_doc: PagesDocument, slot: str = "primary"
    ) -> None:
        self.ensure_pack_layout(book_id)
        if pages_doc.extractor_version is not None:
            pages_doc.payload_sha256 = payload_digest(pages_doc)
        target = self.edition_dir(book_id, slot) / "pages.json"
        atomic_write_json(target, pages_doc)
        self._evict_pages_cache(path_str=str(target))

    def get_pages_readonly(self, book_id: str, slot: str = "primary") -> PagesDocument:
        """Read-only cached variant of get_pages(). Callers MUST NOT mutate the returned document."""
        path = self.edition_dir(book_id, slot) / "pages.json"
        if not path.is_file():
            raise FileNotFoundError(f"未找到 {slot}/pages.json: {book_id}")
        st = path.stat()
        if is_placeholder(st):
            raise FileNotFoundError("逐页文本尚未下载到本机")
        manifest = self.get_manifest(book_id)
        source_doc: DocSlotInfo | None = None
        if slot == "primary":
            source_doc = manifest.primary_doc
        elif slot == "companion":
            source_doc = manifest.companion_doc
        else:
            for ed in manifest.editions:
                if ed.edition_id == slot:
                    source_doc = ed.doc
                    break
        cache_key = (
            str(path),
            st.st_mtime_ns,
            st.st_size,
            source_doc.sha256 if source_doc is not None else "",
            source_doc.page_count if source_doc is not None else -1,
            source_doc.has_text_layer if source_doc is not None else True,
        )
        with self._pages_cache_lock:
            cached = self._pages_cache.get(cache_key)
            if cached is not None:
                self._pages_cache.move_to_end(cache_key)
                return cached
        document = PagesDocument.model_validate_json(path.read_bytes())
        if source_doc is not None:
            validate_pages(
                document,
                source_doc.sha256,
                source_doc.page_count,
                has_text=source_doc.has_text_layer,
                expected_slot=slot,
            )
        with self._pages_cache_lock:
            self._pages_cache[cache_key] = document
            self._pages_cache.move_to_end(cache_key)
            while len(self._pages_cache) > self._PAGES_CACHE_MAX:
                self._pages_cache.popitem(last=False)
        return document

    def get_pages(self, book_id: str, slot: str = "primary") -> PagesDocument:
        path = self.edition_dir(book_id, slot) / "pages.json"
        if not path.is_file():
            raise FileNotFoundError(f"未找到 {slot}/pages.json: {book_id}")
        if is_placeholder(path.stat()):
            raise FileNotFoundError("逐页文本尚未下载到本机")
        document = PagesDocument.model_validate_json(path.read_bytes())
        manifest = self.get_manifest(book_id)
        source_doc: DocSlotInfo | None = None
        if slot == "primary":
            source_doc = manifest.primary_doc
        elif slot == "companion":
            source_doc = manifest.companion_doc
        else:
            for ed in manifest.editions:
                if ed.edition_id == slot:
                    source_doc = ed.doc
                    break
        if source_doc is not None:
            validate_pages(
                document,
                source_doc.sha256,
                source_doc.page_count,
                has_text=source_doc.has_text_layer,
                expected_slot=slot,
            )
        return document

    def save_structure_map(self, book_id: str, smap: StructureMap) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "primary" / "structure_map.json", smap)

    def save_notes(
        self, book_id: str, notes_by_page: dict[int, list[InlineNoteItem]], slot: str = "primary"
    ) -> None:
        self.ensure_pack_layout(book_id)
        payload = {
            str(pg): [item.model_dump(mode="json") for item in items]
            for pg, items in sorted(notes_by_page.items())
            if items
        }
        atomic_write_json(self.edition_dir(book_id, slot) / "notes.json", payload)

    def get_notes(
        self, book_id: str, slot: str = "primary"
    ) -> dict[int, list[InlineNoteItem]]:
        path = self.edition_dir(book_id, slot) / "notes.json"
        if not path.is_file():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
        out: dict[int, list[InlineNoteItem]] = {}
        for k, items in raw.items():
            if not str(k).isdigit() or not isinstance(items, list):
                continue
            out[int(k)] = [InlineNoteItem.model_validate(item) for item in items]
        return out

    def save_overlay_pages(
        self, book_id: str, pages_doc: PagesDocument, slot: str = "primary"
    ) -> None:
        self.ensure_pack_layout(book_id)
        if pages_doc.extractor_version is not None:
            pages_doc.payload_sha256 = payload_digest(pages_doc)
        atomic_write_json(self.edition_dir(book_id, slot) / "reflow_overlay_pages.json", pages_doc)

    def get_overlay_pages(
        self,
        book_id: str,
        slot: str = "primary",
        *,
        expected_source_sha256: str | None = None,
        expected_page_count: int | None = None,
    ) -> PagesDocument | None:
        path = self.edition_dir(book_id, slot) / "reflow_overlay_pages.json"
        if not path.is_file():
            return None
        if is_placeholder(path.stat()):
            return None
        doc = PagesDocument.model_validate_json(path.read_bytes())
        validate_pages(
            doc,
            expected_source_sha256 if expected_source_sha256 is not None else (doc.source_sha256 or ""),
            expected_page_count if expected_page_count is not None else doc.page_count,
            expected_slot=slot,
        )
        return doc

    def save_overlay_notes(
        self, book_id: str, notes_by_page: dict[int, list[InlineNoteItem]], slot: str = "primary"
    ) -> None:
        self.ensure_pack_layout(book_id)
        payload = {
            str(pg): [item.model_dump(mode="json") for item in items]
            for pg, items in sorted(notes_by_page.items())
            if items
        }
        atomic_write_json(self.edition_dir(book_id, slot) / "reflow_overlay_notes.json", payload)

    def get_overlay_notes(
        self, book_id: str, slot: str = "primary"
    ) -> dict[int, list[InlineNoteItem]]:
        path = self.edition_dir(book_id, slot) / "reflow_overlay_notes.json"
        if not path.is_file():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
        out: dict[int, list[InlineNoteItem]] = {}
        for k, items in raw.items():
            if not str(k).isdigit() or not isinstance(items, list):
                continue
            out[int(k)] = [InlineNoteItem.model_validate(item) for item in items]
        return out

    def delete_overlay(self, book_id: str, slot: str = "primary") -> None:
        edir = self.edition_dir(book_id, slot)
        for name in ("reflow_overlay_pages.json", "reflow_overlay_notes.json"):
            target = edir / name
            if target.exists():
                target.unlink()

    def save_segments(
        self, book_id: str, seg_doc: SegmentsDocument, edition_id: str = "primary"
    ) -> None:
        self.ensure_pack_layout(book_id)
        atomic_write_json(self.edition_dir(book_id, edition_id) / "segments.json", seg_doc)

    def get_segments(
        self, book_id: str, edition_id: str = "primary"
    ) -> SegmentsDocument | None:
        path = self.edition_dir(book_id, edition_id) / "segments.json"
        if not path.is_file():
            return None
        if is_placeholder(path.stat()):
            raise FileNotFoundError("段落索引尚未下载到本机")
        return SegmentsDocument.model_validate_json(path.read_text(encoding="utf-8"))

    def save_edition_alignment(
        self, book_id: str, edition_id: str, alignment: AlignmentFile
    ) -> None:
        validate_edition_id(edition_id)
        self.ensure_pack_layout(book_id)
        atomic_write_json(self.edition_dir(book_id, edition_id) / "alignment.json", alignment)

    def get_edition_alignment(self, book_id: str, edition_id: str) -> AlignmentFile:
        validate_edition_id(edition_id)
        path = self.edition_dir(book_id, edition_id) / "alignment.json"
        if not path.is_file():
            return AlignmentFile(target_edition_id=edition_id)
        if is_placeholder(path.stat()):
            raise FileNotFoundError("对齐索引尚未下载到本机")
        return AlignmentFile.model_validate_json(path.read_text(encoding="utf-8"))

    def delete_edition_dir(self, book_id: str, edition_id: str) -> None:
        validate_edition_id(edition_id)
        edir = self.edition_dir(book_id, edition_id)
        if not edir.exists():
            return
        _snapshot(edir, removing=True)
        shutil.rmtree(edir)

    def get_structure_map(self, book_id: str) -> StructureMap:
        path = self.pack_dir(book_id) / "primary" / "structure_map.json"
        if not path.is_file():
            return StructureMap(book_id=book_id)
        return StructureMap.model_validate_json(path.read_text(encoding="utf-8"))

    def save_alignment_stub(self, book_id: str) -> None:
        pdir = self.ensure_pack_layout(book_id)
        apath = pdir / "companion" / "alignment.json"
        if not apath.exists():
            atomic_write_json(apath, AlignmentFile())

    # === prelude 产物 ===

    def save_chapter_briefs(self, book_id: str, briefs: list[ChapterBrief]) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "prelude" / "chapter_briefs.json", briefs)

    def get_chapter_briefs(self, book_id: str) -> list[ChapterBrief]:
        path = self.pack_dir(book_id) / "prelude" / "chapter_briefs.json"
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [ChapterBrief.model_validate(item) for item in raw]

    def save_glossary(self, book_id: str, entries: list[GlossaryEntry]) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "prelude" / "glossary.json", entries)

    def get_glossary(self, book_id: str) -> list[GlossaryEntry]:
        path = self.pack_dir(book_id) / "prelude" / "glossary.json"
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [GlossaryEntry.model_validate(item) for item in raw]

    def save_citations(self, book_id: str, entries: list[CitationEntry]) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "prelude" / "citations.json", entries)

    def get_citations(self, book_id: str) -> list[CitationEntry]:
        path = self.pack_dir(book_id) / "prelude" / "citations.json"
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [CitationEntry.model_validate(item) for item in raw]

    def save_prelude_markdown(
        self, book_id: str, reading_map_md: str, context_memo_md: str
    ) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_text(pdir / "prelude" / "reading_map.md", reading_map_md)
        atomic_write_text(pdir / "prelude" / "context_memo.md", context_memo_md)

    def get_prelude_bundle(self, book_id: str) -> PreludeBundle:
        manifest = self.get_manifest(book_id)
        pdir = self.pack_dir(book_id) / "prelude"
        rm_path = pdir / "reading_map.md"
        cm_path = pdir / "context_memo.md"
        return PreludeBundle(
            ocr_sources=manifest.prelude_state.ocr_sources,
            book_id=book_id,
            **manifest.prelude_state.model_dump(include={
                "scope", "covered_node_ids", "selected_node_ids", "completed_batches", "total_batches"
            }),
            status=manifest.prelude_state.status,
            profile_used=manifest.prelude_state.profile_used,
            reading_map_md=rm_path.read_text(encoding="utf-8") if rm_path.is_file() else "",
            context_memo_md=cm_path.read_text(encoding="utf-8") if cm_path.is_file() else "",
            chapter_briefs=self.get_chapter_briefs(book_id),
            glossary=self.get_glossary(book_id),
            citations=self.get_citations(book_id),
        )

    # === workspace 用户状态 ===

    def get_reading_state(self, book_id: str) -> ReadingState:
        path = self.pack_dir(book_id) / "workspace" / "reading_state.json"
        try:
            try:
                info = path.lstat()
            except FileNotFoundError:
                return ReadingState()
            if not stat.S_ISREG(info.st_mode) or is_placeholder(info):
                raise ProgressBlocked
            return ReadingState.model_validate_json(path.read_bytes())
        except (ValueError, OSError) as exc:
            raise ProgressBlocked from exc

    def save_reading_state(self, book_id: str, state: ReadingState) -> ReadingState:
        pdir = self.ensure_pack_layout(book_id)
        self.get_reading_state(book_id)  # Recheck even for writes from a previously opened tab.
        state.updated_at = utc_now_iso()
        atomic_write_json(pdir / "workspace" / "reading_state.json", state)
        return state

    def get_threads(self, book_id: str) -> list[QaThread]:
        path = self.pack_dir(book_id) / "workspace" / "threads.json"
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [QaThread.model_validate(item) for item in raw]

    def save_threads(self, book_id: str, threads: list[QaThread]) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "workspace" / "threads.json", threads)

    def get_highlights(self, book_id: str) -> list[HighlightItem]:
        path = self.pack_dir(book_id) / "workspace" / "highlights.json"
        if not path.is_file():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [HighlightItem.model_validate(item) for item in raw]

    def save_highlights(self, book_id: str, items: list[HighlightItem]) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "workspace" / "highlights.json", items)

    def get_translation_checks(self, book_id: str) -> dict[str, dict]:
        path = self.pack_dir(book_id) / "workspace" / "translation_checks.json"
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def get_translation_check(self, book_id: str, check_key: str) -> dict | None:
        entry = self.get_translation_checks(book_id).get(check_key)
        return entry if isinstance(entry, dict) else None

    def save_translation_check(self, book_id: str, check_key: str, record: dict) -> None:
        pdir = self.ensure_pack_layout(book_id)
        with IMPORT_LOCK:
            existing = self.get_translation_checks(book_id)
            existing[check_key] = record
            atomic_write_json(pdir / "workspace" / "translation_checks.json", existing)

    def export_pack_zip(self, book_id: str, dest_zip: Path) -> Path:
        return self.export_packs_zip([book_id], dest_zip)

    def export_packs_zip(self, book_ids: list[str], dest_zip: Path) -> Path:
        snapshots = {}
        for book_id in book_ids:
            pdir = self.pack_dir(book_id)
            snapshots[pdir] = _snapshot(pdir)
            if pdir / "manifest.json" not in snapshots[pdir]:
                raise FileNotFoundError("未找到书包清单")
            if self.get_manifest(book_id).book_id != book_id:
                raise BackupConflict("书包清单与目录不符，请先核对书目。")
        dest_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
            for pdir, before in snapshots.items():
                for path in sorted(before):
                    zf.write(path, path.relative_to(self.root).as_posix())
        if any(before != _snapshot(root) for root, before in snapshots.items()):
            raise BackupConflict("备份期间书包内容有变化，请等保存或识别完成后重试。")
        return dest_zip

    def import_pack_zip(self, zip_path: Path) -> list[LibraryBookItem]:
        if zip_path.stat().st_size > ZIP_LIMIT:
            raise ValueError("书包 ZIP 超过 200 MB")
        self.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".restore-") as temp:
            stage = PackStore(self.settings.model_copy(update={"data_dir": Path(temp)}))
            try:
                with zipfile.ZipFile(zip_path) as archive:
                    members = archive.infolist()
                    if not 1 <= len(members) <= 5000 or sum(m.file_size for m in members) > ZIP_LIMIT:
                        raise ValueError("书包为空或超过 5000 个文件、200 MB 解压限制")
                    paths = [_member_parts(m) for m in members]
                    seen = set()
                    remaining = ZIP_LIMIT
                    for info, parts in zip(members, paths):
                        key = info.filename.casefold()
                        if key in seen:
                            raise ValueError("书包 ZIP 含重复路径")
                        seen.add(key)
                        path = stage.root.joinpath(*parts)
                        if info.is_dir():
                            path.mkdir(parents=True, exist_ok=True)
                            continue
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(info) as src, path.open("xb") as dest:
                            while block := src.read(65536):
                                remaining -= len(block)
                                if remaining < 0:
                                    raise ValueError("解压超过 200 MB")
                                dest.write(block)
            except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError, EOFError, UnicodeError, OverflowError) as exc:
                raise ValueError("书包 ZIP 损坏或路径无效") from exc

            incoming = {}
            try:
                for folder in stage.root.iterdir():
                    bid = folder.name.removesuffix(".bookpack")
                    manifest = stage.get_manifest(bid)
                    if manifest.book_id != bid:
                        raise ValueError("清单与目录不符")
                    for doc in (manifest.primary_doc, manifest.companion_doc, *(ed.doc for ed in manifest.editions)):
                        if not doc:
                            continue
                        allowed_exts = (".md", ".markdown") if doc.source_type == "markdown" else (".epub",) if doc.source_type == "epub" else (".pdf",)
                        if (not doc.abs_path.lower().endswith(allowed_exts)
                                    or doc.abs_path.startswith(("//", "\\")) or "\x00" in doc.abs_path):
                            raise ValueError("原件路径非法")
                        if doc.reflow_overlay is not None:
                            ov_path_str = doc.reflow_overlay.abs_path
                            if (not ov_path_str.lower().endswith((".md", ".markdown"))
                                    or ov_path_str.startswith(("//", "\\")) or "\x00" in ov_path_str):
                                raise ValueError("精排覆盖层原件路径非法")
                    seen_ed_ids: set[str] = set()
                    seen_short_labels: set[str] = set()
                    for ed in manifest.editions:
                        validate_edition_id(ed.edition_id)
                        if ed.edition_id in seen_ed_ids or ed.doc.slot != ed.edition_id:
                            raise ValueError("版本 ID 重复或槽位不匹配")
                        seen_ed_ids.add(ed.edition_id)
                        short_key = ed.short_label.strip().casefold()
                        if not short_key or short_key in seen_short_labels:
                            raise ValueError("版本短名缺失或重复")
                        seen_short_labels.add(short_key)
                    reading = stage.get_reading_state(bid)
                    if not 1 <= reading.last_page <= max(1, manifest.primary_doc.page_count) or not 0 < reading.zoom < float("inf"):
                        raise ValueError("阅读进度不合法")
                    if (folder / "primary/pages.json").exists():
                        stage.get_pages(bid)
                    if (folder / "primary/reflow_overlay_pages.json").exists() or manifest.primary_doc.reflow_overlay is not None:
                        ov_doc = stage.get_overlay_pages(
                            bid,
                            slot="primary",
                            expected_source_sha256=manifest.primary_doc.sha256,
                            expected_page_count=(
                                manifest.primary_doc.reflow_overlay.page_count
                                if manifest.primary_doc.reflow_overlay is not None
                                else None
                            ),
                        )
                        if manifest.primary_doc.reflow_overlay is not None and ov_doc is None:
                            raise ValueError("缺少精排覆盖层逐页数据")
                    if (folder / "primary/segments.json").exists():
                        stage.get_segments(bid, "primary")
                    for ed in manifest.editions:
                        edir = stage.edition_dir(bid, ed.edition_id)
                        if (edir / "pages.json").exists():
                            stage.get_pages(bid, slot=ed.edition_id)
                        if (edir / "reflow_overlay_pages.json").exists() or ed.doc.reflow_overlay is not None:
                            ov_doc = stage.get_overlay_pages(
                                bid,
                                slot=ed.edition_id,
                                expected_source_sha256=ed.doc.sha256,
                                expected_page_count=(
                                    ed.doc.reflow_overlay.page_count
                                    if ed.doc.reflow_overlay is not None
                                    else None
                                ),
                            )
                            if ed.doc.reflow_overlay is not None and ov_doc is None:
                                raise ValueError("缺少版本精排覆盖层逐页数据")
                        if (edir / "segments.json").exists():
                            stage.get_segments(bid, ed.edition_id)
                        if (edir / "alignment.json").exists():
                            stage.get_edition_alignment(bid, ed.edition_id)
                    incoming[bid] = manifest.primary_doc.sha256.casefold()
            except (OSError, ValueError, ProgressBlocked) as exc:
                raise ValueError("书包清单、原件路径、阅读进度或逐页文本无效") from exc

            with IMPORT_LOCK:
                fingerprints = set()
                names = set()
                for folder in self.root.glob("*.bookpack"):
                    if folder.name.removesuffix(".bookpack") in incoming:
                        raise BackupConflict("书架中已存在同名或同指纹书包，未覆盖现有数据")
                    names.add(folder.name.casefold())
                    try:
                        current = self.get_manifest(folder.name.removesuffix(".bookpack"))
                    except (OSError, ValueError) as exc:
                        raise BackupConflict("无法核对已有书包指纹，未覆盖现有数据") from exc
                    fingerprints.add(current.primary_doc.sha256.casefold())
                for bid, digest in incoming.items():
                    target = self.pack_dir(bid)
                    if target.name.casefold() in names or digest in fingerprints or os.path.lexists(target):
                        raise BackupConflict("书架中已存在同名或同指纹书包，未覆盖现有数据")
                    fingerprints.add(digest)
                    names.add(target.name.casefold())
                moved = []
                try:
                    for bid in incoming:
                        stage.pack_dir(bid).rename(self.pack_dir(bid))
                        moved.append(bid)
                    self.rebuild_index()
                except Exception:
                    for bid in reversed(moved):
                        self.pack_dir(bid).rename(stage.pack_dir(bid))
                    raise
                return [item for item in self.list_books() if item.book_id in incoming]
