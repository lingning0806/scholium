from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.storage.local_files import is_inside_bookpack, is_placeholder, reject_symlink_path
from app.citation_text import fold_text
from app.pipelines.page_ocr import source
from app.pipelines.ocr_search import match_page
from app.schemas.bookpack import OcrSource
from app.config import Settings, get_settings
from app.pipelines.citation_index import CitationIndex
from app.pipelines.page_repair import (
    ChangedPDF,
    PageHealth,
    RepairConflict,
    check_source,
    inspect_pages,
    refresh_source_document,
    repair_pages,
)
from app.ingest.book_import import _publish_pdf, import_epub, import_markdown, import_pdf, local_digest
from app.ingest.epub_extractor import extract_epub_book
from app.ingest.markdown_extractor import (
    build_pdf_overlay_from_markdown,
    build_toc_from_pages_doc,
    extract_markdown_book,
    validate_and_decode_markdown_bytes,
)
from app.ingest.notes_resolver import resolve_page_notes
from app.ingest.page_geometry import detect_horizontal_rules_batch
from app.ingest.pdf_extractor import extract_pdf_book
from app.ingest.reflow import build_epub_reflow_page, build_reflow_page
from app.ingest.segments import (
    build_segments_document,
    compute_source_revision,
    index_segments_by_page_block,
)
from app.ingest.toc_filter import effective_toc, flatten_toc_nodes
from app.pipelines.content_refresh import (
    collect_changed_segment_ids,
    expected_segments_revision,
    mark_stale_alignments,
)
from app.pipelines.ocr_book import is_ocr_active_for_page, transcript
from app.pipelines.page_ocr import read_cached
from app.schemas.bookpack import (
    BookManifest,
    LibraryBookItem,
    PageData,
    ReadingState,
    ReflowBlock,
    ReflowOverlayInfo,
    ReflowPage,
    TocDocument,
)
from app.routers.prelude import is_running, visible_status
from app.storage.health_journal import HealthJournal
from app.storage.pack_store import (
    IMPORT_LOCK,
    ZIP_LIMIT,
    BackupConflict,
    EditionNotFound,
    InvalidEditionId,
    PackStore,
    ProgressBlocked,
    utc_now_iso,
    validate_book_id,
)

router = APIRouter(prefix="/api/v1/books", tags=["books"])


def get_store(settings: Settings = Depends(get_settings)) -> PackStore:
    return PackStore(settings)


class ImportBookRequest(BaseModel):
    abs_path: str
    profile: Literal["auto", "article", "monograph"] = "auto"
    title_override: str | None = None


class ImportBookResponse(BaseModel):
    book_id: str
    already_exists: bool
    manifest: BookManifest


class SearchHit(BaseModel):
    ocr: OcrSource | None = None
    phrase: str | None = None
    page_num: int
    page_label: str
    chapter_node_id: str | None = None
    snippet: str
    bbox: list[float] | None = None
    source_kind: Literal["pdf", "overlay_mapped", "overlay_unmapped", "epub", "markdown"] | None = None


@router.get("", response_model=list[LibraryBookItem])
def list_books(store: PackStore = Depends(get_store)) -> list[LibraryBookItem]:
    items = store.list_books()
    for item in items:
        item.prelude_status = visible_status(item.book_id, item.prelude_status)
    return items


def _import_error(error: OSError) -> HTTPException:
    if error.errno == errno.ENOSPC or getattr(error, "winerror", None) == 112:
        return HTTPException(507, "书库磁盘空间不足。请清理空间，或改用路径导入。")
    return HTTPException(409, "无法读写本地文件。请检查下载状态、文件占用和书库权限。")


@router.post("/import", response_model=ImportBookResponse)
def import_book(req: ImportBookRequest, store: PackStore = Depends(get_store)) -> ImportBookResponse:
    raw = req.abs_path.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1]
    try:
        try:
            path = reject_symlink_path(Path(raw), "不允许通过符号链接导入原书。")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if is_inside_bookpack(path, store.root):
            raise HTTPException(409, "不允许将书包内部文件作为外部原书导入。")
        if not path.is_file():
            raise HTTPException(404, "文件不存在，请检查本地路径。")
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            book, reused = import_pdf(store, path, local_digest(path), req.profile, req.title_override)
        elif suffix == ".epub":
            book, reused = import_epub(store, path, local_digest(path), req.profile, req.title_override)
        elif suffix in {".md", ".markdown"}:
            book, reused = import_markdown(store, path, local_digest(path), req.profile, req.title_override)
        else:
            raise HTTPException(400, "当前仅支持导入 .pdf、.epub 或 .md 文件")
    except OSError as exc:
        raise _import_error(exc) from exc
    return ImportBookResponse(book_id=book.book_id, already_exists=reused, manifest=book)


def _require_local(request: Request) -> None:
    headers = request.headers
    local = {"127.0.0.1", "localhost", "::1"}
    origin = headers.get("origin")
    if request.url.hostname not in local or (origin and urlsplit(origin).hostname not in local):
        raise HTTPException(403, "文件选择和拖放仅限本机使用。")


@router.post("/reading-sample", response_model=ImportBookResponse)
def reading_sample(request: Request, store: PackStore = Depends(get_store)) -> ImportBookResponse:
    from app.ingest.reading_sample import GUIDE, TITLE, write_sample
    _require_local(request)
    try:
        with tempfile.TemporaryDirectory(prefix=".upload-", dir=store.root) as tmp:
            path = Path(tmp) / "pdf" / "source.pdf"
            path.parent.mkdir()
            write_sample(path)
            book, reused = import_pdf(store, path, local_digest(path), "article", TITLE,
                                      filename=TITLE + ".pdf", starter_guide=GUIDE)
            return ImportBookResponse(book_id=book.book_id, already_exists=reused, manifest=book)
    except OSError as exc:
        raise _import_error(exc) from exc


