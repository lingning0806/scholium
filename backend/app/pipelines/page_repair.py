"""Inspect and rebuild only derived page data and citation indexes."""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal

from pydantic import BaseModel

from app.storage.local_files import is_placeholder
from app.ingest.epub_extractor import extract_epub_book
from app.ingest.markdown_extractor import build_pdf_overlay_from_markdown, extract_markdown_book
from app.storage.local_files import is_placeholder, reject_symlink_path
from app.ingest.pdf_extractor import assign_chapter_ids, compute_sha256, extract_pdf_book
from app.ingest.segments import build_segments_document
from app.pipelines.citation_index import CitationIndex
from app.schemas.bookpack import BookManifest, DocSlotInfo, PagesDocument
from app.storage.pack_store import IMPORT_LOCK, EditionNotFound, PackStore, ProgressBlocked, utc_now_iso
from app.storage.page_integrity import OutdatedPages, validate_pages

logger = logging.getLogger(__name__)


class PageHealth(BaseModel):
    status: Literal["missing", "corrupt", "stale", "legacy", "ok", "unavailable"]
    detail: str
    can_repair: bool
    source_error: str | None = None
    source_issue: Literal["pdf_missing", "pdf_changed", "unavailable"] | None = None
    can_refresh_source: bool = False
    edition_id: str = "primary"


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
    allowed_exts = (".md", ".markdown") if source.source_type == "markdown" else (".epub",) if source.source_type == "epub" else (".pdf",)
    label = "Markdown" if source.source_type == "markdown" else ("EPUB" if source.source_type == "epub" else "PDF")
    src_path = Path(source.abs_path)
    rev = _revision(src_path)
    if not rev or not src_path.is_file() or src_path.suffix.lower() not in allowed_exts:
        raise MissingPDF(f"未找到本地原始 {label}，请恢复原文件或重新导入同一份 {label}")
    actual = compute_sha256(src_path) if fresh else _pdf_hash(src_path, rev)
    if not source.sha256 or actual != source.sha256:
        raise ChangedPDF(f"原始 {label} 指纹不匹配，请恢复导入时的版本")
    return src_path


@lru_cache(maxsize=64)
def _inspect(
    path: Path,
    revision: tuple[int, ...],
    sha: str,
    count: int,
    has_text: bool,
    slot: str = "primary",
) -> tuple[str, str]:
    try:
        doc = PagesDocument.model_validate_json(path.read_bytes())
        validate_pages(doc, sha, count, has_text=has_text, expected_slot=slot)
    except OutdatedPages as exc:
        return "stale", str(exc)
    except ValueError:
        return "corrupt", "逐页文本损坏或坐标校验失败"
    if doc.extractor_version is None:
        return "legacy", "旧版逐页文本未记录提取版本，仍可阅读"
    return "ok", "逐页文本与坐标正常" if has_text else "扫描件页序与尺寸正常"


def _resolve_doc_slot(manifest: BookManifest, edition_id: str) -> DocSlotInfo | None:
    if edition_id == "primary":
        return manifest.primary_doc
    if edition_id == "companion":
        return manifest.companion_doc
    entry = next((ed for ed in manifest.editions if ed.edition_id == edition_id), None)
    return entry.doc if entry is not None else None


