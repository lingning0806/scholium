"""Shared derived-data lifecycle refresh (segments -> stale check -> local realign)."""
from __future__ import annotations

import logging
from typing import Iterable

from app.ingest.segments import (
    build_segments_document,
    compute_source_revision,
)
from app.ingest.toc_filter import effective_toc, toc_structure_digest
from app.pipelines.alignment_engine import (
    realign_local_window,
)
from app.pipelines.citation_index import CitationIndex
from app.pipelines.ocr_book import is_ocr_active_for_page
from app.pipelines.page_ocr import cached_page_numbers, read_cached
from app.schemas.alignment import AlignmentFile
from app.schemas.bookpack import BookManifest, DocSlotInfo, TocDocument
from app.schemas.segments import SegmentsDocument
from app.storage.pack_store import IMPORT_LOCK, PackStore, utc_now_iso

logger = logging.getLogger(__name__)


def ocr_revisions_for_doc(
    store: PackStore,
    book_id: str,
    edition_id: str,
    doc_info: DocSlotInfo,
) -> dict[int, str]:
    """Collect active OCR revisions keyed by 1-based page number."""
    if doc_info.source_type in ("epub", "markdown"):
        return {}
    if doc_info.reflow_overlay is not None and not doc_info.reflow_overlay.page_mapped:
        return {}
    ocr_root = store.ocr_root(book_id, edition_id)
    try:
        pages_doc = store.get_pages(book_id, slot=edition_id)
    except (FileNotFoundError, ValueError):
        pages_doc = None
    revs: dict[int, str] = {}
    for pnum in cached_page_numbers(ocr_root, doc_info.sha256, doc_info.page_count):
        rec = read_cached(ocr_root, doc_info.sha256, pnum)
        has_native = (
            bool(pages_doc.pages[pnum - 1].blocks)
            if pages_doc is not None and 1 <= pnum <= len(pages_doc.pages)
            else True
        )
        if rec is not None and is_ocr_active_for_page(doc_info, pnum, rec, has_native_blocks=has_native):
            revs[pnum] = rec.revision
    return revs


def expected_segments_revision(
    store: PackStore,
    book_id: str,
    edition_id: str,
    doc_info: DocSlotInfo,
    toc: TocDocument,
) -> str:
    """Compute expected SegmentsDocument.source_revision including effective TOC & active OCR."""
    eff_toc, _ = effective_toc(toc, doc_info.page_count)
    toc_digest = toc_structure_digest(eff_toc)
    ocr_revs = ocr_revisions_for_doc(store, book_id, edition_id, doc_info)
    return compute_source_revision(doc_info, ocr_revs or None, toc_digest=toc_digest)


def collect_changed_segment_ids(
    prev_doc: SegmentsDocument | None,
    new_doc: SegmentsDocument,
) -> set[str]:
    """Identify split/merged/dropped IDs plus retained UUIDs whose text or spans changed."""
    changed: set[str] = {
        m.old_segment_id
        for m in new_doc.migrations
        if m.reason in ("split", "merged", "dropped")
    } | {seg.segment_id for seg in new_doc.segments if seg.stale}
    if prev_doc is not None:
        old_by_id = {s.segment_id: s for s in prev_doc.segments}
        for seg in new_doc.segments:
            old = old_by_id.get(seg.segment_id)
            if old is None:
                continue
            if old.normalized_hash != seg.normalized_hash:
                changed.add(seg.segment_id)
            elif [(f.page_num, f.bbox) for f in old.fragments] != [
                (f.page_num, f.bbox) for f in seg.fragments
            ]:
                changed.add(seg.segment_id)
    return changed


