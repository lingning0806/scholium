from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import time
import zipfile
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
    HighlightItem,
    LibraryBookItem,
    PagesDocument,
    ReadingState,
    StructureMap,
    TocDocument,
)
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
                if removing:
                    if name.endswith(".pdf"):
                        raise BackupConflict("书包目录里有 PDF。请先另存并移出 PDF，再移除书包。")
                    pending.append(child)
                    continue
                if name.startswith(".") or name.endswith((".tmp", ".pdf")) or name == "ai_config.json":
                    continue
                pending.append(child)
        elif stat.S_ISREG(info.st_mode):
            files[path] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        else:
            raise BackupConflict("书包中含有特殊文件，请检查后再备份。")
    return files


class PackStore:
    """管理 .bookpack/ 伴生包目录、原子持久化与索引（绝不修改原始 PDF）。"""

    SUBDIRS = ("primary", "companion", "prelude", "marginalia", "workspace")

    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.resolved_data_dir()
        self.index_path = self.root / "library_index.json"

    def local_pdf(self, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("无效 PDF 指纹")
        return self.root / "pdfs" / digest / "source.pdf"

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

    def save_manifest(self, manifest: BookManifest) -> None:
        manifest.updated_at = utc_now_iso()
        pdir = self.ensure_pack_layout(manifest.book_id)
        atomic_write_json(pdir / "manifest.json", manifest)
        self.rebuild_index()

    def delete_pack(self, book_id: str) -> None:
        """仅删除 .bookpack/ 目录，严禁触碰原始 PDF 文件。"""
        pdir = self.pack_dir(book_id)
        if not pdir.exists():
            raise FileNotFoundError(f"未找到伴生包: {book_id}")
        files = _snapshot(pdir, removing=True)
        if pdir / "manifest.json" not in files or self.get_manifest(book_id).book_id != book_id:
            raise BackupConflict("书包清单与目录不符，请先确认备份。")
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
                    profile=manifest.profile,
                    prelude_status=manifest.prelude_state.status,
                    prelude_profile_used=manifest.prelude_state.profile_used,
                    last_page=reading.last_page,
                    progress_blocked=blocked,
                    source_abs_path=manifest.primary_doc.abs_path,
                    local_copy=bool(re.fullmatch(r"[0-9a-f]{64}", manifest.primary_doc.sha256))
                    and Path(manifest.primary_doc.abs_path) == self.local_pdf(manifest.primary_doc.sha256),
                    source_exists=source_exists,
                    has_companion=manifest.companion_doc is not None,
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

    # === primary / companion 文档缓存 ===

    def save_toc(self, book_id: str, toc: TocDocument, slot: str = "primary") -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / slot / "toc.json", toc)

    def get_toc(self, book_id: str, slot: str = "primary") -> TocDocument:
        path = self.pack_dir(book_id) / slot / "toc.json"
        if not path.is_file():
            return TocDocument(doc_slot=slot)  # type: ignore[arg-type]
        return TocDocument.model_validate_json(path.read_text(encoding="utf-8"))

    def save_pages(
        self, book_id: str, pages_doc: PagesDocument, slot: str = "primary"
    ) -> None:
        pdir = self.ensure_pack_layout(book_id)
        if pages_doc.extractor_version is not None:
            pages_doc.payload_sha256 = payload_digest(pages_doc)
        atomic_write_json(pdir / slot / "pages.json", pages_doc)

    def get_pages(self, book_id: str, slot: str = "primary") -> PagesDocument:
        path = self.pack_dir(book_id) / slot / "pages.json"
        if not path.is_file():
            raise FileNotFoundError(f"未找到 {slot}/pages.json: {book_id}")
        if is_placeholder(path.stat()):
            raise FileNotFoundError("逐页文本尚未下载到本机")
        document = PagesDocument.model_validate_json(path.read_bytes())
        if slot == "primary":
            source = self.get_manifest(book_id).primary_doc
            validate_pages(document, source.sha256, source.page_count, has_text=source.has_text_layer)
        return document

    def save_structure_map(self, book_id: str, smap: StructureMap) -> None:
        pdir = self.ensure_pack_layout(book_id)
        atomic_write_json(pdir / "primary" / "structure_map.json", smap)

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

    def export_pack_zip(self, book_id: str, dest_zip: Path) -> Path:
        pdir = self.pack_dir(book_id)
        before = _snapshot(pdir)
        if pdir / "manifest.json" not in before:
            raise FileNotFoundError("未找到书包清单")
        if self.get_manifest(book_id).book_id != book_id:
            raise BackupConflict("书包清单与目录不符，请先核对书目。")
        dest_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
            for path in sorted(before):
                zf.write(path, f"{pdir.name}/{path.relative_to(pdir).as_posix()}")
        if before != _snapshot(pdir):
            raise BackupConflict("备份期间书包内容有变化，请等保存或识别完成后重试。")
        return dest_zip