@router.post("/import-file", response_model=ImportBookResponse)
async def import_file(request: Request, profile: Literal["auto", "article", "monograph"] = "auto",
                      store: PackStore = Depends(get_store)) -> ImportBookResponse:
    """Stream a single browser File to the local library without buffering the entire file."""
    _require_local(request)
    headers = request.headers
    content_type = headers.get("content-type", "").split(";")[0].lower()
    name = unquote(headers.get("x-pdf-name", ""))
    title = unquote(headers.get("x-book-title", "")).strip() or None
    is_epub = content_type == "application/epub+zip" or (
        content_type in {"application/octet-stream", ""} and name.lower().endswith(".epub")
    )
    is_md = content_type in {"text/markdown", "text/x-markdown", "text/plain"} and name.lower().endswith((".md", ".markdown")) or (
        content_type in {"application/octet-stream", ""} and name.lower().endswith((".md", ".markdown"))
    )
    if is_epub:
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+[.]epub', name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 EPUB 文件。")
    elif is_md:
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+[.](?:md|markdown)', name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 Markdown 文件。")
    else:
        if content_type != "application/pdf":
            raise HTTPException(415, "只接受 PDF、EPUB 或 Markdown 文件。")
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+[.]pdf', name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 PDF、EPUB 或 Markdown 文件。")
    length = headers.get("content-length", "")
    if not length.isdecimal() or not int(length):
        raise HTTPException(400, "文件为空或无法确定大小，请先下载到本地。")
    expected = int(length)
    digest = hashlib.sha256()
    received = 0
    try:
        if expected > shutil.disk_usage(store.root).free:
            raise HTTPException(507, "空间不足，无法保存本地副本。请改用路径导入。")
        ext = ".epub" if is_epub else (".md" if is_md else ".pdf")
        with tempfile.TemporaryDirectory(prefix=".upload-", dir=store.root) as tmp:
            path = Path(tmp) / "src" / f"source{ext}"
            path.parent.mkdir()
            with path.open("xb") as output:
                def append(chunk: bytes) -> None:
                    output.write(chunk)
                    digest.update(chunk)

                async for chunk in request.stream():
                    received += len(chunk)
                    if received > expected:
                        raise HTTPException(400, "文件大小不符，请重新选择。")
                    if chunk:
                        await run_in_threadpool(append, chunk)
                if received != expected:
                    raise HTTPException(400, "文件传输不完整，请重新选择。")
                output.flush()
                await run_in_threadpool(os.fsync, output.fileno())
            with path.open("rb") as source:
                head = source.read(8192 if is_md else 1024)
                if is_epub:
                    if not head.startswith(b"PK\x03\x04"):
                        raise HTTPException(422, "文件内容不是 EPUB，请检查文件格式。")
                    importer = import_epub
                elif is_md:
                    try:
                        validate_and_decode_markdown_bytes(path.read_bytes())
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from exc
                    importer = import_markdown
                else:
                    if b"%PDF-" not in head:
                        raise HTTPException(422, "文件内容不是 PDF，请检查文件格式。")
                    importer = import_pdf
            book, reused = await run_in_threadpool(
                importer, store, path, digest.hexdigest(), profile, title, filename=name,
            )
    except ClientDisconnect as exc:
        raise HTTPException(400, "文件传输已中断。") from exc
    except OSError as exc:
        raise _import_error(exc) from exc
    return ImportBookResponse(book_id=book.book_id, already_exists=reused, manifest=book)


@router.get("/{book_id}", response_model=BookManifest)
def get_book(book_id: str, store: PackStore = Depends(get_store)) -> BookManifest:
    try:
        manifest = store.get_manifest(book_id)
        state = manifest.prelude_state
        state.status = visible_status(book_id, state.status)
        return manifest
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{book_id}")
def delete_book(book_id: str, store: PackStore = Depends(get_store)) -> dict:
    """仅删除 .bookpack/ 伴生包，绝对不触碰原始 PDF 文件。"""
    if is_running(book_id):
        raise HTTPException(409, "请先暂停导读，再移除书包。")
    try:
        store.delete_pack(book_id)
    except (BackupConflict, ValueError) as exc:
        raise HTTPException(409, str(exc) if isinstance(exc, BackupConflict) else "请先检查书包清单。") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"deleted": True, "book_id": book_id}


@router.get("/{book_id}/export-pack")
def export_bookpack(
    book_id: str,
    background_tasks: BackgroundTasks,
    store: PackStore = Depends(get_store),
) -> FileResponse:
    try:
        name = store.pack_dir(book_id).name + ".zip"
    except ValueError as exc:
        raise HTTPException(422, "非法书包 ID") from exc
    return _export(store, [book_id], background_tasks, name)


class ExportPacksRequest(BaseModel):
    book_ids: list[str] = Field(min_length=1, max_length=50)


@router.post("/export-packs")
def export_packs(req: ExportPacksRequest, background_tasks: BackgroundTasks,
                 store: PackStore = Depends(get_store)) -> FileResponse:
    ids = list(dict.fromkeys(req.book_ids))
    try:
        for bid in ids:
            validate_book_id(bid)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _export(store, ids, background_tasks, "scholium-bookpacks-backup.zip")


@router.post("/import-pack")
async def import_pack(request: Request, store: PackStore = Depends(get_store)) -> list[dict]:
    _require_local(request)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/zip":
        raise HTTPException(415, "请上传 application/zip 书包备份")
    with tempfile.TemporaryDirectory(prefix="scholium-upload-") as tmp:
        path = Path(tmp) / "backup.zip"
        try:
            with path.open("wb") as dest:
                async for chunk in request.stream():
                    if dest.tell() + len(chunk) > ZIP_LIMIT:
                        raise HTTPException(413, "书包 ZIP 超过 200 MB")
                    dest.write(chunk)
            items = await run_in_threadpool(store.import_pack_zip, path)
            return [item.model_dump(include={"book_id", "title", "source_exists"}) for item in items]
        except BackupConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except ClientDisconnect as exc:
            raise HTTPException(400, "备份上传中断") from exc


def _export(store: PackStore, ids: list[str], background_tasks: BackgroundTasks, name: str) -> FileResponse:
    tmp = tempfile.TemporaryDirectory(prefix="scholium-export-")
    try:
        zip_path = store.export_packs_zip(ids, Path(tmp.name) / name)
        response = FileResponse(zip_path, media_type="application/zip", filename=name,
                                headers={"Cache-Control": "no-store"})
    except Exception as exc:
        tmp.cleanup()
        if isinstance(exc, BackupConflict):
            raise HTTPException(409, str(exc)) from exc
        if isinstance(exc, FileNotFoundError):
            raise HTTPException(404, "书包或其中的文件不存在，请刷新后重试。") from exc
        if isinstance(exc, (OSError, ValueError)):
            raise HTTPException(409, "未能完成备份，请检查书包、临时目录权限和可用空间。") from exc
        raise
    background_tasks.add_task(tmp.cleanup)
    return response


