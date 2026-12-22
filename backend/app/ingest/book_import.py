"""Shared, read-only path imports and browser-supplied, content-addressed PDFs."""
from __future__ import annotations

import os
import tempfile
import zipfile
from pathlib import Path

import pymupdf
from fastapi import HTTPException

from app.storage.local_files import is_placeholder
from app.pipelines.source_relink import update_source_path
from app.ingest.epub_extractor import extract_epub_book
from app.ingest.markdown_extractor import extract_markdown_book
from app.ingest.pdf_extractor import compute_sha256, extract_pdf_book
from app.ingest.segments import build_segments_document
from app.pipelines.page_repair import ChangedPDF, MissingPDF, RepairConflict, check_source
from app.schemas.bookpack import BookManifest, InlineNoteItem, ReadingState
from app.storage.pack_store import PackStore, IMPORT_LOCK



def local_digest(path: Path) -> str:
    info = path.stat()
    if is_placeholder(info):
        raise HTTPException(409, "请先将 PDF 下载到本机。OneDrive 可选择「始终保留在此设备上」。")
    return compute_sha256(path)


def _publish_pdf(path: Path, destination: Path, digest: str) -> bool:
    # Entirely generated paths. The browser filename is only display metadata.
    directory = destination.parent
    directory.parent.mkdir(exist_ok=True)
    if directory.parent.resolve() != directory.parent or directory.resolve() != directory:
        raise HTTPException(409, "本地副本目录异常，请检查书库目录。")
    if destination.exists() or destination.is_symlink():
        if destination.is_symlink() or not destination.is_file() or local_digest(destination) != digest:
            raise HTTPException(409, "已有本地副本异常，已保留原文件。请从书库管理重新关联同版 PDF。")
        return False
    # Both paths are on the library volume. Close the file before moving on Windows.
    if not directory.exists():
        path.parent.rename(directory)
    elif os.name == "nt":
        path.rename(destination)  # Windows refuses to replace an existing file.
    else:
        # Restore a missing source in an existing directory without overwriting.
        os.link(path, destination)
    return True


def _import_source(
    store: PackStore,
    path: Path,
    digest: str,
    profile: str,
    title: str | None,
    *,
    kind: str = "pdf",
    filename: str | None = None,
    starter_guide: str | None = None,
) -> tuple[BookManifest, bool]:
    ext = ".epub" if kind == "epub" else (".md" if kind == "markdown" else ".pdf")
    destination = store.local_source(digest, ext) if filename else path
    with IMPORT_LOCK:
        existing = store.find_by_sha256(digest)
        if existing:
            if filename:
                # A file drop never detaches a healthy path-based book.
                try:
                    check_source(existing, fresh=True)
                    return existing, True
                except (MissingPDF, ChangedPDF):
                    _publish_pdf(path, destination, digest)
                except RepairConflict as exc:
                    raise HTTPException(409, str(exc)) from exc
            if existing.primary_doc.abs_path != str(destination):
                try:
                    existing = update_source_path(store, existing, destination)
                except RepairConflict as exc:
                    raise HTTPException(409, str(exc)) from exc
            return existing, True

        notes_by_page: dict[int, list[InlineNoteItem]] = {}
        try:
            fallback = (
                Path(filename).stem
                if filename and Path(filename).suffix.lower() in ({".md", ".markdown"} if kind == "markdown" else {ext})
                else None
            )
            if kind == "epub":
                extracted, notes_by_page = extract_epub_book(
                    path, profile=profile, title_override=title, fallback_name=fallback
                )
            elif kind == "markdown":
                extracted, notes_by_page = extract_markdown_book(
                    path, profile=profile, title_override=title, fallback_name=fallback
                )
            else:
                extracted = extract_pdf_book(
                    path, profile=profile, title_override=title, fallback_name=fallback
                )
        except (ValueError, pymupdf.FileDataError, zipfile.BadZipFile) as exc:
            default_err = (
                "无法解析 EPUB，请检查文件是否完整。"
                if kind == "epub"
                else ("无法解析 Markdown，请检查文件编码。" if kind == "markdown" else "无法解析 PDF，请检查文件是否完整。")
            )
            detail = str(exc) if isinstance(exc, ValueError) else default_err
            raise HTTPException(422, detail) from exc
        book = extracted.manifest
        if book.primary_doc.sha256 != digest:
            raise HTTPException(409, "导入过程中原书文件发生变化，请重新选择。")
        book.primary_doc.abs_path = str(destination)
        bid = book.book_id
        target = store.pack_dir(bid)
        if target.exists() or target.is_symlink():
            raise HTTPException(409, "已有同标识书包，请检查书库。原有数据已保留。")

        # Never expose an incomplete pack to library listing, health or OCR.
        with tempfile.TemporaryDirectory(prefix=".pack-", dir=store.root) as tmp:
            stage = PackStore(store.settings.model_copy(update={"data_dir": Path(tmp)}))
            stage.save_toc(bid, extracted.toc)
            stage.save_pages(bid, extracted.pages)
            if notes_by_page:
                stage.save_notes(bid, notes_by_page)
            stage.save_segments(
                bid,
                build_segments_document("primary", book.primary_doc, extracted.pages, extracted.toc),
                "primary",
            )
            stage.save_structure_map(bid, extracted.structure_map)
            stage.save_alignment_stub(bid)
            scan = not book.primary_doc.has_text_layer
            stage.save_reading_state(bid, ReadingState(
                last_page=1, view_mode="reader" if scan else "prelude",
                active_right_tab="marginalia" if scan else "qa",
            ))
            if starter_guide:
                stage.save_prelude_markdown(bid, starter_guide, "")
                book.prelude_state.status = "ready"
                book.prelude_state.profile_used = "article"
            stage.save_manifest(book)
            copied = filename and _publish_pdf(path, destination, digest)
            try:
                stage.pack_dir(bid).rename(target)
            except OSError:
                if copied:
                    destination.unlink()
                    if not any(destination.parent.iterdir()):
                        destination.parent.rmdir()
                raise
        store.rebuild_index()
        return book, False


def import_pdf(store: PackStore, path: Path, digest: str, profile: str,
               title: str | None, *, filename: str | None = None,
               starter_guide: str | None = None) -> tuple[BookManifest, bool]:
    return _import_source(
        store, path, digest, profile, title,
        kind="pdf", filename=filename, starter_guide=starter_guide,
    )


def import_epub(store: PackStore, path: Path, digest: str, profile: str,
                title: str | None, *, filename: str | None = None) -> tuple[BookManifest, bool]:
    return _import_source(
        store, path, digest, profile, title,
        kind="epub", filename=filename,
    )


def import_markdown(store: PackStore, path: Path, digest: str, profile: str,
                    title: str | None, *, filename: str | None = None) -> tuple[BookManifest, bool]:
    return _import_source(
        store, path, digest, profile, title,
        kind="markdown", filename=filename,
    )