def mark_stale_alignments(
    store: PackStore,
    book_id: str,
    manifest: BookManifest,
    rebuilt_edition_id: str,
    seg_doc: SegmentsDocument,
    changed_ids: set[str] | None = None,
) -> bool:
    """Mark affected alignment links stale without dropping preserved manual anchors."""
    eff_changed = (
        changed_ids
        if changed_ids is not None
        else (
            {
                m.old_segment_id
                for m in seg_doc.migrations
                if m.reason in ("split", "merged", "dropped")
            }
            | {seg.segment_id for seg in seg_doc.segments if seg.stale}
        )
    )
    if not eff_changed:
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
            if any(sid in eff_changed for sid in ids):
                link.stale = True
                touched = True
        if touched:
            if is_pivot:
                align.pivot_revision = seg_doc.source_revision
            else:
                align.target_revision = seg_doc.source_revision
            store.save_edition_alignment(book_id, entry.edition_id, align)
            entry.alignment.status = "stale"
            manifest_dirty = True
    if manifest_dirty:
        store.save_manifest(manifest)
    return manifest_dirty


def sync_edition_segments(
    store: PackStore,
    book_id: str,
    edition_id: str,
    doc_info: DocSlotInfo,
    *,
    persist: bool = True,
    sync_ocr: bool = False,
    force_rebuild: bool = False,
    manifest: BookManifest | None = None,
) -> tuple[SegmentsDocument, bool, set[str]]:
    """Return up-to-date SegmentsDocument, whether it was rebuilt, and changed segment IDs."""
    seg_doc = store.get_segments(book_id, edition_id)
    toc = store.get_toc(book_id, slot=edition_id)
    needs_rebuild = seg_doc is None or force_rebuild
    if not needs_rebuild and sync_ocr and seg_doc is not None:
        expected_rev = expected_segments_revision(store, book_id, edition_id, doc_info, toc)
        if seg_doc.source_revision != expected_rev:
            needs_rebuild = True
    if not needs_rebuild and seg_doc is not None:
        return seg_doc, False, set()

    pages_doc = store.get_pages(book_id, slot=edition_id)
    prev_doc = seg_doc
    new_doc = build_segments_document(
        edition_id,
        doc_info,
        pages_doc,
        toc,
        pack_dir=store.pack_dir(book_id),
        ocr_root=store.ocr_root(book_id, edition_id),
        prev_doc=prev_doc,
    )
    changed_ids = collect_changed_segment_ids(prev_doc, new_doc)
    if persist:
        store.save_segments(book_id, new_doc, edition_id)
        if prev_doc is not None and manifest is not None:
            mark_stale_alignments(store, book_id, manifest, edition_id, new_doc, changed_ids)
    return new_doc, True, changed_ids


def _anchor_sig(alignment: AlignmentFile) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    return [
        (a.anchor_id, tuple(a.pivot_segment_ids), tuple(a.edition_segment_ids))
        for a in alignment.manual_anchors
    ]


