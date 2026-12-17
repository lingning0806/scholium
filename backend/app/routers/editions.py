"""Multi-edition attachment, inspection, deletion, and persistent segment routes."""
from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.config import Settings, get_settings
from app.ingest.book_import import _publish_pdf, local_digest
from app.ingest.epub_extractor import extract_epub_book
from app.ingest.pdf_extractor import extract_pdf_book
from app.ingest.segments import build_segments_document
from app.pipelines.page_repair import RepairConflict
from app.routers.books import _import_error, _require_local, get_store
from app.schemas.alignment import AlignmentFile
from app.schemas.bookpack import BookManifest, EditionEntry, EditionSummary
from app.schemas.segments import SegmentsDocument
from app.storage.pack_store import (
    IMPORT_LOCK,
    PackStore,
    default_short_label,
    utc_now_iso,
    validate_edition_id,
)

router = APIRouter(prefix="/api/v1/books", tags=["editions"])


class AttachEditionRequest(BaseModel):
    path: str = Field(min_length=1)
    label: str = Field(min_length=1, max_length=120)
    short_label: str = Field(min_length=1, max_length=16)
    edition_id: str | None = None
    language: str | None = Field(default=None, max_length=24)
    translator: str | None = Field(default=None, max_length=120)
    year: int | None = None


class AttachEditionResponse(BaseModel):
    edition: EditionSummary
    manifest: BookManifest


def _generate_edition_id(
    requested: str | None,
    *,
    language: str,
    label: str,
    existing_ids: set[str],
) -> str:
    if requested is not None:
        clean = requested.strip()
        try:
            validate_edition_id(clean)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if clean in existing_ids:
            raise HTTPException(409, f"版本 ID 已存在: {clean}")
        return clean

    lang_slug = re.sub(r"[^a-z0-9]+", "-", (language or "").lower()).strip("-") or "ed"
    ascii_label = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    base = f"{lang_slug}-{ascii_label}" if ascii_label else lang_slug
    base = base[:36].strip("-") or "edition"
    if base in {"primary", "companion", "con", "prn", "aux", "nul"} or not base[0].isalnum():
        base = f"ed-{base}"[:36].strip("-")
    candidate = base
    idx = 2
    while candidate in existing_ids:
        suffix = f"-{idx}"
        candidate = f"{base[: 48 - len(suffix)]}{suffix}"
        idx += 1
    validate_edition_id(candidate)
    return candidate


def _edition_summary(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    entry: EditionEntry,
) -> EditionSummary:
    seg_doc = store.get_segments(book_id, entry.edition_id)
    return EditionSummary(
        edition_id=entry.edition_id,
        is_primary=False,
        is_pivot=manifest.alignment_pivot_id == entry.edition_id,
        label=entry.label,
        short_label=entry.short_label,
        language=entry.language,
        source_type=entry.doc.source_type,
        page_count=entry.doc.page_count,
        translator=entry.translator,
        year=entry.year,
        source_exists=Path(entry.doc.abs_path).is_file(),
        segment_count=seg_doc.segment_count if seg_doc else 0,
        alignment_status=entry.alignment.status,
    )


