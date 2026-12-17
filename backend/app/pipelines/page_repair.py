"""Inspect and rebuild only derived page data and citation indexes."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal

from pydantic import BaseModel

from app.storage.local_files import is_placeholder
from app.ingest.epub_extractor import extract_epub_book
from app.ingest.pdf_extractor import assign_chapter_ids, compute_sha256, extract_pdf_book
from app.ingest.segments import build_segments_document
from app.pipelines.citation_index import CitationIndex
from app.schemas.bookpack import BookManifest, PagesDocument
from app.storage.pack_store import PackStore
from app.storage.page_integrity import OutdatedPages, validate_pages


class PageHealth(BaseModel):
    status: Literal["missing", "corrupt", "stale", "legacy", "ok", "unavailable"]
    detail: str
    can_repair: bool
    source_error: str | None = None
    source_issue: Literal["pdf_missing", "pdf_changed", "unavailable"] | None = None


class RepairConflict(Exception):
    pass


class MissingPDF(RepairConflict):
    pass


class ChangedPDF(RepairConflict):
    pass


def _revision(path: Path) -> tuple[int, int, int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    if is_placeholder(st):
        raise RepairConflict("文件尚未下载到本机，请先在本地保留副本")
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


@lru_cache(maxsize=32)
def _pdf_hash(path: Path, revision: tuple[int, ...]) -> str:
    return compute_sha256(path)


def check_source(manifest: BookManifest, *, fresh: bool = False, edition_id: str = "primary") -> Path:
    if edition_id == "primary":
        source = manifest.primary_doc
    elif edition_id == "companion":
        if manifest.companion_doc is None:
            raise MissingPDF("未挂载对照原件")
        source = manifest.companion_doc
    else:
        entry = next((ed for ed in manifest.editions if ed.edition_id == edition_id), None)
        if entry is None:
            raise MissingPDF(f"未找到版本原件记录: {edition_id}")
        source = entry.doc
    expected_ext = ".epub" if source.source_type == "epub" else ".pdf"
    label = "EPUB" if source.source_type == "epub" else "PDF"
    src_path = Path(source.abs_path)
    rev = _revision(src_path)
    if not rev or not src_path.is_file() or src_path.suffix.lower() != expected_ext:
        raise MissingPDF(f"未找到本地原始 {label}，请恢复原文件或重新导入同一份 {label}")
    actual = compute_sha256(src_path) if fresh else _pdf_hash(src_path, rev)
    if not source.sha256 or actual != source.sha256:
        raise ChangedPDF(f"原始 {label} 指纹不匹配，请恢复导入时的版本")
    return src_path


@lru_cache(maxsize=64)
def _inspect(path: Path, revision: tuple[int, ...], sha: str, count: int, has_text: bool) -> tuple[str, str]:
    try:
        doc = PagesDocument.model_validate_json(path.read_bytes())
        validate_pages(doc, sha, count, has_text=has_text)
    except OutdatedPages as exc:
        return "stale", str(exc)
    except ValueError:
        return "corrupt", "逐页文本损坏或坐标校验失败"
    if doc.extractor_version is None:
        return "legacy", "旧版逐页文本未记录提取版本，仍可阅读"
    return "ok", "逐页文本与坐标正常" if has_text else "扫描件页序与尺寸正常"


def inspect_pages(store: PackStore, manifest: BookManifest) -> PageHealth:
    path = store.pack_dir(manifest.book_id) / "primary/pages.json"
    try:
        rev = _revision(path)
        if rev is None:
            status, detail = "missing", "逐页文本缺失"
        else:
            doc = manifest.primary_doc
            status, detail = _inspect(path, rev, doc.sha256, doc.page_count, doc.has_text_layer)
    except (OSError, RepairConflict):
        return PageHealth(status="unavailable", detail="逐页文本暂不可读，请检查本地下载与权限", can_repair=False)
    error = issue = None
    try:
        check_source(manifest)
    except RepairConflict as exc:
        error = str(exc)
        issue = "pdf_missing" if isinstance(exc, MissingPDF) else (
            "pdf_changed" if isinstance(exc, ChangedPDF) else "unavailable"
        )
    except OSError:
        issue = "unavailable"
        error = "无法读取原始 PDF，请检查文件权限"
    return PageHealth(status=status, detail=detail, source_error=error, source_issue=issue, can_repair=not error)


# Concurrent repairs must not replace the same three files out of order.
_locks = [Lock() for _ in range(32)]


def repair_pages(store: PackStore, book_id: str) -> dict[str, int]:
    root = store.pack_dir(book_id)
    lock = _locks[hash(root) % len(_locks)]
    if not lock.acquire(blocking=False):
        raise RepairConflict("正在修复，请稍后重试")
    try:
        target = root / "primary/pages.json"
        original = _revision(target)
        manifest = store.get_manifest(book_id)
        if manifest.book_id != book_id:
            raise RepairConflict("书包标识不匹配")
        src_file = check_source(manifest, fresh=True)
        notes_by_page = None
        if manifest.primary_doc.source_type == "epub":
            extracted, notes_by_page = extract_epub_book(src_file, profile=manifest.profile, title_override=manifest.title)
        else:
            extracted = extract_pdf_book(src_file, profile=manifest.profile, title_override=manifest.title)
        source = manifest.primary_doc
        if extracted.pages.source_sha256 != source.sha256 or extracted.pages.page_count != source.page_count:
            raise RepairConflict("原始文档与书包记录不一致")
        assign_chapter_ids(extracted.pages.pages, store.get_toc(book_id).nodes)

        # Build and re-read everything on the same filesystem. The final rename
        # publishes pages.json; mismatched cache revisions are ignored by readers.
        with TemporaryDirectory(prefix=".repair-", dir=root) as temp:
            staged = PackStore(store.settings.model_copy(update={"data_dir": Path(temp)}))
            staged.save_manifest(manifest.model_copy(deep=True))
            staged.save_pages(book_id, extracted.pages)
            if notes_by_page is not None:
                staged.save_notes(book_id, notes_by_page)
            prev_segments = store.get_segments(book_id, "primary")
            rebuilt_segments = None
            if prev_segments is not None:
                rebuilt_segments = build_segments_document(
                    "primary",
                    source,
                    extracted.pages,
                    store.get_toc(book_id),
                    pack_dir=root,
                    prev_doc=prev_segments,
                )
                staged.save_segments(book_id, rebuilt_segments, "primary")
            index = CitationIndex(staged, book_id, force=True)
            _ = index.pages  # Validate even when the book has no citations yet.
            report = index.reverify(store.get_prelude_bundle(book_id), store.get_threads(book_id))
            check_source(manifest, fresh=True)
            if _revision(target) != original or store.get_manifest(book_id).primary_doc != source:
                raise RepairConflict("修复期间书包发生变化，请重新检查")
            (root / "workspace").mkdir(exist_ok=True)
            (root / "primary").mkdir(exist_ok=True)
            replace_names = ["workspace/prelude_locations.json", "workspace/qa_locations.json", "primary/pages.json"]
            if notes_by_page is not None:
                replace_names.append("primary/notes.json")
            if rebuilt_segments is not None:
                replace_names.append("primary/segments.json")
            for name in replace_names:
                os.replace(staged.pack_dir(book_id) / name, root / name)
            return {"pages": source.page_count, **report}
    finally:
        lock.release()