@router.get("/{book_id}/pdf")
def stream_pdf(
    book_id: str,
    request: Request,
    slot: Literal["primary", "companion"] = "primary",
    edition: str | None = Query(default=None),
    store: PackStore = Depends(get_store),
) -> Response:
    """支持 HTTP Range 的只读 PDF 流式输出（数百页大书秒开首屏）。"""
    try:
        manifest, resolved = store.resolve_edition(book_id, edition, slot=slot)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    doc_info = resolved.doc
    if doc_info.source_type != "pdf":
        raise HTTPException(status_code=400, detail="本书为流式电子书，无原版 PDF 页面")
    pdf_path = Path(doc_info.abs_path)
    if not pdf_path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"原始 PDF 已不存在或尚未本地下载: {pdf_path}",
        )

    try:
        check_source(manifest, edition_id=resolved.edition_id)
    except ChangedPDF as exc:
        raise HTTPException(
            409,
            detail="原始 PDF 已更新，请点击「同步最新 PDF」刷新本版本",
            headers={"X-Source-Issue": "pdf_changed"},
        ) from exc
    except (RepairConflict, OSError) as exc:
        raise HTTPException(409, "原 PDF 不可用或版本不符，请在书库中重新关联") from exc
    stat = pdf_path.stat()
    if is_placeholder(stat):
        raise HTTPException(409, "原始 PDF 尚未下载到本机")
    file_size = stat.st_size
    range_header = request.headers.get("range")
    encoded_name = quote(pdf_path.name)
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-cache",
        "Content-Disposition": f"inline; filename=\"document.pdf\"; filename*=UTF-8''{encoded_name}",
    }

    if not range_header:
        return FileResponse(
            path=str(pdf_path),
            media_type="application/pdf",
            headers=base_headers,
        )

    match = re.match(r"^bytes=(\d*)-(\d*)$", range_header.strip())
    if not match:
        raise HTTPException(
            status_code=416,
            detail="Invalid Range header",
            headers={"Content-Range": f"bytes */{file_size}"},
        )
    start_s, end_s = match.groups()
    if start_s == "" and end_s == "":
        raise HTTPException(
            status_code=416,
            detail="Empty Range header",
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    if start_s == "":
        suffix_len = int(end_s)
        start = max(0, file_size - suffix_len)
        end = file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1

    if start >= file_size or end < start:
        raise HTTPException(
            status_code=416,
            detail="Range Not Satisfiable",
            headers={"Content-Range": f"bytes */{file_size}"},
        )
    end = min(end, file_size - 1)
    length = end - start + 1

    def iter_range(chunk_size: int = 256 * 1024):
        with pdf_path.open("rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(chunk_size, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        iter_range(),
        status_code=206,
        media_type="application/pdf",
        headers={
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(length),
        },
    )


@router.get("/{book_id}/toc", response_model=TocDocument)
def get_toc(
    book_id: str,
    slot: Literal["primary", "companion"] = "primary",
    edition: str | None = Query(default=None),
    overlay: bool = Query(default=False),
    store: PackStore = Depends(get_store),
) -> TocDocument:
    try:
        if edition is not None:
            _, resolved = store.resolve_edition(book_id, edition, slot=slot)
            target_slot = resolved.edition_id
            doc = resolved.doc
        else:
            manifest = store.get_manifest(book_id)
            target_slot = slot
            doc = manifest.primary_doc if slot == "primary" else (manifest.companion_doc or manifest.primary_doc)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if (
        overlay
        and doc is not None
        and doc.source_type == "pdf"
        and doc.reflow_overlay is not None
        and not doc.reflow_overlay.page_mapped
    ):
        try:
            ov_doc = store.get_overlay_pages(
                book_id,
                slot=target_slot,
                expected_source_sha256=doc.sha256,
                expected_page_count=doc.reflow_overlay.page_count,
            )
        except ValueError as exc:
            raise HTTPException(409, "精排覆盖层校验失败，请重新绑定或解绑。") from exc
        if ov_doc is not None:
            md_toc = build_toc_from_pages_doc(ov_doc, doc_slot=target_slot)
            if md_toc.nodes:
                return md_toc
    return store.get_toc(book_id, slot=target_slot)


@router.post("/{book_id}/reparse-toc", response_model=TocDocument)
async def reparse_toc(
    book_id: str,
    edition: str = Query(default="primary"),
    scan_toc_ocr: bool = Query(default=False),
    engine: str | None = Query(default=None),
    language: str | None = Query(default=None),
    store: PackStore = Depends(get_store),
) -> TocDocument:
    """只读重解析原 PDF 目录或扫描版 OCR 目录（绝不修改原 PDF、已生成导读、对话线程与高亮）。"""
    try:
        manifest, resolved = store.resolve_edition(book_id, edition)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    target_slot = resolved.edition_id
    doc = resolved.doc

    try:
        check_source(manifest, edition_id=target_slot, fresh=True)
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc

    if scan_toc_ocr or not doc.has_text_layer:
        from app.pipelines.ocr_toc import rebuild_ocr_toc

        try:
            ocr_res = await run_in_threadpool(
                rebuild_ocr_toc,
                store,
                book_id,
                target_slot,
                scan_front_pages=scan_toc_ocr,
                engine=engine,
                language=language,
            )
            return ocr_res.toc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"重建扫描版目录失败: {exc}") from exc

    if target_slot != "primary":
        # Non-primary text-layer edition: run extraction for that file without touching primary pages
        src_path = check_source(manifest, edition_id=target_slot, fresh=True)
        try:
            ed_extractor = (
                extract_epub_book
                if doc.source_type == "epub"
                else (extract_markdown_book if doc.source_type == "markdown" else extract_pdf_book)
            )
            extracted = await run_in_threadpool(
                ed_extractor,
                src_path,
                profile=manifest.profile,
                title_override=resolved.label,
            )
            if isinstance(extracted, tuple):
                extracted = extracted[0]
            ed_toc = extracted.toc.model_copy(update={"doc_slot": target_slot})
            eff_toc, _ = effective_toc(ed_toc, doc.page_count)
            if not eff_toc.nodes:
                from app.pipelines.ocr_toc import rebuild_ocr_toc

                ocr_res = await run_in_threadpool(
                    rebuild_ocr_toc,
                    store,
                    book_id,
                    target_slot,
                    scan_front_pages=False,
                )
                return ocr_res.toc
            store.save_toc(book_id, ed_toc, slot=target_slot)
            for entry in manifest.editions:
                if entry.edition_id == target_slot:
                    entry.doc.toc_source = extracted.manifest.primary_doc.toc_source
                    entry.doc.extracted_at = extracted.manifest.primary_doc.extracted_at
                    entry.updated_at = utc_now_iso()
                    break
            store.save_manifest(manifest)
            return ed_toc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"重解析目录失败: {exc}") from exc

    notes_by_page = None
    src_path = check_source(manifest, fresh=True)
    try:
        if manifest.primary_doc.source_type == "epub":
            extracted, notes_by_page = await run_in_threadpool(
                extract_epub_book,
                src_path,
                profile=manifest.profile,
                title_override=manifest.title,
            )
        elif manifest.primary_doc.source_type == "markdown":
            extracted, notes_by_page = await run_in_threadpool(
                extract_markdown_book,
                src_path,
                profile=manifest.profile,
                title_override=manifest.title,
            )
        else:
            extracted = await run_in_threadpool(
                extract_pdf_book,
                src_path,
                profile=manifest.profile,
                title_override=manifest.title,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"重解析目录失败: {exc}") from exc

    old_smap = store.get_structure_map(book_id)
    new_smap = extracted.structure_map
    if (
        manifest.prelude_state.status == "ready"
        and old_smap.book_summary
        and "尚未生成导读总纲" not in old_smap.book_summary
    ):
        new_smap.book_summary = old_smap.book_summary

    store.save_toc(book_id, extracted.toc, slot="primary")
    store.save_pages(book_id, extracted.pages, slot="primary")
    if notes_by_page is not None:
        store.save_notes(book_id, notes_by_page, slot="primary")
    store.save_structure_map(book_id, new_smap)

    manifest.primary_doc.textless_pages = extracted.manifest.primary_doc.textless_pages
    manifest.primary_doc.has_text_layer = extracted.manifest.primary_doc.has_text_layer
    manifest.primary_doc.toc_source = extracted.manifest.primary_doc.toc_source
    manifest.primary_doc.extracted_at = extracted.manifest.primary_doc.extracted_at
    store.save_manifest(manifest)

    prev_segments = store.get_segments(book_id, "primary")
    if prev_segments is not None:
        rebuilt = build_segments_document(
            "primary",
            manifest.primary_doc,
            extracted.pages,
            extracted.toc,
            pack_dir=store.pack_dir(book_id),
            prev_doc=prev_segments,
        )
        store.save_segments(book_id, rebuilt, "primary")

    eff_primary, _ = effective_toc(extracted.toc, manifest.primary_doc.page_count)
    if not eff_primary.nodes:
        from app.pipelines.ocr_toc import rebuild_ocr_toc

        ocr_res = await run_in_threadpool(
            rebuild_ocr_toc, store, book_id, "primary", scan_front_pages=False
        )
        if ocr_res.toc.nodes:
            return ocr_res.toc

    return extracted.toc