def _attach_edition_core(
    store: PackStore,
    book_id: str,
    path: Path,
    digest: str,
    *,
    kind: Literal["pdf", "epub"],
    label: str,
    short_label: str,
    edition_id: str | None = None,
    language: str | None = None,
    translator: str | None = None,
    year: int | None = None,
    filename: str | None = None,
) -> AttachEditionResponse:
    clean_label = label.strip()
    clean_short = short_label.strip()
    if not clean_label or not clean_short:
        raise HTTPException(422, "版本名称与短标签不能为空。")

    ext = ".epub" if kind == "epub" else ".pdf"
    destination = store.local_source(digest, ext) if filename else path

    with IMPORT_LOCK:
        try:
            manifest = store.get_manifest(book_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

        existing_ids = {"primary", "companion", *(ed.edition_id for ed in manifest.editions)}
        if edition_id is not None:
            clean_eid = edition_id.strip()
            try:
                validate_edition_id(clean_eid)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if clean_eid in existing_ids:
                raise HTTPException(409, f"版本 ID 已存在: {clean_eid}")

        existing_shas = {manifest.primary_doc.sha256.casefold()}
        if manifest.companion_doc is not None:
            existing_shas.add(manifest.companion_doc.sha256.casefold())
        existing_shas.update(ed.doc.sha256.casefold() for ed in manifest.editions)
        if digest.casefold() in existing_shas:
            raise HTTPException(409, "同一份原书文件已在本书中挂载，无需重复添加。")

        existing_shorts = {
            default_short_label(manifest.primary_doc.language).casefold(),
            *(ed.short_label.strip().casefold() for ed in manifest.editions),
        }
        if clean_short.casefold() in existing_shorts:
            raise HTTPException(409, f"短标签「{clean_short}」与已有版本冲突，请换用更具体的短名。")

        notes_by_page = {}
        try:
            fallback = filename[: -len(ext)] if filename and filename.lower().endswith(ext) else None
            if kind == "epub":
                extracted, notes_by_page = extract_epub_book(
                    path, profile=manifest.profile, title_override=clean_label, fallback_name=fallback
                )
            else:
                extracted = extract_pdf_book(
                    path, profile=manifest.profile, title_override=clean_label, fallback_name=fallback
                )
        except (ValueError, pymupdf.FileDataError, zipfile.BadZipFile) as exc:
            default_err = "无法解析 EPUB，请检查文件是否完整。" if kind == "epub" else "无法解析 PDF，请检查文件是否完整。"
            detail = str(exc) if isinstance(exc, ValueError) else default_err
            raise HTTPException(422, detail) from exc

        resolved_lang = (language or "").strip() or extracted.manifest.primary_doc.language
        eid = _generate_edition_id(
            edition_id,
            language=resolved_lang,
            label=clean_label,
            existing_ids=existing_ids,
        )

        ed_doc = extracted.manifest.primary_doc.model_copy(
            update={
                "slot": eid,
                "abs_path": str(destination),
                "language": resolved_lang,
            }
        )
        ed_toc = extracted.toc.model_copy(update={"doc_slot": eid})
        ed_pages = extracted.pages.model_copy(update={"doc_slot": eid})

        pack_dir = store.pack_dir(book_id)
        editions_root = pack_dir / "editions"
        editions_root.mkdir(parents=True, exist_ok=True)
        target_dir = store.edition_dir(book_id, eid)
        if target_dir.exists() or target_dir.is_symlink():
            raise HTTPException(409, f"版本目录已存在: {eid}")

        primary_seg = store.get_segments(book_id, "primary")
        if primary_seg is None:
            primary_pages = store.get_pages(book_id, "primary")
            primary_toc = store.get_toc(book_id, "primary")
            primary_seg = build_segments_document(
                "primary",
                manifest.primary_doc,
                primary_pages,
                primary_toc,
                pack_dir=pack_dir,
            )
            store.save_segments(book_id, primary_seg, "primary")

        ed_seg = build_segments_document(eid, ed_doc, ed_pages, ed_toc)
        alignment_stub = AlignmentFile(
            pivot_edition_id=manifest.alignment_pivot_id,
            target_edition_id=eid,
            pivot_revision=primary_seg.source_revision,
            target_revision=ed_seg.source_revision,
        )

        now = utc_now_iso()
        entry = EditionEntry(
            edition_id=eid,
            label=clean_label,
            short_label=clean_short,
            language=resolved_lang,
            translator=(translator or "").strip() or None,
            year=year,
            doc=ed_doc,
            created_at=now,
            updated_at=now,
        )

        with tempfile.TemporaryDirectory(prefix=f".ed-{eid}-", dir=pack_dir) as tmp:
            stage = PackStore(store.settings.model_copy(update={"data_dir": Path(tmp)}))
            stage_manifest = manifest.model_copy(deep=True)
            stage_manifest.editions.append(entry)
            stage.save_manifest(stage_manifest, update_index=False)
            stage.save_toc(book_id, ed_toc, slot=eid)
            stage.save_pages(book_id, ed_pages, slot=eid)
            if notes_by_page:
                stage.save_notes(book_id, notes_by_page, slot=eid)
            stage.save_segments(book_id, ed_seg, edition_id=eid)
            stage.save_edition_alignment(book_id, eid, alignment_stub)
            staged_ed_dir = stage.edition_dir(book_id, eid)

            copied = bool(filename and _publish_pdf(path, destination, digest))
            try:
                staged_ed_dir.rename(target_dir)
                if manifest.schema_version == "1.0.0":
                    manifest.schema_version = "1.1.0"
                manifest.editions.append(entry)
                store.save_manifest(manifest)
            except Exception:
                if target_dir.exists():
                    shutil.rmtree(target_dir, ignore_errors=True)
                if copied and destination.exists():
                    destination.unlink(missing_ok=True)
                    if not any(destination.parent.iterdir()):
                        destination.parent.rmdir()
                raise

        return AttachEditionResponse(
            edition=_edition_summary(store, book_id, manifest, entry),
            manifest=manifest,
        )


@router.get("/{book_id}/editions", response_model=list[EditionSummary])
def list_editions(book_id: str, store: PackStore = Depends(get_store)) -> list[EditionSummary]:
    try:
        manifest = store.get_manifest(book_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    primary_seg = store.get_segments(book_id, "primary")
    out = [
        EditionSummary(
            edition_id="primary",
            is_primary=True,
            is_pivot=manifest.alignment_pivot_id == "primary",
            label=manifest.title,
            short_label=default_short_label(manifest.primary_doc.language),
            language=manifest.primary_doc.language,
            source_type=manifest.primary_doc.source_type,
            page_count=manifest.primary_doc.page_count,
            translator=manifest.translator,
            year=manifest.year,
            source_exists=Path(manifest.primary_doc.abs_path).is_file(),
            segment_count=primary_seg.segment_count if primary_seg else 0,
            alignment_status="ready",
        )
    ]
    for entry in manifest.editions:
        out.append(_edition_summary(store, book_id, manifest, entry))
    return out


@router.post("/{book_id}/editions", response_model=AttachEditionResponse)
def attach_edition(
    book_id: str,
    req: AttachEditionRequest,
    request: Request,
    store: PackStore = Depends(get_store),
) -> AttachEditionResponse:
    _require_local(request)
    raw = req.path.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        raw = raw[1:-1]
    try:
        p = Path(raw).expanduser()
        if p.is_symlink():
            raise HTTPException(409, "不允许通过符号链接挂载原书。")
        path = p.resolve()
        if not path.is_file():
            raise HTTPException(404, "文件不存在，请检查本地路径。")
        suffix = path.suffix.lower()
        if suffix not in (".pdf", ".epub"):
            raise HTTPException(400, "当前仅支持挂载 .pdf 或 .epub 版本。")
        digest = local_digest(path)
        return _attach_edition_core(
            store,
            book_id,
            path,
            digest,
            kind="epub" if suffix == ".epub" else "pdf",
            label=req.label,
            short_label=req.short_label,
            edition_id=req.edition_id,
            language=req.language,
            translator=req.translator,
            year=req.year,
        )
    except OSError as exc:
        raise _import_error(exc) from exc


@router.post("/{book_id}/editions/upload", response_model=AttachEditionResponse)
async def upload_edition(
    book_id: str,
    request: Request,
    label: str = Query(..., min_length=1, max_length=120),
    short_label: str = Query(..., min_length=1, max_length=16),
    edition_id: str | None = Query(default=None),
    language: str | None = Query(default=None, max_length=24),
    translator: str | None = Query(default=None, max_length=120),
    year: int | None = Query(default=None),
    store: PackStore = Depends(get_store),
) -> AttachEditionResponse:
    _require_local(request)
    headers = request.headers
    content_type = headers.get("content-type", "").split(";")[0].lower()
    name = unquote(headers.get("x-pdf-name", ""))
    is_epub = content_type == "application/epub+zip" or (
        content_type in {"application/octet-stream", ""} and name.lower().endswith(".epub")
    )
    if is_epub:
        if not re.fullmatch(r"[^/\\:\x00-\x1f]+[.]epub", name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 EPUB 文件。")
    else:
        if content_type != "application/pdf":
            raise HTTPException(415, "只接受 PDF 或 EPUB 文件。")
        if not re.fullmatch(r"[^/\\:\x00-\x1f]+[.]pdf", name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 PDF 或 EPUB 文件。")
    length = headers.get("content-length", "")
    if not length.isdecimal() or not int(length):
        raise HTTPException(400, "文件为空或无法确定大小。")
    expected = int(length)
    digest = hashlib.sha256()
    received = 0
    try:
        if expected > shutil.disk_usage(store.root).free:
            raise HTTPException(507, "空间不足，请改用本地路径挂载。")
        ext = ".epub" if is_epub else ".pdf"
        with tempfile.TemporaryDirectory(prefix=".ed-upload-", dir=store.root) as tmp:
            path = Path(tmp) / "src" / f"source{ext}"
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
            with path.open("rb") as src:
                head = src.read(1024)
                if is_epub and not head.startswith(b"PK\x03\x04"):
                    raise HTTPException(422, "文件内容不是 EPUB。")
                if not is_epub and b"%PDF-" not in head:
                    raise HTTPException(422, "文件内容不是 PDF。")
            return await run_in_threadpool(
                _attach_edition_core,
                store,
                book_id,
                path,
                digest.hexdigest(),
                kind="epub" if is_epub else "pdf",
                label=label,
                short_label=short_label,
                edition_id=edition_id,
                language=language,
                translator=translator,
                year=year,
                filename=name,
            )
    except ClientDisconnect as exc:
        raise HTTPException(400, "文件传输已中断。") from exc
    except OSError as exc:
        raise _import_error(exc) from exc


@router.delete("/{book_id}/editions/{edition_id}")
def delete_edition(
    book_id: str,
    edition_id: str,
    request: Request,
    store: PackStore = Depends(get_store),
) -> dict:
    _require_local(request)
    try:
        validate_edition_id(edition_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    with IMPORT_LOCK:
        try:
            manifest = store.get_manifest(book_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        remaining = [ed for ed in manifest.editions if ed.edition_id != edition_id]
        if len(remaining) == len(manifest.editions):
            raise HTTPException(404, f"未找到版本: {edition_id}")
        store.delete_edition_dir(book_id, edition_id)
        manifest.editions = remaining
        if manifest.alignment_pivot_id == edition_id:
            manifest.alignment_pivot_id = "primary"
        store.save_manifest(manifest)
    return {"deleted": True, "book_id": book_id, "edition_id": edition_id}


@router.get("/{book_id}/editions/{edition_id}/segments", response_model=SegmentsDocument)
def get_edition_segments(
    book_id: str,
    edition_id: str,
    start_page: int | None = Query(default=None, ge=1),
    end_page: int | None = Query(default=None, ge=1),
    store: PackStore = Depends(get_store),
) -> SegmentsDocument:
    try:
        manifest, resolved = store.resolve_edition(book_id, edition_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    seg_doc = store.get_segments(book_id, resolved.edition_id)
    if seg_doc is None:
        pages_doc = store.get_pages(book_id, slot=resolved.edition_id)
        toc = store.get_toc(book_id, slot=resolved.edition_id)
        seg_doc = build_segments_document(
            resolved.edition_id,
            resolved.doc,
            pages_doc,
            toc,
            pack_dir=store.pack_dir(book_id),
        )

    if start_page is not None or end_page is not None:
        lo = start_page or 1
        hi = max(lo, end_page if end_page is not None else manifest.primary_doc.page_count + resolved.doc.page_count)
        filtered = [
            seg
            for seg in seg_doc.segments
            if any(lo <= frag.page_num <= hi for frag in seg.fragments)
        ]
        return seg_doc.model_copy(update={"segments": filtered, "segment_count": len(filtered)})
    return seg_doc


def _mark_stale_alignments(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    rebuilt_edition_id: str,
    seg_doc: SegmentsDocument,
) -> bool:
    changed_ids = {
        m.old_segment_id
        for m in seg_doc.migrations
        if m.reason in ("split", "merged", "dropped")
    } | {seg.segment_id for seg in seg_doc.segments if seg.stale}
    if not changed_ids:
        return False

    manifest_dirty = False
    is_pivot = rebuilt_edition_id == manifest.alignment_pivot_id
    for entry in manifest.editions:
        if not is_pivot and entry.edition_id != rebuilt_edition_id:
            continue
        align = store.get_edition_alignment(book_id, entry.edition_id)
        if not align.segment_links:
            continue
        touched = False
        for link in align.segment_links:
            ids = link.pivot_segment_ids if is_pivot else link.edition_segment_ids
            if any(sid in changed_ids for sid in ids):
                link.stale = True
                touched = True
        if touched:
            store.save_edition_alignment(book_id, entry.edition_id, align)
            entry.alignment.status = "stale"
            manifest_dirty = True
    if manifest_dirty:
        store.save_manifest(manifest)
    return manifest_dirty


@router.post("/{book_id}/editions/{edition_id}/segments/rebuild", response_model=SegmentsDocument)
def rebuild_edition_segments(
    book_id: str,
    edition_id: str,
    request: Request,
    store: PackStore = Depends(get_store),
) -> SegmentsDocument:
    _require_local(request)
    try:
        manifest, resolved = store.resolve_edition(book_id, edition_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    pages_doc = store.get_pages(book_id, slot=resolved.edition_id)
    toc = store.get_toc(book_id, slot=resolved.edition_id)
    prev_doc = store.get_segments(book_id, resolved.edition_id)
    seg_doc = build_segments_document(
        resolved.edition_id,
        resolved.doc,
        pages_doc,
        toc,
        pack_dir=store.pack_dir(book_id),
        prev_doc=prev_doc,
    )
    store.save_segments(book_id, seg_doc, resolved.edition_id)
    _mark_stale_alignments(store, book_id, manifest, resolved.edition_id, seg_doc)
    return seg_doc
