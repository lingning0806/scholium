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
from app.ingest.markdown_extractor import extract_markdown_book, validate_and_decode_markdown_bytes
from app.storage.local_files import is_inside_bookpack, reject_symlink_path
from app.ingest.pdf_extractor import extract_pdf_book
from app.ingest.segments import build_segments_document, compute_source_revision
from app.ingest.toc_filter import effective_toc, toc_structure_digest
from app.pipelines.alignment_engine import (
    align_editions,
    apply_manual_anchor,
    remove_manual_anchor,
    summarize_alignment,
)
from app.pipelines.content_refresh import (
    mark_stale_alignments,
    ocr_revisions_for_doc,
    sync_edition_segments,
)
from app.pipelines.citation_index import CitationIndex
from app.pipelines.ocr_book import materialize_ocr_pages
from app.pipelines.page_ocr import cached_page_numbers, read_cached
from app.pipelines.page_repair import RepairConflict
from app.routers.books import _import_error, _require_local, get_store
from app.schemas.alignment import (
    AlignmentFile,
    ChapterAlignment,
    ManualAnchor,
    SegmentGroupLink,
)
from app.schemas.bookpack import BookManifest, DocSlotInfo, EditionEntry, EditionSummary
from app.schemas.segments import SegmentRecord, SegmentsDocument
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
    ocr_root = store.ocr_root(book_id, entry.edition_id)
    ocr_pages = (
        cached_page_numbers(ocr_root, entry.doc.sha256, entry.doc.page_count)
        if entry.doc.source_type not in ("epub", "markdown")
        else []
    )
    textless = (
        entry.doc.page_count
        if not entry.doc.has_text_layer
        else len(entry.doc.textless_pages)
    )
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
        has_text_layer=entry.doc.has_text_layer,
        textless_count=textless,
        ocr_page_count=len(ocr_pages),
        segment_count=seg_doc.segment_count if seg_doc else 0,
        alignment_status=entry.alignment.status,
        alignment_strategy=entry.alignment.strategy,
        has_reflow_overlay=entry.doc.reflow_overlay is not None,
        reflow_overlay_name=entry.doc.reflow_overlay.filename if entry.doc.reflow_overlay else None,
    )