@router.get("/{book_id}/pages/{page_num}", response_model=PageData)
def get_page(
    book_id: str,
    page_num: int,
    slot: Literal["primary", "companion"] = "primary",
    edition: str | None = Query(default=None),
    store: PackStore = Depends(get_store),
) -> PageData:
    try:
        target_slot = slot
        if edition is not None:
            _, resolved = store.resolve_edition(book_id, edition, slot=slot)
            target_slot = resolved.edition_id
        pages_doc = store.get_pages_readonly(book_id, slot=target_slot)
    except InvalidEditionId as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, "逐页文本不可用，请先修复") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if page_num < 1 or page_num > pages_doc.page_count:
        raise HTTPException(
            status_code=404, detail=f"页码越界: {page_num}（全书共 {pages_doc.page_count} 页）"
        )
    return pages_doc.pages[page_num - 1]


@router.get("/{book_id}/reflow", response_model=list[ReflowPage])
def get_reflow_pages(
    book_id: str,
    start: int = Query(default=1, ge=1),
    end: int = Query(default=20, ge=1),
    slot: Literal["primary", "companion"] = "primary",
    edition: str | None = Query(default=None),
    store: PackStore = Depends(get_store),
    response: Response = None,  # type: ignore[assignment]
) -> list[ReflowPage]:
    """基于已提取页面块与目录做只读几何语义重排，绝不改写原始书包。"""
    try:
        if edition is not None:
            manifest, resolved = store.resolve_edition(book_id, edition, slot=slot)
            target_slot = resolved.edition_id
            doc_info = resolved.doc
        else:
            manifest = store.get_manifest(book_id)
            target_slot = slot
            doc_info = manifest.primary_doc if slot == "primary" else manifest.companion_doc
        pages_doc = store.get_pages_readonly(book_id, slot=target_slot)
        toc = store.get_toc(book_id, slot=target_slot)
    except InvalidEditionId as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, "逐页文本不可用，请先修复") from exc

    if response is not None:
        response.headers["Cache-Control"] = "private, no-store"
    total = pages_doc.page_count
    if pages_doc.doc_slot != target_slot or total != len(pages_doc.pages):
        raise HTTPException(409, "逐页文本缺页或文档槽位错误")
    if total <= 0:
        return []
    safe_start = max(1, min(start, total))
    safe_end = min(total, max(safe_start, min(end, safe_start + 29)))

    eff_toc, _ = effective_toc(toc, total)
    flat_toc = flatten_toc_nodes(eff_toc.nodes)
    toc_by_id = {n.node_id: n.title for n in flat_toc}
    titles_by_page: dict[int, set[str]] = {}
    for node in flat_toc:
        titles_by_page.setdefault(node.start_page, set()).add(node.title)

    pack_dir = store.pack_dir(book_id)
    ocr_root = store.ocr_root(book_id, target_slot)
    is_structured = bool(doc_info and doc_info.source_type in ("epub", "markdown"))
    overlay_info = doc_info.reflow_overlay if (doc_info and not is_structured) else None
    try:
        overlay_doc = (
            store.get_overlay_pages(
                book_id,
                slot=target_slot,
                expected_source_sha256=doc_info.sha256,
                expected_page_count=overlay_info.page_count,
            )
            if (overlay_info is not None and doc_info is not None)
            else None
        )
    except ValueError as exc:
        raise HTTPException(409, "精排覆盖层校验失败，请重新绑定或解绑。") from exc
    overlay_notes = store.get_overlay_notes(book_id, slot=target_slot) if overlay_doc is not None else {}
    stored_notes = store.get_notes(book_id, slot=target_slot) if is_structured else {}
    scanned = set(doc_info.textless_pages) if doc_info else set()
    has_text_layer = doc_info.has_text_layer if doc_info else True
    source_sha256 = doc_info.sha256 if doc_info else ""

    seg_doc = store.get_segments(book_id, target_slot)
    expected_rev = (
        expected_segments_revision(store, book_id, target_slot, doc_info, eff_toc)
        if (seg_doc is not None and doc_info is not None)
        else None
    )
    by_reflow, by_source = (
        index_segments_by_page_block(seg_doc) if seg_doc is not None else ({}, {})
    )

    def _attach_segments(pnum: int, reflowed: ReflowPage) -> None:
        if seg_doc is None:
            return
        revision_ok = True
        if doc_info is not None:
            if seg_doc.source_sha256 and seg_doc.source_sha256 != doc_info.sha256:
                revision_ok = False
            elif expected_rev is not None and seg_doc.source_revision != expected_rev:
                revision_ok = False
        if not revision_ok:
            return
        for blk in reflowed.blocks:
            hit = by_reflow.get((pnum, blk.block_id))
            if hit is None and blk.source_block_ids:
                hit = by_source.get((pnum, tuple(blk.source_block_ids)))
            if hit is not None:
                blk.segment_id, blk.fragment_index, blk.fragment_count = hit

    # Unmapped markdown overlay uses its own virtual pagination directly.
    if overlay_doc is not None and overlay_info is not None and not overlay_info.page_mapped:
        ov_total = overlay_doc.page_count
        if ov_total <= 0 or start > ov_total:
            return []
        ov_start = max(1, start)
        ov_end = min(ov_total, max(ov_start, min(end, ov_start + 29)))
        out_ov: list[ReflowPage] = []
        for pnum in range(ov_start, ov_end + 1):
            ov_pg = overlay_doc.pages[pnum - 1]
            ch_title = toc_by_id.get(ov_pg.chapter_node_id or "") if flat_toc else None
            if not ch_title:
                matching = [n for n in flat_toc if n.start_page <= pnum <= n.end_page]
                if matching:
                    ch_title = max(matching, key=lambda n: n.level).title
            reflowed = build_epub_reflow_page(ov_pg, chapter_title=ch_title)
            reflowed.from_overlay = True
            _attach_segments(pnum, reflowed)
            reflowed.notes = resolve_page_notes(
                book_id=book_id,
                source_sha256=source_sha256,
                page_num=pnum,
                reflow_blocks=reflowed.blocks,
                pages_doc=overlay_doc,
                toc=eff_toc,
                stored_epub_notes=overlay_notes.get(pnum),
                all_epub_notes=overlay_notes or None,
            )
            out_ov.append(reflowed)
        return out_ov

    def resolve_page(page_num: int) -> tuple[PageData, str, str | None]:
        raw = pages_doc.pages[page_num - 1]
        if raw.page_num != page_num:
            raise HTTPException(409, "逐页文本页序异常")
        if not is_structured and doc_info:
            rec = read_cached(ocr_root, doc_info.sha256, page_num)
            if is_ocr_active_for_page(
                doc_info, page_num, rec, has_native_blocks=bool(raw.blocks)
            ):
                assert rec is not None
                meta = source(rec)
                tr_page = transcript(rec, total).pages[0]
                src = "ocr_reviewed" if meta.quality == "reviewed" else "ocr_machine"
                merged = raw.model_copy(update={"text": tr_page.text, "blocks": tr_page.blocks})
                return merged, src, meta.revision
            if not raw.blocks:
                return raw, "scan_only", None
        if not raw.blocks:
            return raw, "scan_only", None
        return raw, "native", None

    pdf_geom_path = (
        doc_info.abs_path
        if (doc_info is not None and not is_structured and doc_info.source_type == "pdf" and doc_info.abs_path)
        else None
    )
    rules_by_page: dict[int, list[tuple[float, float, float]]] = {}
    if pdf_geom_path:
        rule_pages = list(range(max(1, safe_start - 1), safe_end + 1))
        rules_by_page = detect_horizontal_rules_batch(pdf_geom_path, rule_pages)

    prev_mid = False
    prev_role = "body"
    if not is_structured and safe_start > 1:
        prev_raw, prev_src, prev_rev = resolve_page(safe_start - 1)
        prev_rp, prev_mid = build_reflow_page(
            prev_raw,
            toc_titles_on_page=titles_by_page.get(safe_start - 1),
            source=prev_src,
            ocr_revision=prev_rev,
            horizontal_rules=rules_by_page.get(safe_start - 1) if pdf_geom_path else None,
        )
        prev_role = next((b.kind for b in reversed(prev_rp.blocks) if b.kind != "footnote"), "body")

    out: list[ReflowPage] = []
    for pnum in range(safe_start, safe_end + 1):
        pg, src, rev = resolve_page(pnum)
        ch_title = toc_by_id.get(pg.chapter_node_id or "") if flat_toc else None
        if not ch_title:
            matching = [n for n in flat_toc if n.start_page <= pnum <= n.end_page]
            if matching:
                ch_title = max(matching, key=lambda n: n.level).title
        use_overlay_pg = (
            overlay_doc is not None
            and pnum <= len(overlay_doc.pages)
            and bool(overlay_doc.pages[pnum - 1].blocks)
        )
        if is_structured:
            reflowed = build_epub_reflow_page(pg, chapter_title=ch_title)
        elif use_overlay_pg and overlay_doc is not None:
            reflowed = build_epub_reflow_page(overlay_doc.pages[pnum - 1], chapter_title=ch_title)
            reflowed.from_overlay = True
            prev_mid = False
            prev_role = next((b.kind for b in reversed(reflowed.blocks) if b.kind != "footnote"), "body")
        else:
            reflowed, prev_mid = build_reflow_page(
                pg,
                chapter_title=ch_title,
                toc_titles_on_page=titles_by_page.get(pnum),
                prev_ended_mid_sentence=prev_mid,
                prev_ended_role=prev_role,
                source=src,
                ocr_revision=rev,
                horizontal_rules=rules_by_page.get(pnum) if pdf_geom_path else None,
            )
            prev_role = next((b.kind for b in reversed(reflowed.blocks) if b.kind != "footnote"), "body")
        _attach_segments(pnum, reflowed)
        eff_notes = overlay_notes if use_overlay_pg else stored_notes
        eff_pages_doc = overlay_doc if use_overlay_pg and overlay_doc is not None else pages_doc
        reflowed.notes = resolve_page_notes(
            book_id=book_id,
            source_sha256=source_sha256,
            page_num=pnum,
            reflow_blocks=reflowed.blocks,
            pages_doc=eff_pages_doc,
            toc=eff_toc,
            stored_epub_notes=eff_notes.get(pnum),
            all_epub_notes=eff_notes or None,
        )
        out.append(reflowed)
    return out