def inspect_pages(
    store: PackStore,
    manifest: BookManifest,
    *,
    edition_id: str = "primary",
) -> PageHealth:
    doc = _resolve_doc_slot(manifest, edition_id)
    if doc is None:
        return PageHealth(
            status="unavailable",
            detail=f"未找到版本原件记录: {edition_id}",
            can_repair=False,
            can_refresh_source=False,
            edition_id=edition_id,
        )
    path = store.edition_dir(manifest.book_id, edition_id) / "pages.json"
    try:
        rev = _revision(path)
        if rev is None:
            status, detail = "missing", "逐页文本缺失"
        else:
            status, detail = _inspect(path, rev, doc.sha256, doc.page_count, doc.has_text_layer, edition_id)
    except (OSError, RepairConflict):
        return PageHealth(
            status="unavailable",
            detail="逐页文本暂不可读，请检查本地下载与权限",
            can_repair=False,
            can_refresh_source=False,
            edition_id=edition_id,
        )
    error = issue = None
    label = "Markdown" if doc.source_type == "markdown" else ("EPUB" if doc.source_type == "epub" else "PDF")
    try:
        check_source(manifest, edition_id=edition_id)
    except RepairConflict as exc:
        error = str(exc)
        issue = "pdf_missing" if isinstance(exc, MissingPDF) else (
            "pdf_changed" if isinstance(exc, ChangedPDF) else "unavailable"
        )
        if issue == "pdf_changed":
            error = f"原始 {label} 指纹已变化（内容或页数更新），可一键同步最新原件，保留导读、批注与问答"
    except OSError:
        issue = "unavailable"
        error = f"无法读取原始 {label}，请检查文件权限"
    return PageHealth(
        status=status,
        detail=detail,
        source_error=error,
        source_issue=issue,
        can_repair=not error,
        can_refresh_source=(issue == "pdf_changed"),
        edition_id=edition_id,
    )


# Concurrent repairs must not replace the same three files out of order.
_locks = [Lock() for _ in range(32)]