def refresh_after_ocr_change(
    store: PackStore,
    book_id: str,
    edition_id: str,
    *,
    auto_local_realign: bool = True,
) -> None:
    """Rebuild affected edition segments and locally realign stale windows safely."""
    manifest, resolved = store.resolve_edition(book_id, edition_id)
    is_pivot = resolved.edition_id == manifest.alignment_pivot_id
    with IMPORT_LOCK:
        # Hold lock only briefly when checking/persisting; rebuild outside lock for large books.
        latest_manifest, latest_res = store.resolve_edition(book_id, resolved.edition_id)
        expected_sha = latest_res.doc.sha256

    # Auto-populate TOC for textless PDFs once OCR pages yield TOC/headings (zero extra OCR cost).
    if not latest_res.doc.has_text_layer:
        cur_toc = store.get_toc(book_id, slot=resolved.edition_id)
        eff_cur_toc, _ = effective_toc(cur_toc, latest_res.doc.page_count)
        if not eff_cur_toc.nodes:
            try:
                from app.pipelines.ocr_toc import rebuild_ocr_toc

                rebuild_ocr_toc(
                    store,
                    book_id,
                    resolved.edition_id,
                    scan_front_pages=False,
                )
            except Exception:
                logger.exception(
                    "OCR 后自动重建目录失败: book=%s edition=%s",
                    book_id,
                    resolved.edition_id,
                )

    rebuilt_doc, rebuilt, changed_ids = sync_edition_segments(
        store,
        book_id,
        resolved.edition_id,
        latest_res.doc,
        persist=False,
        sync_ocr=True,
    )

    if rebuilt:
        with IMPORT_LOCK:
            cur_manifest, cur_res = store.resolve_edition(book_id, resolved.edition_id)
            if cur_res.doc.sha256 != expected_sha:
                return
            store.save_segments(book_id, rebuilt_doc, resolved.edition_id)
            mark_stale_alignments(
                store, book_id, cur_manifest, resolved.edition_id, rebuilt_doc, changed_ids
            )
            CitationIndex.forget_history(store, book_id)

    if not auto_local_realign:
        return

    manifest = store.get_manifest(book_id)
    affected_entries: Iterable = (
        manifest.editions
        if is_pivot
        else ([resolved.entry] if resolved.entry is not None else [])
    )
    for entry in affected_entries:
        align = store.get_edition_alignment(book_id, entry.edition_id)
        if not align.segment_links:
            continue
        _, pivot_res = store.resolve_edition(book_id, manifest.alignment_pivot_id)
        _, target_res = store.resolve_edition(book_id, entry.edition_id)
        pivot_segs, _, _ = sync_edition_segments(
            store, book_id, pivot_res.edition_id, pivot_res.doc, persist=True, sync_ocr=True, manifest=manifest
        )
        target_segs, _, _ = sync_edition_segments(
            store, book_id, target_res.edition_id, target_res.doc, persist=True, sync_ocr=True, manifest=manifest
        )
        if (
            align.pivot_revision == pivot_segs.source_revision
            and align.target_revision == target_segs.source_revision
            and not any(lnk.stale for lnk in align.segment_links)
        ):
            continue

        initial_sig = _anchor_sig(align)
        pivot_pages = store.get_pages(book_id, slot=pivot_res.edition_id)
        target_pages = store.get_pages(book_id, slot=target_res.edition_id)
        pivot_toc = store.get_toc(book_id, slot=pivot_res.edition_id)
        target_toc = store.get_toc(book_id, slot=target_res.edition_id)

        updated_align = realign_local_window(
            alignment=align,
            pivot_doc=pivot_res.doc,
            target_doc=target_res.doc,
            pivot_pages=pivot_pages,
            target_pages=target_pages,
            pivot_toc=pivot_toc,
            target_toc=target_toc,
            pivot_segments=pivot_segs,
            target_segments=target_segs,
            changed_pivot_ids=changed_ids if is_pivot else None,
            changed_target_ids=None if is_pivot else changed_ids,
        )
        now = utc_now_iso()
        with IMPORT_LOCK:
            lm, lt = store.resolve_edition(book_id, entry.edition_id)
            _, lp = store.resolve_edition(book_id, lm.alignment_pivot_id)
            if lt.entry is None or lt.doc.sha256 != target_res.doc.sha256 or lp.doc.sha256 != pivot_res.doc.sha256:
                continue
            cur_align = store.get_edition_alignment(book_id, entry.edition_id)
            if _anchor_sig(cur_align) != initial_sig:
                continue
            cur_p_segs = store.get_segments(book_id, lp.edition_id)
            cur_t_segs = store.get_segments(book_id, lt.edition_id)
            if (cur_p_segs and cur_p_segs.source_revision != pivot_segs.source_revision) or (
                cur_t_segs and cur_t_segs.source_revision != target_segs.source_revision
            ):
                continue
            store.save_edition_alignment(book_id, entry.edition_id, updated_align)
            lt.entry.alignment.status = (
                "stale" if any(lnk.stale for lnk in updated_align.segment_links) else "ready"
            )
            lt.entry.alignment.updated_at = now
            lt.entry.updated_at = now
            store.save_manifest(lm)
            CitationIndex.forget_history(store, book_id)