@router.get("/{book_id}/search", response_model=list[SearchHit])
def search_book(
    book_id: str,
    q: str = Query(..., min_length=1),
    limit: int = Query(default=40, ge=1, le=200),
    slot: Literal["primary", "companion"] = "primary",
    edition: str | None = Query(default=None),
    store: PackStore = Depends(get_store),
) -> list[SearchHit]:
    try:
        if edition is not None:
            manifest, resolved = store.resolve_edition(book_id, edition, slot=slot)
            target_slot = resolved.edition_id
            doc = resolved.doc
        else:
            manifest = store.get_manifest(book_id)
            target_slot = slot
            doc = manifest.primary_doc if slot == "primary" else (manifest.companion_doc or manifest.primary_doc)
        pages_doc = store.get_pages_readonly(book_id, slot=target_slot)
    except InvalidEditionId as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, "逐页文本不可用，请先修复") from exc
    query = q.strip()
    if not query:
        return []
    q_lower = query.lower()
    terms = [t for t in q_lower.split() if t]
    hits: list[SearchHit] = []

    root = store.ocr_root(book_id, target_slot)
    scanned = set(doc.textless_pages)
    needle = fold_text(query).lower()
    overlay_info = doc.reflow_overlay if doc.source_type == "pdf" else None
    try:
        overlay_search_doc = (
            store.get_overlay_pages(
                book_id,
                slot=target_slot,
                expected_source_sha256=doc.sha256,
                expected_page_count=overlay_info.page_count,
            )
            if overlay_info is not None
            else None
        )
    except ValueError as exc:
        raise HTTPException(409, "精排覆盖层校验失败，请重新绑定或解绑。") from exc
    is_unmapped_overlay = bool(overlay_search_doc is not None and overlay_info is not None and not overlay_info.page_mapped)
    iter_pages = overlay_search_doc.pages if is_unmapped_overlay and overlay_search_doc is not None else pages_doc.pages
    for page in iter_pages:
        active_search_page = page
        using_overlay_page = is_unmapped_overlay
        if (
            not is_unmapped_overlay
            and overlay_search_doc is not None
            and 1 <= page.page_num <= len(overlay_search_doc.pages)
            and overlay_search_doc.pages[page.page_num - 1].blocks
        ):
            active_search_page = overlay_search_doc.pages[page.page_num - 1]
            using_overlay_page = True
        if not using_overlay_page and doc.source_type not in ("epub", "markdown") and needle:
            cached_ocr_rec = read_cached(root, doc.sha256, page.page_num)
            if is_ocr_active_for_page(
                doc, page.page_num, cached_ocr_rec, has_native_blocks=bool(active_search_page.blocks)
            ) or not doc.has_text_layer or page.page_num in scanned:
                hit = match_page(root, doc.sha256, page.page_num, needle)
                if hit:
                    record, snippet, box = hit
                    hits.append(SearchHit(page_num=page.page_num, page_label=page.page_label,
                                          chapter_node_id=page.chapter_node_id, phrase=query,
                                          snippet=snippet, bbox=box, ocr=source(record),
                                          source_kind="pdf"))
                    if len(hits) >= limit:
                        return hits
                continue
        for blk in active_search_page.blocks:
            if blk.kind == "header_footer":
                continue
            txt_lower = blk.text.lower()
            matched_pos = txt_lower.find(q_lower)
            if matched_pos == -1 and len(terms) > 1:
                if all(t in txt_lower for t in terms):
                    matched_pos = txt_lower.find(terms[0])
            if matched_pos != -1:
                start = max(0, matched_pos - 45)
                end = min(len(blk.text), matched_pos + 120)
                snippet = blk.text[start:end].replace("\n", " ").strip()
                if start > 0:
                    snippet = "…" + snippet
                if end < len(blk.text):
                    snippet = snippet + "…"
                hit_source_kind: Literal["pdf", "overlay_mapped", "overlay_unmapped", "epub", "markdown"]
                if using_overlay_page:
                    hit_source_kind = "overlay_unmapped" if is_unmapped_overlay else "overlay_mapped"
                elif doc.source_type == "markdown":
                    hit_source_kind = "markdown"
                elif doc.source_type == "epub":
                    hit_source_kind = "epub"
                else:
                    hit_source_kind = "pdf"
                hits.append(
                    SearchHit(
                        page_num=active_search_page.page_num,
                        page_label=active_search_page.page_label,
                        chapter_node_id=active_search_page.chapter_node_id,
                        snippet=snippet,
                        bbox=blk.bbox,
                        source_kind=hit_source_kind,
                    )
                )
                if len(hits) >= limit:
                    return hits
    return hits