def _attach_edition_core(
    store: PackStore,
    book_id: str,
    path: Path,
    digest: str,
    *,
    kind: Literal["pdf", "epub", "markdown"],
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

    ext = ".epub" if kind == "epub" else (".md" if kind == "markdown" else ".pdf")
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
            fallback = (
                Path(filename).stem
                if filename and Path(filename).suffix.lower() in ({".md", ".markdown"} if kind == "markdown" else {ext})
                else None
            )
            if kind == "epub":
                extracted, notes_by_page = extract_epub_book(
                    path, profile=manifest.profile, title_override=clean_label, fallback_name=fallback
                )
            elif kind == "markdown":
                extracted, notes_by_page = extract_markdown_book(
                    path, profile=manifest.profile, title_override=clean_label, fallback_name=fallback
                )
            else:
                extracted = extract_pdf_book(
                    path, profile=manifest.profile, title_override=clean_label, fallback_name=fallback
                )
        except (ValueError, pymupdf.FileDataError, zipfile.BadZipFile) as exc:
            default_err = (
                "无法解析 EPUB，请检查文件是否完整。"
                if kind == "epub"
                else ("无法解析 Markdown，请检查文件编码。" if kind == "markdown" else "无法解析 PDF，请检查文件是否完整。")
            )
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
    primary_ocr_pages = (
        cached_page_numbers(
            store.ocr_root(book_id, "primary"),
            manifest.primary_doc.sha256,
            manifest.primary_doc.page_count,
        )
        if manifest.primary_doc.source_type not in ("epub", "markdown")
        else []
    )
    primary_textless = (
        manifest.primary_doc.page_count
        if not manifest.primary_doc.has_text_layer
        else len(manifest.primary_doc.textless_pages)
    )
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
            has_text_layer=manifest.primary_doc.has_text_layer,
            textless_count=primary_textless,
            ocr_page_count=len(primary_ocr_pages),
            segment_count=primary_seg.segment_count if primary_seg else 0,
            alignment_status="ready",
            has_reflow_overlay=manifest.primary_doc.reflow_overlay is not None,
            reflow_overlay_name=manifest.primary_doc.reflow_overlay.filename if manifest.primary_doc.reflow_overlay else None,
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
        try:
            path = reject_symlink_path(Path(raw), "不允许通过符号链接挂载原书。")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if is_inside_bookpack(path, store.root):
            raise HTTPException(409, "不允许将书包内部文件作为外部版本挂载。")
        if not path.is_file():
            raise HTTPException(404, "文件不存在，请检查本地路径。")
        suffix = path.suffix.lower()
        if suffix not in (".pdf", ".epub", ".md", ".markdown"):
            raise HTTPException(400, "当前仅支持挂载 .pdf、.epub 或 .md 版本。")
        digest = local_digest(path)
        return _attach_edition_core(
            store,
            book_id,
            path,
            digest,
            kind="epub" if suffix == ".epub" else ("markdown" if suffix in (".md", ".markdown") else "pdf"),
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
    is_md = content_type in {"text/markdown", "text/x-markdown", "text/plain"} and name.lower().endswith((".md", ".markdown")) or (
        content_type in {"application/octet-stream", ""} and name.lower().endswith((".md", ".markdown"))
    )
    if is_epub:
        if not re.fullmatch(r"[^/\\:\x00-\x1f]+[.]epub", name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 EPUB 文件。")
    elif is_md:
        if not re.fullmatch(r"[^/\\:\x00-\x1f]+[.](?:md|markdown)", name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 Markdown 文件。")
    else:
        if content_type != "application/pdf":
            raise HTTPException(415, "只接受 PDF、EPUB 或 Markdown 文件。")
        if not re.fullmatch(r"[^/\\:\x00-\x1f]+[.]pdf", name, re.I) or len(name) > 255:
            raise HTTPException(400, "请选择单个有效的 PDF、EPUB 或 Markdown 文件。")
    length = headers.get("content-length", "")
    if not length.isdecimal() or not int(length):
        raise HTTPException(400, "文件为空或无法确定大小。")
    expected = int(length)
    digest = hashlib.sha256()
    received = 0
    try:
        if expected > shutil.disk_usage(store.root).free:
            raise HTTPException(507, "空间不足，请改用本地路径挂载。")
        ext = ".epub" if is_epub else (".md" if is_md else ".pdf")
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
                head = src.read(8192 if is_md else 1024)
                if is_epub and not head.startswith(b"PK\x03\x04"):
                    raise HTTPException(422, "文件内容不是 EPUB。")
                if is_md:
                    try:
                        validate_and_decode_markdown_bytes(path.read_bytes())
                    except ValueError as exc:
                        raise HTTPException(422, str(exc)) from exc
                if not is_epub and not is_md and b"%PDF-" not in head:
                    raise HTTPException(422, "文件内容不是 PDF。")
            return await run_in_threadpool(
                _attach_edition_core,
                store,
                book_id,
                path,
                digest.hexdigest(),
                kind="epub" if is_epub else ("markdown" if is_md else "pdf"),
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

    jobs = getattr(request.app.state, "ocr_jobs", None)
    has_lifecycle = jobs is not None and hasattr(jobs, "begin_delete") and hasattr(jobs, "end_delete")
    if has_lifecycle:
        try:
            jobs.begin_delete(book_id, edition_id)
        except RepairConflict as exc:
            raise HTTPException(409, str(exc)) from exc
    elif jobs is not None and hasattr(jobs, "assert_not_active"):
        try:
            jobs.assert_not_active(book_id, edition_id)
        except RepairConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    deleted = False
    try:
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
            CitationIndex.forget_history(store, book_id)
            deleted = True
    finally:
        if has_lifecycle:
            jobs.end_delete(book_id, edition_id, deleted=deleted)
        elif deleted and jobs is not None and hasattr(jobs, "clear_edition"):
            jobs.clear_edition(book_id, edition_id)
    return {"deleted": True, "book_id": book_id, "edition_id": edition_id}


@router.get("/{book_id}/editions/{edition_id}/segments", response_model=SegmentsDocument)
def get_edition_segments(
    book_id: str,
    edition_id: str,
    start_page: int | None = Query(default=None, ge=1),
    end_page: int | None = Query(default=None, ge=1),
    q: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1, le=500),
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

    filtered = seg_doc.segments
    if start_page is not None or end_page is not None:
        lo = start_page or 1
        hi = max(lo, end_page if end_page is not None else manifest.primary_doc.page_count + resolved.doc.page_count)
        filtered = [
            seg
            for seg in filtered
            if any(lo <= frag.page_num <= hi for frag in seg.fragments)
        ]
    needle = (q or "").strip().lower()
    if needle:
        terms = [t for t in needle.split() if t]
        filtered = [
            seg
            for seg in filtered
            if (
                needle in seg.text.lower()
                or (len(terms) > 1 and all(t in seg.text.lower() for t in terms))
                or any(needle in m.lower() for m in seg.margin_markers)
            )
        ]
    if limit is not None:
        filtered = filtered[:limit]
    if filtered is not seg_doc.segments:
        return seg_doc.model_copy(update={"segments": filtered, "segment_count": len(filtered)})
    return seg_doc


def _mark_stale_alignments(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    rebuilt_edition_id: str,
    seg_doc: SegmentsDocument,
) -> bool:
    return mark_stale_alignments(store, book_id, manifest, rebuilt_edition_id, seg_doc)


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


class AlignmentStats(BaseModel):
    chapter_count: int = 0
    link_count: int = 0
    high_confidence_count: int = 0
    medium_confidence_count: int = 0
    low_confidence_count: int = 0
    locked_count: int = 0
    stale_count: int = 0
    manual_anchor_count: int = 0


class AlignEditionResponse(BaseModel):
    book_id: str
    edition_id: str
    pivot_edition_id: str
    status: Literal["none", "ready", "stale"]
    strategy: str
    stats: AlignmentStats
    page_label_map: dict[str, int] = Field(default_factory=dict)
    chapter_map: list[ChapterAlignment] = Field(default_factory=list)


class AlignmentDetailResponse(AlignEditionResponse):
    updated_at: str | None = None
    manual_anchors: list[ManualAnchor] = Field(default_factory=list)
    segment_links: list[SegmentGroupLink] | None = None


class ManualAnchorRequest(BaseModel):
    pivot_segment_ids: list[str] = Field(min_length=1, max_length=10)
    edition_segment_ids: list[str] = Field(min_length=1, max_length=10)


class ManualAnchorMutationResponse(BaseModel):
    book_id: str
    edition_id: str
    anchor: ManualAnchor | None = None
    deleted_anchor_id: str | None = None
    status: Literal["none", "ready", "stale"]
    stats: AlignmentStats


class ParallelTargetFragment(BaseModel):
    segment_id: str
    kind: Literal["heading", "paragraph", "quote", "footnote"] = "paragraph"
    text: str
    start_page: int
    end_page: int
    page_labels: list[str] = Field(default_factory=list)
    margin_markers: list[str] = Field(default_factory=list)
    text_source: Literal["native", "ocr_machine", "ocr_reviewed"] = "native"
    ocr_low_confidence: bool = False


class ParallelSegmentMatch(BaseModel):
    source_segment_id: str
    status: Literal["matched", "low_confidence", "unmatched", "stale"]
    confidence: float = 0.0
    method: str = ""
    locked: bool = False
    stale: bool = False
    unmatched_reason: Literal["not_covered", "untranslated", "insufficient_evidence"] | None = None
    link_id: str | None = None
    combined_text: str = ""
    has_ocr: bool = False
    ocr_reviewed_only: bool = False
    ocr_low_confidence: bool = False
    target_segments: list[ParallelTargetFragment] = Field(default_factory=list)


class ParallelPageResponse(BaseModel):
    book_id: str
    source_edition_id: str
    target_edition_id: str
    target_label: str
    target_short_label: str
    target_language: str
    alignment_status: Literal["none", "ready", "stale"]
    start_page: int
    end_page: int
    target_ocr_covered_pages: int | None = None
    target_total_pages: int | None = None
    matches: list[ParallelSegmentMatch] = Field(default_factory=list)


def _ocr_revisions_for_doc(
    store: PackStore,
    book_id: str,
    edition_id: str,
    doc_info: DocSlotInfo,
) -> dict[int, str]:
    return ocr_revisions_for_doc(store, book_id, edition_id, doc_info)


def _get_or_build_segments(
    store: PackStore,
    book_id: str,
    edition_id: str,
    doc_info: DocSlotInfo,
    *,
    persist: bool,
    sync_ocr: bool = False,
    force_rebuild: bool = False,
    manifest: BookManifest | None = None,
) -> SegmentsDocument:
    seg_doc, _, _ = sync_edition_segments(
        store,
        book_id,
        edition_id,
        doc_info,
        persist=persist,
        sync_ocr=sync_ocr,
        force_rebuild=force_rebuild,
        manifest=manifest,
    )
    return seg_doc


def _anchor_signature(alignment: AlignmentFile) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    return [
        (a.anchor_id, tuple(a.pivot_segment_ids), tuple(a.edition_segment_ids))
        for a in alignment.manual_anchors
    ]


def run_edition_align_pipeline(
    store: PackStore,
    book_id: str,
    edition_id: str,
    *,
    force_rebuild_segments: bool = False,
) -> AlignEditionResponse:
    """Rebuild OCR/native segments if needed and run cross-edition alignment."""
    validate_edition_id(edition_id)
    manifest, target_res = store.resolve_edition(book_id, edition_id)
    _, pivot_res = store.resolve_edition(book_id, manifest.alignment_pivot_id)

    if target_res.entry is None:
        raise ValueError("不能将主版本自身作为对齐目标。")

    expected_target_sha = target_res.doc.sha256
    expected_pivot_id = pivot_res.edition_id
    expected_pivot_sha = pivot_res.doc.sha256

    pivot_pages_raw = store.get_pages(book_id, slot=pivot_res.edition_id)
    target_pages_raw = store.get_pages(book_id, slot=target_res.edition_id)
    pivot_pages, _ = materialize_ocr_pages(
        store.ocr_root(book_id, pivot_res.edition_id),
        pivot_res.doc,
        pivot_pages_raw,
        include_low=True,
    )
    target_pages, _ = materialize_ocr_pages(
        store.ocr_root(book_id, target_res.edition_id),
        target_res.doc,
        target_pages_raw,
        include_low=True,
    )
    pivot_toc = store.get_toc(book_id, slot=pivot_res.edition_id)
    target_toc = store.get_toc(book_id, slot=target_res.edition_id)
    pivot_segs = _get_or_build_segments(
        store,
        book_id,
        pivot_res.edition_id,
        pivot_res.doc,
        persist=True,
        sync_ocr=True,
        manifest=manifest,
    )
    target_segs = _get_or_build_segments(
        store,
        book_id,
        target_res.edition_id,
        target_res.doc,
        persist=True,
        sync_ocr=True,
        force_rebuild=force_rebuild_segments,
        manifest=manifest,
    )
    existing = store.get_edition_alignment(book_id, target_res.edition_id)
    initial_anchors = _anchor_signature(existing)
    bridge = _find_same_lang_bridge(store, book_id, manifest, target_res.entry)

    alignment, strategy = align_editions(
        pivot_edition_id=pivot_res.edition_id,
        target_edition_id=target_res.edition_id,
        pivot_doc=pivot_res.doc,
        target_doc=target_res.doc,
        pivot_pages=pivot_pages,
        target_pages=target_pages,
        pivot_toc=pivot_toc,
        target_toc=target_toc,
        pivot_segments=pivot_segs,
        target_segments=target_segs,
        existing_alignment=existing,
        bridge=bridge,  # type: ignore[arg-type]
    )

    new_status: Literal["none", "ready", "stale"] = (
        "none" if strategy == "scan_only_pending_ocr" else "ready"
    )
    updated_at = utc_now_iso()
    with IMPORT_LOCK:
        latest_manifest, latest_target = store.resolve_edition(book_id, target_res.edition_id)
        if latest_target.entry is None or latest_target.doc.sha256 != expected_target_sha:
            raise RepairConflict("目标版本在对齐期间已变化或被移除，请刷新后重试。")
        _, latest_pivot = store.resolve_edition(book_id, latest_manifest.alignment_pivot_id)
        if (
            latest_pivot.edition_id != expected_pivot_id
            or latest_pivot.doc.sha256 != expected_pivot_sha
        ):
            raise RepairConflict("中心对齐版本在对齐期间已变化，请重新对齐。")
        latest_existing = store.get_edition_alignment(book_id, target_res.edition_id)
        if _anchor_signature(latest_existing) != initial_anchors:
            raise RepairConflict("对齐计算期间人工锚点已更新，请重新执行对齐。")
        cur_p_segs = store.get_segments(book_id, latest_pivot.edition_id)
        cur_t_segs = store.get_segments(book_id, latest_target.edition_id)
        if (cur_p_segs and cur_p_segs.source_revision != pivot_segs.source_revision) or (
            cur_t_segs and cur_t_segs.source_revision != target_segs.source_revision
        ):
            raise RepairConflict("对齐计算期间逻辑段修订已更新，请重新执行对齐。")
        latest_target.entry.alignment.status = new_status
        latest_target.entry.alignment.strategy = strategy
        latest_target.entry.alignment.updated_at = updated_at
        latest_target.entry.updated_at = updated_at
        store.save_edition_alignment(book_id, target_res.edition_id, alignment)
        store.save_manifest(latest_manifest)
        CitationIndex.forget_history(store, book_id)

    return AlignEditionResponse(
        book_id=book_id,
        edition_id=target_res.edition_id,
        pivot_edition_id=pivot_res.edition_id,
        status=new_status,
        strategy=strategy,
        stats=AlignmentStats(**summarize_alignment(alignment)),
        page_label_map=alignment.page_label_map,
        chapter_map=alignment.chapter_map,
    )


def _find_same_lang_bridge(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    target_entry: EditionEntry,
) -> tuple[DocSlotInfo, SegmentsDocument, object, AlignmentFile] | None:
    target_lang = (target_entry.language or "").split("-")[0].lower()
    if not target_lang:
        return None
    for sibling in manifest.editions:
        if sibling.edition_id == target_entry.edition_id:
            continue
        sib_lang = (sibling.language or "").split("-")[0].lower()
        if sib_lang != target_lang or sibling.alignment.status != "ready":
            continue
        sib_align = store.get_edition_alignment(book_id, sibling.edition_id)
        if not sib_align.segment_links:
            continue
        sib_segs = _get_or_build_segments(store, book_id, sibling.edition_id, sibling.doc, persist=False)
        sib_toc = store.get_toc(book_id, slot=sibling.edition_id)
        return sibling.doc, sib_segs, sib_toc, sib_align
    return None


@router.post("/{book_id}/editions/{edition_id}/align", response_model=AlignEditionResponse)
def align_edition(
    book_id: str,
    edition_id: str,
    request: Request,
    store: PackStore = Depends(get_store),
) -> AlignEditionResponse:
    _require_local(request)
    try:
        return run_edition_align_pipeline(store, book_id, edition_id)
    except RepairConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{book_id}/editions/{edition_id}/alignment", response_model=AlignmentDetailResponse)
def get_edition_alignment_detail(
    book_id: str,
    edition_id: str,
    include_links: bool = Query(default=False),
    store: PackStore = Depends(get_store),
) -> AlignmentDetailResponse:
    try:
        validate_edition_id(edition_id)
        manifest, target_res = store.resolve_edition(book_id, edition_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    if target_res.entry is None:
        raise HTTPException(422, "主版本无独立对齐表。")
    alignment = store.get_edition_alignment(book_id, target_res.edition_id)
    return AlignmentDetailResponse(
        book_id=book_id,
        edition_id=target_res.edition_id,
        pivot_edition_id=alignment.pivot_edition_id or manifest.alignment_pivot_id,
        status=target_res.entry.alignment.status,
        strategy=target_res.entry.alignment.strategy or "",
        updated_at=target_res.entry.alignment.updated_at,
        stats=AlignmentStats(**summarize_alignment(alignment)),
        page_label_map=alignment.page_label_map,
        chapter_map=alignment.chapter_map,
        manual_anchors=alignment.manual_anchors,
        segment_links=alignment.segment_links if include_links else None,
    )


@router.get("/{book_id}/parallel", response_model=ParallelPageResponse)
def get_parallel_segments(
    book_id: str,
    target: str = Query(..., min_length=1),
    edition: str = Query(default="primary"),
    start_page: int = Query(default=1, ge=1),
    end_page: int = Query(default=1, ge=1),
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    store: PackStore = Depends(get_store),
) -> ParallelPageResponse:
    try:
        manifest, src_res = store.resolve_edition(book_id, edition)
        _, dst_res = store.resolve_edition(book_id, target)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    if src_res.edition_id == dst_res.edition_id:
        raise HTTPException(422, "当前主读版本与对照版本不能相同。")

    pivot_id = manifest.alignment_pivot_id
    if pivot_id not in (src_res.edition_id, dst_res.edition_id):
        raise HTTPException(422, "V1 阶段仅支持中心版本与各挂接版本之间的双向对照。")

    reverse = src_res.edition_id != pivot_id
    aligned_entry = src_res.entry if reverse else dst_res.entry
    if aligned_entry is None:
        raise HTTPException(422, "所选对照槽位暂不支持多版本对齐。")

    alignment = store.get_edition_alignment(book_id, aligned_entry.edition_id)
    src_segs = _get_or_build_segments(store, book_id, src_res.edition_id, src_res.doc, persist=False, sync_ocr=True)
    dst_segs = _get_or_build_segments(store, book_id, dst_res.edition_id, dst_res.doc, persist=False, sync_ocr=True)
    dst_by_id: dict[str, SegmentRecord] = {s.segment_id: s for s in dst_segs.segments}

    pivot_segs_rev = src_segs.source_revision if not reverse else dst_segs.source_revision
    target_segs_rev = dst_segs.source_revision if not reverse else src_segs.source_revision
    revisions_match = (
        (not alignment.pivot_revision or alignment.pivot_revision == pivot_segs_rev)
        and (not alignment.target_revision or alignment.target_revision == target_segs_rev)
    )

    dst_covered_pages = {f.page_num for s in dst_segs.segments for f in s.fragments}
    dst_is_partial_scan = (
        not dst_res.doc.has_text_layer
        and dst_res.doc.page_count > 0
        and len(dst_covered_pages) < dst_res.doc.page_count
    )

    # Map physical pages in target edition to printed labels when available.
    phys_to_printed: dict[int, str] = {}
    if not reverse:
        phys_to_printed = {phys: prt for prt, phys in alignment.page_label_map.items()}
    else:
        try:
            dst_pages = store.get_pages(book_id, slot=dst_res.edition_id)
            for pg in dst_pages.pages:
                if pg.page_label and pg.page_label != str(pg.page_num):
                    phys_to_printed[pg.page_num] = pg.page_label
        except FileNotFoundError:
            pass

    lo = start_page
    hi = max(lo, end_page)
    visible_src = [
        seg for seg in src_segs.segments if any(lo <= frag.page_num <= hi for frag in seg.fragments)
    ]

    link_by_src: dict[str, SegmentGroupLink] = {}
    for lnk in alignment.segment_links:
        keys = lnk.edition_segment_ids if reverse else lnk.pivot_segment_ids
        for sid in keys:
            prev = link_by_src.get(sid)
            if prev is None or (lnk.locked and not prev.locked) or lnk.confidence > prev.confidence:
                link_by_src[sid] = lnk

    # Precompute ordered matched anchors on src_segs to distinguish uncovered vs insufficient_evidence
    src_idx_by_id = {s.segment_id: idx for idx, s in enumerate(src_segs.segments)}
    matched_anchors: list[tuple[int, int]] = []
    if dst_is_partial_scan:
        for lnk in alignment.segment_links:
            sids = lnk.edition_segment_ids if reverse else lnk.pivot_segment_ids
            tids = lnk.pivot_segment_ids if reverse else lnk.edition_segment_ids
            s_idxs = [src_idx_by_id[sid] for sid in sids if sid in src_idx_by_id]
            t_pgs = [f.page_num for tid in tids if tid in dst_by_id for f in dst_by_id[tid].fragments]
            if s_idxs and t_pgs:
                matched_anchors.append((min(s_idxs), max(t_pgs)))
        matched_anchors.sort()

    def _classify_unmatched(seg: SegmentRecord) -> Literal["not_covered", "untranslated", "insufficient_evidence"]:
        if not dst_is_partial_scan:
            return "insufficient_evidence"
        if not dst_covered_pages:
            return "not_covered"
        sidx = src_idx_by_id.get(seg.segment_id, 0)
        left_tp = max((tp for si, tp in matched_anchors if si < sidx), default=None)
        right_tp = min((tp for si, tp in matched_anchors if si > sidx), default=None)
        max_cov = max(dst_covered_pages)
        if left_tp is not None and left_tp >= max_cov and max_cov < dst_res.doc.page_count:
            return "not_covered"
        if left_tp is not None and right_tp is not None:
            for tp in range(left_tp + 1, right_tp):
                if tp not in dst_covered_pages:
                    return "not_covered"
            return "insufficient_evidence"
        if right_tp is not None and min(dst_covered_pages) > 1 and right_tp <= min(dst_covered_pages) + 1:
            return "not_covered"
        if not matched_anchors:
            return "not_covered"
        return "insufficient_evidence"

    matches: list[ParallelSegmentMatch] = []
    for seg in visible_src:
        lnk = link_by_src.get(seg.segment_id)
        if lnk is None:
            matches.append(
                ParallelSegmentMatch(
                    source_segment_id=seg.segment_id,
                    status="unmatched",
                    unmatched_reason=_classify_unmatched(seg),
                )
            )
            continue

        dst_ids = lnk.pivot_segment_ids if reverse else lnk.edition_segment_ids
        t_records = [dst_by_id[tid] for tid in dst_ids if tid in dst_by_id]
        if not t_records:
            matches.append(
                ParallelSegmentMatch(
                    source_segment_id=seg.segment_id,
                    status="unmatched",
                    unmatched_reason=_classify_unmatched(seg),
                )
            )
            continue

        link_stale = lnk.stale or (not revisions_match and not lnk.locked)
        if link_stale:
            st: Literal["matched", "low_confidence", "unmatched", "stale"] = "stale"
        elif lnk.confidence < max(0.52, min_confidence):
            st = "low_confidence"
        else:
            st = "matched"

        frags: list[ParallelTargetFragment] = []
        for tr in t_records:
            pages = [f.page_num for f in tr.fragments] or [1]
            labels: list[str] = []
            for pnum in sorted(set(pages)):
                lbl = phys_to_printed.get(pnum) or next(
                    (f.page_label for f in tr.fragments if f.page_num == pnum and f.page_label), str(pnum)
                )
                labels.append(lbl)
            frags.append(
                ParallelTargetFragment(
                    segment_id=tr.segment_id,
                    kind=tr.kind,
                    text=tr.text,
                    start_page=min(pages),
                    end_page=max(pages),
                    page_labels=labels,
                    margin_markers=list(tr.margin_markers),
                    text_source=tr.text_source,
                    ocr_low_confidence=tr.ocr_low_confidence,
                )
            )

        has_ocr = any(f.text_source != "native" for f in frags)
        ocr_reviewed_only = has_ocr and all(
            f.text_source == "ocr_reviewed" for f in frags if f.text_source != "native"
        )
        ocr_low = any(f.ocr_low_confidence for f in frags)
        matches.append(
            ParallelSegmentMatch(
                source_segment_id=seg.segment_id,
                status=st,
                confidence=lnk.confidence,
                method=lnk.method,
                locked=lnk.locked,
                stale=link_stale,
                link_id=lnk.link_id,
                combined_text="\n\n".join(f.text for f in frags),
                has_ocr=has_ocr,
                ocr_reviewed_only=ocr_reviewed_only,
                ocr_low_confidence=ocr_low,
                target_segments=frags,
            )
        )

    eff_align_status = aligned_entry.alignment.status
    if not revisions_match and eff_align_status == "ready":
        eff_align_status = "stale"

    return ParallelPageResponse(
        book_id=book_id,
        source_edition_id=src_res.edition_id,
        target_edition_id=dst_res.edition_id,
        target_label=dst_res.label,
        target_short_label=dst_res.short_label,
        target_language=dst_res.doc.language,
        alignment_status=eff_align_status,
        start_page=lo,
        end_page=hi,
        target_ocr_covered_pages=len(dst_covered_pages) if not dst_res.doc.has_text_layer else None,
        target_total_pages=dst_res.doc.page_count if not dst_res.doc.has_text_layer else None,
        matches=matches,
    )


@router.post("/{book_id}/editions/{edition_id}/anchors", response_model=ManualAnchorMutationResponse)
def pin_manual_anchor(
    book_id: str,
    edition_id: str,
    req: ManualAnchorRequest,
    request: Request,
    store: PackStore = Depends(get_store),
) -> ManualAnchorMutationResponse:
    _require_local(request)
    try:
        validate_edition_id(edition_id)
        manifest, target_res = store.resolve_edition(book_id, edition_id)
        _, pivot_res = store.resolve_edition(book_id, manifest.alignment_pivot_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    if target_res.entry is None:
        raise HTTPException(422, "不能对主版本自身添加重锚。")

    pivot_toc = store.get_toc(book_id, slot=pivot_res.edition_id)
    target_toc = store.get_toc(book_id, slot=target_res.edition_id)
    pivot_segs = _get_or_build_segments(store, book_id, pivot_res.edition_id, pivot_res.doc, persist=True)
    target_segs = _get_or_build_segments(store, book_id, target_res.edition_id, target_res.doc, persist=True)
    alignment = store.get_edition_alignment(book_id, target_res.edition_id)
    if not alignment.target_edition_id:
        alignment.pivot_edition_id = pivot_res.edition_id
        alignment.target_edition_id = target_res.edition_id

    try:
        updated, anchor = apply_manual_anchor(
            alignment=alignment,
            pivot_doc=pivot_res.doc,
            target_doc=target_res.doc,
            pivot_toc=pivot_toc,
            target_toc=target_toc,
            pivot_segments=pivot_segs,
            target_segments=target_segs,
            pivot_segment_ids=req.pivot_segment_ids,
            edition_segment_ids=req.edition_segment_ids,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    with IMPORT_LOCK:
        latest_manifest, latest_target = store.resolve_edition(book_id, edition_id)
        if latest_target.entry is None:
            raise HTTPException(422, "不能对主版本自身添加重锚。")
        latest_target.entry.alignment.status = "ready"
        latest_target.entry.alignment.updated_at = utc_now_iso()
        latest_target.entry.updated_at = latest_target.entry.alignment.updated_at
        store.save_edition_alignment(book_id, latest_target.edition_id, updated)
        store.save_manifest(latest_manifest)
        CitationIndex.forget_history(store, book_id)

    return ManualAnchorMutationResponse(
        book_id=book_id,
        edition_id=latest_target.edition_id,
        anchor=anchor,
        status=latest_target.entry.alignment.status,
        stats=AlignmentStats(**summarize_alignment(updated)),
    )


@router.delete("/{book_id}/editions/{edition_id}/anchors/{anchor_id}", response_model=ManualAnchorMutationResponse)
def unpin_manual_anchor(
    book_id: str,
    edition_id: str,
    anchor_id: str,
    request: Request,
    store: PackStore = Depends(get_store),
) -> ManualAnchorMutationResponse:
    _require_local(request)
    try:
        validate_edition_id(edition_id)
        manifest, target_res = store.resolve_edition(book_id, edition_id)
        _, pivot_res = store.resolve_edition(book_id, manifest.alignment_pivot_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    if target_res.entry is None:
        raise HTTPException(422, "主版本无人工锚点。")

    pivot_toc = store.get_toc(book_id, slot=pivot_res.edition_id)
    target_toc = store.get_toc(book_id, slot=target_res.edition_id)
    pivot_segs = _get_or_build_segments(store, book_id, pivot_res.edition_id, pivot_res.doc, persist=False)
    target_segs = _get_or_build_segments(store, book_id, target_res.edition_id, target_res.doc, persist=False)
    alignment = store.get_edition_alignment(book_id, target_res.edition_id)

    try:
        updated = remove_manual_anchor(
            alignment=alignment,
            anchor_id=anchor_id,
            pivot_doc=pivot_res.doc,
            target_doc=target_res.doc,
            pivot_toc=pivot_toc,
            target_toc=target_toc,
            pivot_segments=pivot_segs,
            target_segments=target_segs,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    with IMPORT_LOCK:
        latest_manifest, latest_target = store.resolve_edition(book_id, edition_id)
        if latest_target.entry is None:
            raise HTTPException(422, "主版本无人工锚点。")
        latest_target.entry.alignment.updated_at = utc_now_iso()
        latest_target.entry.updated_at = latest_target.entry.alignment.updated_at
        store.save_edition_alignment(book_id, latest_target.edition_id, updated)
        store.save_manifest(latest_manifest)
        CitationIndex.forget_history(store, book_id)

    return ManualAnchorMutationResponse(
        book_id=book_id,
        edition_id=latest_target.edition_id,
        deleted_anchor_id=anchor_id,
        status=latest_target.entry.alignment.status,
        stats=AlignmentStats(**summarize_alignment(updated)),
    )