def refresh_source_document(
    store: PackStore,
    book_id: str,
    *,
    edition_id: str = "primary",
    replacement_path: Path | None = None,
) -> dict[str, object]:
    """Accept an updated source file in place (or from a new local copy), rebuilding derived files while preserving notes/prelude/QA."""
    from app.pipelines.content_refresh import collect_changed_segment_ids, mark_stale_alignments

    root = store.pack_dir(book_id)
    lock = _locks[hash(root) % len(_locks)]
    if not lock.acquire(blocking=False):
        raise RepairConflict("正在同步或修复，请稍后重试")
    try:
        manifest, resolved = store.resolve_edition(book_id, edition_id)
        if manifest.book_id != book_id:
            raise RepairConflict("书包标识不匹配")
        old_doc = resolved.doc
        allowed_exts = (".md", ".markdown") if old_doc.source_type == "markdown" else (".epub",) if old_doc.source_type == "epub" else (".pdf",)
        label = "Markdown" if old_doc.source_type == "markdown" else ("EPUB" if old_doc.source_type == "epub" else "PDF")
        src_path = Path(replacement_path) if replacement_path is not None else Path(old_doc.abs_path)
        rev = _revision(src_path)
        if not rev or not src_path.is_file() or src_path.suffix.lower() not in allowed_exts:
            raise MissingPDF(f"未找到本地原始 {label}，请恢复原文件或重新关联")

        actual_sha = compute_sha256(src_path)
        old_sha = old_doc.sha256
        old_pages = old_doc.page_count

        notes_by_page = None
        if old_doc.source_type == "epub":
            extracted, notes_by_page = extract_epub_book(
                src_path, profile=manifest.profile, title_override=resolved.label
            )
        elif old_doc.source_type == "markdown":
            extracted, notes_by_page = extract_markdown_book(
                src_path, profile=manifest.profile, title_override=resolved.label
            )
        else:
            extracted = extract_pdf_book(
                src_path, profile=manifest.profile, title_override=resolved.label
            )
        if extracted.pages.source_sha256 != actual_sha:
            raise RepairConflict("同步期间原文件再次变化，请重试")

        now = utc_now_iso()
        fresh_doc = extracted.manifest.primary_doc
        doc_updates: dict[str, object] = {
            "sha256": fresh_doc.sha256,
            "file_size_bytes": fresh_doc.file_size_bytes,
            "page_count": fresh_doc.page_count,
            "has_text_layer": fresh_doc.has_text_layer,
            "textless_pages": list(fresh_doc.textless_pages),
            "toc_source": fresh_doc.toc_source,
            "extracted_at": fresh_doc.extracted_at,
        }
        if replacement_path is not None:
            doc_updates["abs_path"] = str(src_path)

        new_overlay_doc = None
        new_overlay_notes = None
        clear_overlay = False
        if old_doc.source_type == "pdf" and old_doc.reflow_overlay is not None:
            prev_ov = old_doc.reflow_overlay
            try:
                ov_path = reject_symlink_path(Path(prev_ov.abs_path), "精排 Markdown 不允许为符号链接。")
                if not ov_path.is_file() or is_placeholder(ov_path.stat()):
                    raise ValueError("overlay unavailable")
                ov_doc, ov_notes, ov_sha, ov_mapped = build_pdf_overlay_from_markdown(
                    ov_path,
                    pdf_page_count=fresh_doc.page_count,
                    doc_slot=resolved.edition_id,
                    source_sha256=fresh_doc.sha256,
                    ignore_page_markers=prev_ov.ignore_page_markers,
                )
                if prev_ov.page_mapped and not ov_mapped:
                    clear_overlay = True
                else:
                    new_overlay_doc = ov_doc
                    new_overlay_notes = ov_notes
                    doc_updates["reflow_overlay"] = prev_ov.model_copy(
                        update={
                            "abs_path": str(ov_path),
                            "sha256": ov_sha,
                            "page_count": ov_doc.page_count,
                            "page_mapped": ov_mapped,
                            "ignore_page_markers": prev_ov.ignore_page_markers,
                            "updated_at": now,
                        }
                    )
            except Exception:
                clear_overlay = True
            if clear_overlay:
                doc_updates["reflow_overlay"] = None

        doc_copy = old_doc.model_copy(update=doc_updates)

        manifest_copy = manifest.model_copy(deep=True)
        if resolved.edition_id == "primary":
            manifest_copy.primary_doc = doc_copy
        elif resolved.edition_id == "companion":
            manifest_copy.companion_doc = doc_copy
        else:
            matched = False
            for entry in manifest_copy.editions:
                if entry.edition_id == resolved.edition_id:
                    entry.doc = doc_copy
                    entry.updated_at = now
                    matched = True
                    break
            if not matched:
                raise EditionNotFound(f"未找到版本: {resolved.edition_id}")
        manifest_copy.updated_at = now

        new_toc = extracted.toc.model_copy(update={"doc_slot": resolved.edition_id})
        new_pages = extracted.pages.model_copy(update={"doc_slot": resolved.edition_id})
        assign_chapter_ids(new_pages.pages, new_toc.nodes)

        new_smap = None
        if resolved.edition_id == "primary":
            old_smap = store.get_structure_map(book_id)
            new_smap = extracted.structure_map
            if (
                manifest.prelude_state.status == "ready"
                and old_smap.book_summary
                and "尚未生成导读总纲" not in old_smap.book_summary
            ):
                new_smap.book_summary = old_smap.book_summary

        prev_segments = store.get_segments(book_id, resolved.edition_id)
        rebuilt_segments = build_segments_document(
            resolved.edition_id,
            doc_copy,
            new_pages,
            new_toc,
            pack_dir=root,
            ocr_root=store.ocr_root(book_id, resolved.edition_id),
            prev_doc=prev_segments,
            overlay_doc_override=new_overlay_doc,
            use_overlay_override=bool(old_doc.source_type == "pdf" and old_doc.reflow_overlay is not None),
        )
        changed_ids = collect_changed_segment_ids(prev_segments, rebuilt_segments)

        slot_rel = (
            "primary"
            if resolved.edition_id == "primary"
            else ("companion" if resolved.edition_id == "companion" else f"editions/{resolved.edition_id}")
        )
        report: dict[str, int] = {"prelude": 0, "qa": 0, "unverified": 0}
        with TemporaryDirectory(prefix=".refresh-", dir=root) as temp:
            staged = PackStore(store.settings.model_copy(update={"data_dir": Path(temp)}))
            staged.save_manifest(manifest_copy, update_index=False)
            staged.save_toc(book_id, new_toc, slot=resolved.edition_id)
            staged.save_pages(book_id, new_pages, slot=resolved.edition_id)
            if notes_by_page is not None:
                staged.save_notes(book_id, notes_by_page, slot=resolved.edition_id)
            if new_overlay_doc is not None and new_overlay_notes is not None:
                staged.save_overlay_pages(book_id, new_overlay_doc, slot=resolved.edition_id)
                staged.save_overlay_notes(book_id, new_overlay_notes, slot=resolved.edition_id)
            staged.save_segments(book_id, rebuilt_segments, resolved.edition_id)
            if resolved.edition_id == "primary" and new_smap is not None:
                staged.save_structure_map(book_id, new_smap)
                index = CitationIndex(staged, book_id, force=True)
                _ = index.pages
                report = index.reverify(store.get_prelude_bundle(book_id), store.get_threads(book_id))

            if compute_sha256(src_path) != actual_sha:
                raise RepairConflict("同步期间原文件再次变化，请重试")

            replace_names = [
                f"{slot_rel}/toc.json",
                f"{slot_rel}/pages.json",
                f"{slot_rel}/segments.json",
            ]
            if notes_by_page is not None:
                replace_names.append(f"{slot_rel}/notes.json")
            if new_overlay_doc is not None and new_overlay_notes is not None:
                replace_names.extend([
                    f"{slot_rel}/reflow_overlay_pages.json",
                    f"{slot_rel}/reflow_overlay_notes.json",
                ])
            if resolved.edition_id == "primary":
                replace_names.extend([
                    "primary/structure_map.json",
                    "workspace/prelude_locations.json",
                    "workspace/qa_locations.json",
                ])
            # Publish manifest.json last right after pages.json to keep PackStore.get_pages consistent.
            replace_names.append("manifest.json")

            with IMPORT_LOCK:
                _, latest_res = store.resolve_edition(book_id, resolved.edition_id)
                if latest_res.doc.sha256 != old_sha or latest_res.doc.abs_path != old_doc.abs_path:
                    raise RepairConflict("同步期间书包发生变化，请重新检查")
                target_slot_dir = store.edition_dir(book_id, resolved.edition_id)
                target_slot_dir.mkdir(parents=True, exist_ok=True)
                if resolved.edition_id == "primary":
                    (root / "workspace").mkdir(parents=True, exist_ok=True)
                staged_root = staged.pack_dir(book_id)
                for name in replace_names:
                    os.replace(staged_root / name, root / name)
                if clear_overlay:
                    store.delete_overlay(book_id, slot=resolved.edition_id)
                _pdf_hash.cache_clear()
                _inspect.cache_clear()
                CitationIndex.forget_history(store, book_id)
                if resolved.edition_id == "primary":
                    try:
                        reading = store.get_reading_state(book_id)
                        clamped = max(1, min(doc_copy.page_count, reading.last_page or 1))
                        if reading.last_page != clamped:
                            reading.last_page = clamped
                            store.save_reading_state(book_id, reading)
                    except ProgressBlocked:
                        pass
                store.rebuild_index()

        try:
            mark_stale_alignments(
                store,
                book_id,
                store.get_manifest(book_id),
                resolved.edition_id,
                rebuilt_segments,
                changed_ids,
            )
        except Exception:
            logger.warning("同步原件后标记对齐过期失败: book=%s edition=%s", book_id, resolved.edition_id, exc_info=True)

        return {
            "edition_id": resolved.edition_id,
            "changed": old_sha != actual_sha,
            "old_sha256": old_sha[:12],
            "new_sha256": actual_sha[:12],
            "old_pages": old_pages,
            "pages": doc_copy.page_count,
            "prelude": report["prelude"],
            "qa": report["qa"],
            "unverified": report["unverified"],
        }
    finally:
        lock.release()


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
        elif manifest.primary_doc.source_type == "markdown":
            extracted, notes_by_page = extract_markdown_book(src_file, profile=manifest.profile, title_override=manifest.title)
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