class ReadingStatus(ReadingState):
    progress_blocked: bool = False


@router.get("/{book_id}/reading-state", response_model=ReadingStatus)
def get_reading_state(book_id: str, store: PackStore = Depends(get_store)) -> ReadingStatus:
    try:
        store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        return ReadingStatus(**store.get_reading_state(book_id).model_dump())
    except ProgressBlocked:
        return ReadingStatus(progress_blocked=True)


@router.patch("/{book_id}/reading-state", response_model=ReadingState)
def update_reading_state(
    book_id: str,
    state: ReadingState,
    store: PackStore = Depends(get_store),
) -> ReadingState:
    try:
        store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    try:
        return store.save_reading_state(book_id, state)
    except ProgressBlocked as exc:
        raise HTTPException(409, "原进度暂时无法读取，已暂停进度保存。请检查文件同步和备份。") from exc


@router.post("/{book_id}/citations/reverify")
def reverify_citations(book_id: str, store: PackStore = Depends(get_store)) -> dict[str, int]:
    """Rebuild PDF locations locally, without LLM calls or source-file changes."""
    try:
        source = store.get_prelude_bundle(book_id)
        index = CitationIndex(store, book_id, force=True)
        return index.reverify(source, store.get_threads(book_id))
    except FileNotFoundError as exc:
        raise HTTPException(404, "未找到书包或逐页文本，无法重新核验") from exc
    except ValueError as exc:
        raise HTTPException(422, "书包数据格式异常，无法重新核验") from exc
    except OSError as exc:
        raise HTTPException(500, "无法读取书包或保存定位缓存") from exc


@router.get("/{book_id}/text-health")
def text_health(
    book_id: str,
    edition: str = Query(default="primary"),
    store: PackStore = Depends(get_store),
) -> PageHealth:
    return inspect_pages(store, get_book(book_id, store), edition_id=edition)


@router.post("/{book_id}/refresh-source")
async def refresh_source(
    book_id: str,
    request: Request,
    edition: str = Query(default="primary"),
    store: PackStore = Depends(get_store),
) -> dict[str, object]:
    try:
        report = await run_in_threadpool(refresh_source_document, store, book_id, edition_id=edition)
        check = inspect_pages(store, store.get_manifest(book_id), edition_id=edition)
        if check.status != "ok" or check.source_error:
            raise RepairConflict(check.source_error or check.detail)
        if edition == "primary" and not request.app.state.library_health.stopping:
            HealthJournal(store.root).archive.resolve_book(book_id, utc_now_iso(), report)
        return report
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (FileNotFoundError, EditionNotFound) as exc:
        raise HTTPException(404, str(exc) or "缺少原始文件、书包清单或版本记录") from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc) or "原始文件提取或书包校验失败，原书包数据未替换") from exc
    except OSError as exc:
        raise HTTPException(500, "同步未完成，请检查本地文件权限和可用空间") from exc


@router.post("/{book_id}/replace-source-file")
async def replace_source_file(
    book_id: str,
    request: Request,
    edition: str = Query(default="primary"),
    store: PackStore = Depends(get_store),
) -> dict[str, object]:
    """Upload a revised PDF/EPUB copy and atomically refresh the target edition while preserving user assets."""
    _require_local(request)
    try:
        _, resolved = store.resolve_edition(book_id, edition)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (FileNotFoundError, EditionNotFound) as exc:
        raise HTTPException(404, str(exc) or "未找到目标书包或版本") from exc

    headers = request.headers
    content_type = headers.get("content-type", "").split(";")[0].lower()
    name = unquote(headers.get("x-pdf-name", ""))
    is_epub = content_type == "application/epub+zip" or (
        content_type in {"application/octet-stream", ""} and name.lower().endswith(".epub")
    )
    is_md = content_type in {"text/markdown", "text/x-markdown", "text/plain"} and name.lower().endswith((".md", ".markdown")) or (
        content_type in {"application/octet-stream", ""} and name.lower().endswith((".md", ".markdown"))
    )
    if is_epub:
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+[.]epub', name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 EPUB 文件。")
    elif is_md:
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+[.](?:md|markdown)', name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 Markdown 文件。")
    else:
        if content_type != "application/pdf":
            raise HTTPException(415, "只接受 PDF、EPUB 或 Markdown 文件。")
        if not re.fullmatch(r'[^/\\:\x00-\x1f]+[.]pdf', name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 PDF、EPUB 或 Markdown 文件。")

    expected_type = resolved.doc.source_type
    upload_type = "epub" if is_epub else ("markdown" if is_md else "pdf")
    if upload_type != expected_type:
        raise HTTPException(422, f"文件格式与当前版本不一致（当前为 {expected_type.upper()}），请上传同格式新版原件。")

    length = headers.get("content-length", "")
    if not length.isdecimal() or not int(length):
        raise HTTPException(400, "文件为空或无法确定大小，请先下载到本地。")
    expected = int(length)
    digest = hashlib.sha256()
    received = 0
    created = False
    destination: Path | None = None
    try:
        if expected > shutil.disk_usage(store.root).free:
            raise HTTPException(507, "空间不足，无法保存本地副本。请改用路径导入。")
        ext = ".epub" if is_epub else (".md" if is_md else ".pdf")
        with tempfile.TemporaryDirectory(prefix=".replace-", dir=store.root) as tmp:
            path = Path(tmp) / "src" / f"source{ext}"
            path.parent.mkdir()
            with path.open("xb") as output:
                def append(chunk: bytes) -> None:
                    output.write(chunk)
                    digest.update(chunk)

                async for chunk in request.stream():
                    received += len(chunk)
                    if received > expected:
                        raise HTTPException(400, "文件大小不符，请重新选择。")
                    if chunk:
                        await run_in_threadpool(append, chunk)
                if received != expected:
                    raise HTTPException(400, "文件传输不完整，请重新选择。")
                output.flush()
                await run_in_threadpool(os.fsync, output.fileno())
            with path.open("rb") as source:
                head = source.read(8192 if is_md else 1024)
                if is_epub:
                    if not head.startswith(b"PK\x03\x04"):
                        raise HTTPException(422, "文件内容不是 EPUB，请检查文件格式。")
                elif is_md:
                    if b"\x00" in head:
                        raise HTTPException(422, "文件内容不是有效的 Markdown 文本。")
                else:
                    if b"%PDF-" not in head:
                        raise HTTPException(422, "文件内容不是 PDF，请检查文件格式。")
            digest_hex = digest.hexdigest()
            destination = store.local_source(digest_hex, ext)
            created = await run_in_threadpool(_publish_pdf, path, destination, digest_hex)
            report = await run_in_threadpool(
                refresh_source_document,
                store,
                book_id,
                edition_id=edition,
                replacement_path=destination,
            )
            check = inspect_pages(store, store.get_manifest(book_id), edition_id=edition)
            if check.status != "ok" or check.source_error:
                raise RepairConflict(check.source_error or check.detail)
            if edition == "primary" and not request.app.state.library_health.stopping:
                HealthJournal(store.root).archive.resolve_book(book_id, utc_now_iso(), report)
            return report
    except ClientDisconnect as exc:
        raise HTTPException(400, "文件传输已中断。") from exc
    except RepairConflict as exc:
        if created and destination is not None:
            try:
                destination.unlink(missing_ok=True)
                if destination.parent.exists() and not any(destination.parent.iterdir()):
                    destination.parent.rmdir()
            except OSError:
                pass
        raise HTTPException(409, str(exc)) from exc
    except (FileNotFoundError, EditionNotFound) as exc:
        if created and destination is not None:
            try:
                destination.unlink(missing_ok=True)
                if destination.parent.exists() and not any(destination.parent.iterdir()):
                    destination.parent.rmdir()
            except OSError:
                pass
        raise HTTPException(404, str(exc) or "缺少原始文件、书包清单或版本记录") from exc
    except (ValueError, RuntimeError) as exc:
        if created and destination is not None:
            try:
                destination.unlink(missing_ok=True)
                if destination.parent.exists() and not any(destination.parent.iterdir()):
                    destination.parent.rmdir()
            except OSError:
                pass
        raise HTTPException(422, str(exc) or "新版原件解析或校验失败，原书包数据未替换") from exc
    except HTTPException:
        if created and destination is not None:
            try:
                destination.unlink(missing_ok=True)
                if destination.parent.exists() and not any(destination.parent.iterdir()):
                    destination.parent.rmdir()
            except OSError:
                pass
        raise
    except OSError as exc:
        if created and destination is not None:
            try:
                destination.unlink(missing_ok=True)
                if destination.parent.exists() and not any(destination.parent.iterdir()):
                    destination.parent.rmdir()
            except OSError:
                pass
        raise HTTPException(500, "替换未完成，请检查本地文件权限和可用空间") from exc


@router.post("/{book_id}/repair-text")
def repair_text(book_id: str, request: Request, store: PackStore = Depends(get_store)) -> dict[str, int]:
    try:
        report = repair_pages(store, book_id)
        check = inspect_pages(store, store.get_manifest(book_id))
        if check.status != "ok" or check.source_error:
            raise RepairConflict(check.source_error or check.detail)
        if not request.app.state.library_health.stopping:
            HealthJournal(store.root).archive.resolve_book(book_id, utc_now_iso(), report)
        return report
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "缺少原始 PDF、书包清单或目录") from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, "原始 PDF 提取或书包校验失败，原逐页文本未替换") from exc
    except OSError as exc:
        raise HTTPException(500, "修复未完成，请检查本地文件权限和可用空间") from exc


class ReflowOverlayRequest(BaseModel):
    abs_path: str = Field(min_length=1)
    ignore_page_markers: bool = False


def _snapshot_files(paths: list[Path]) -> dict[Path, bytes | None]:
    snap: dict[Path, bytes | None] = {}
    for p in paths:
        snap[p] = p.read_bytes() if p.is_file() else None
    return snap


def _restore_files(snap: dict[Path, bytes | None]) -> None:
    for p, data in snap.items():
        if data is None:
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f".{p.name}.rollback.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, p)


def _apply_reflow_overlay(
    store: PackStore,
    book_id: str,
    edition_id: str,
    md_path: Path,
    *,
    display_filename: str | None = None,
    ignore_page_markers: bool = False,
) -> ReflowOverlayInfo:
    if is_inside_bookpack(md_path, store.root):
        raise HTTPException(409, "不允许将书包内部文件绑定为外部精排 Markdown。")
    with IMPORT_LOCK:
        manifest, resolved = store.resolve_edition(book_id, edition_id)
        doc = resolved.doc
        if doc.source_type != "pdf":
            raise HTTPException(422, "仅 PDF 版本支持绑定外部 Markdown 精排覆盖层。")
        if not md_path.is_file() or md_path.suffix.lower() not in {".md", ".markdown"}:
            raise HTTPException(404, "未找到有效的 .md 或 .markdown 文件。")
        if is_placeholder(md_path.stat()):
            raise HTTPException(409, "请先将该 Markdown 文件下载到本机。")
        try:
            overlay_doc, overlay_notes, md_sha, page_mapped = build_pdf_overlay_from_markdown(
                md_path,
                pdf_page_count=doc.page_count,
                doc_slot=resolved.edition_id,
                source_sha256=doc.sha256,
                ignore_page_markers=ignore_page_markers,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        info = ReflowOverlayInfo(
            abs_path=str(md_path),
            sha256=md_sha,
            filename=display_filename or md_path.name,
            page_count=overlay_doc.page_count,
            page_mapped=page_mapped,
            ignore_page_markers=ignore_page_markers,
            updated_at=utc_now_iso(),
        )
        updated_doc = doc.model_copy(update={"reflow_overlay": info})
        if resolved.edition_id == "primary":
            manifest.primary_doc = updated_doc
        elif resolved.edition_id == "companion":
            manifest.companion_doc = updated_doc
        else:
            for entry in manifest.editions:
                if entry.edition_id == resolved.edition_id:
                    entry.doc = updated_doc
                    entry.updated_at = info.updated_at
                    break

        prev_segments = store.get_segments(book_id, resolved.edition_id)
        pages_doc = store.get_pages(book_id, slot=resolved.edition_id)
        toc = store.get_toc(book_id, slot=resolved.edition_id)
        rebuilt = build_segments_document(
            resolved.edition_id,
            updated_doc,
            pages_doc,
            toc,
            pack_dir=store.pack_dir(book_id),
            ocr_root=store.ocr_root(book_id, resolved.edition_id),
            prev_doc=prev_segments,
            overlay_doc_override=overlay_doc,
            use_overlay_override=True,
        )

        edir = store.edition_dir(book_id, resolved.edition_id)
        tracked = [
            edir / "reflow_overlay_pages.json",
            edir / "reflow_overlay_notes.json",
            edir / "segments.json",
            store.pack_dir(book_id) / "manifest.json",
        ]
        backup = _snapshot_files(tracked)
        try:
            store.save_overlay_pages(book_id, overlay_doc, slot=resolved.edition_id)
            store.save_overlay_notes(book_id, overlay_notes, slot=resolved.edition_id)
            store.save_segments(book_id, rebuilt, resolved.edition_id)
            store.save_manifest(manifest)
        except Exception:
            _restore_files(backup)
            raise

    changed_ids = collect_changed_segment_ids(prev_segments, rebuilt)
    try:
        mark_stale_alignments(store, book_id, manifest, resolved.edition_id, rebuilt, changed_ids)
    except Exception:
        pass
    return info


@router.post("/{book_id}/reflow-overlay", response_model=ReflowOverlayInfo)
def attach_reflow_overlay(
    book_id: str,
    req: ReflowOverlayRequest,
    request: Request,
    edition: str = Query(default="primary"),
    store: PackStore = Depends(get_store),
) -> ReflowOverlayInfo:
    _require_local(request)
    raw = req.abs_path.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1]
    try:
        md_path = reject_symlink_path(Path(raw), "不允许通过符号链接绑定精排 Markdown。")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if is_inside_bookpack(md_path, store.root):
        raise HTTPException(409, "不允许将书包内部文件绑定为外部精排 Markdown。")
    try:
        return _apply_reflow_overlay(
            store,
            book_id,
            edition,
            md_path,
            ignore_page_markers=req.ignore_page_markers,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except OSError as exc:
        raise _import_error(exc) from exc


@router.post("/{book_id}/reflow-overlay-file", response_model=ReflowOverlayInfo)
async def upload_reflow_overlay_file(
    book_id: str,
    request: Request,
    edition: str = Query(default="primary"),
    ignore_page_markers: bool = Query(default=False),
    store: PackStore = Depends(get_store),
) -> ReflowOverlayInfo:
    _require_local(request)
    try:
        _, pre_resolved = store.resolve_edition(book_id, edition)
    except InvalidEditionId as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    if pre_resolved.doc.source_type != "pdf":
        raise HTTPException(422, "仅 PDF 版本支持绑定外部 Markdown 精排覆盖层。")
    headers = request.headers
    name = unquote(headers.get("x-pdf-name", ""))
    if not re.fullmatch(r"[^/\\:\x00-\x1f]+[.](?:md|markdown)", name, re.I) or len(name) > 255:
        raise HTTPException(400, "请选择单个有效的 Markdown 文件。")
    length = headers.get("content-length", "")
    if not length.isdecimal() or not int(length):
        raise HTTPException(400, "文件为空或无法确定大小。")
    expected = int(length)
    digest = hashlib.sha256()
    received = 0
    try:
        if expected > shutil.disk_usage(store.root).free:
            raise HTTPException(507, "空间不足，请改用本地路径绑定。")
        with tempfile.TemporaryDirectory(prefix=".ov-upload-", dir=store.root) as tmp:
            path = Path(tmp) / "src" / "source.md"
            path.parent.mkdir()
            with path.open("xb") as output:
                def append(chunk: bytes) -> None:
                    output.write(chunk)
                    digest.update(chunk)

                async for chunk in request.stream():
                    received += len(chunk)
                    if received > expected:
                        raise HTTPException(400, "文件大小不符。")
                    if chunk:
                        await run_in_threadpool(append, chunk)
                if received != expected:
                    raise HTTPException(400, "文件传输不完整。")
                output.flush()
                await run_in_threadpool(os.fsync, output.fileno())
            try:
                text_preview = validate_and_decode_markdown_bytes(path.read_bytes())
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if not text_preview.strip():
                raise HTTPException(422, "Markdown 精排底稿中未检测到可读正文内容。")
            digest_hex = digest.hexdigest()
            destination = store.local_source(digest_hex, ".md")
            existed_before = destination.exists()
            await run_in_threadpool(_publish_pdf, path, destination, digest_hex)
            try:
                return await run_in_threadpool(
                    _apply_reflow_overlay,
                    store,
                    book_id,
                    edition,
                    destination,
                    display_filename=name,
                    ignore_page_markers=ignore_page_markers,
                )
            except Exception:
                if not existed_before:
                    try:
                        destination.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
    except ClientDisconnect as exc:
        raise HTTPException(400, "文件传输已中断。") from exc
    except OSError as exc:
        raise _import_error(exc) from exc


@router.post("/{book_id}/reflow-overlay/refresh", response_model=ReflowOverlayInfo)
def refresh_reflow_overlay(
    book_id: str,
    edition: str = Query(default="primary"),
    store: PackStore = Depends(get_store),
) -> ReflowOverlayInfo:
    try:
        _, resolved = store.resolve_edition(book_id, edition)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    info = resolved.doc.reflow_overlay
    if info is None:
        raise HTTPException(404, "当前版本尚未绑定精排 Markdown。")
    try:
        md_path = reject_symlink_path(Path(info.abs_path), "不允许通过符号链接刷新精排 Markdown。")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if is_inside_bookpack(md_path, store.root):
        raise HTTPException(409, "不允许将书包内部文件绑定为外部精排 Markdown。")
    try:
        return _apply_reflow_overlay(
            store,
            book_id,
            resolved.edition_id,
            md_path,
            display_filename=info.filename or md_path.name,
            ignore_page_markers=info.ignore_page_markers,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except OSError as exc:
        raise _import_error(exc) from exc


@router.delete("/{book_id}/reflow-overlay")
def delete_reflow_overlay(
    book_id: str,
    edition: str = Query(default="primary"),
    store: PackStore = Depends(get_store),
) -> dict[str, object]:
    with IMPORT_LOCK:
        try:
            manifest, resolved = store.resolve_edition(book_id, edition)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        doc = resolved.doc
        updated_doc = doc.model_copy(update={"reflow_overlay": None})
        if resolved.edition_id == "primary":
            manifest.primary_doc = updated_doc
        elif resolved.edition_id == "companion":
            manifest.companion_doc = updated_doc
        else:
            for entry in manifest.editions:
                if entry.edition_id == resolved.edition_id:
                    entry.doc = updated_doc
                    entry.updated_at = utc_now_iso()
                    break

        prev_segments = store.get_segments(book_id, resolved.edition_id)
        pages_doc = store.get_pages(book_id, slot=resolved.edition_id)
        toc = store.get_toc(book_id, slot=resolved.edition_id)
        rebuilt = build_segments_document(
            resolved.edition_id,
            updated_doc,
            pages_doc,
            toc,
            pack_dir=store.pack_dir(book_id),
            ocr_root=store.ocr_root(book_id, resolved.edition_id),
            prev_doc=prev_segments,
            overlay_doc_override=None,
            use_overlay_override=True,
        )

        edir = store.edition_dir(book_id, resolved.edition_id)
        tracked = [
            edir / "reflow_overlay_pages.json",
            edir / "reflow_overlay_notes.json",
            edir / "segments.json",
            store.pack_dir(book_id) / "manifest.json",
        ]
        backup = _snapshot_files(tracked)
        try:
            store.delete_overlay(book_id, slot=resolved.edition_id)
            store.save_segments(book_id, rebuilt, resolved.edition_id)
            store.save_manifest(manifest)
        except Exception:
            _restore_files(backup)
            raise

    changed_ids = collect_changed_segment_ids(prev_segments, rebuilt)
    try:
        mark_stale_alignments(store, book_id, manifest, resolved.edition_id, rebuilt, changed_ids)
    except Exception:
        pass
    return {"detached": True, "edition_id": resolved.edition_id}
