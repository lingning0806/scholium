"""Build persistent logical segments per edition and preserve UUIDs across reparses."""
from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from pathlib import Path
from uuid import uuid4

from app.citation_text import fold_text
from app.ingest.page_geometry import detect_horizontal_rules
from app.ingest.reflow import (
    build_epub_reflow_page,
    build_reflow_page,
    join_hyphenated_text,
)
from app.ingest.toc_filter import effective_toc, flatten_toc_nodes, toc_structure_digest
from app.pipelines.ocr_book import is_ocr_active_for_page, transcript
from app.pipelines.page_ocr import read_cached, source as ocr_source
from app.schemas.bookpack import (
    PAGE_EXTRACTION_VERSION,
    DocSlotInfo,
    PageData,
    PagesDocument,
    ReflowBlock,
    ReflowPage,
    TocDocument,
    TocNode,
)
from app.storage.page_integrity import validate_pages
from app.schemas.segments import (
    SegmentMigration,
    SegmentRecord,
    SegmentsDocument,
    SourceSpan,
)

_REFLOW_SEGMENT_VERSION = 2


def normalize_segment_text(text: str) -> str:
    """Normalize text for deterministic hash matching across line-break differences."""
    return fold_text(text).strip()


def segment_text_hash(text: str) -> str:
    norm = normalize_segment_text(text)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def _affix(text: str) -> tuple[str, str]:
    clean = " ".join(text.split())
    if len(clean) <= 32:
        return clean, clean
    return clean[:32], clean[-32:]


def _join_fragment_text(left: str, right: str) -> tuple[str, int]:
    """Join continuation across pages and return (merged_text, right_char_start)."""
    merged, start_off, _ = join_hyphenated_text(left, right)
    return merged, start_off


def _norm_heading_key(text: str) -> str:
    return re.sub(r"[\s·•\-—–:：()（）\[\]、.]+", "", text).lower()


def _matches_toc_node_title(block_text: str, node_title: str) -> bool:
    nb = _norm_heading_key(block_text)
    nt = _norm_heading_key(node_title)
    if not nb or not nt:
        return False
    if nb == nt:
        return True
    if min(len(nb), len(nt)) >= 4 and (nt in nb or nb in nt):
        return True
    return False


def _flatten_toc(toc: TocDocument) -> tuple[dict[str, str], dict[int, set[str]], list[TocNode]]:
    flat = flatten_toc_nodes(toc.nodes)
    toc_by_id = {n.node_id: n.title for n in flat}
    titles_by_page: dict[int, set[str]] = {}
    for node in flat:
        titles_by_page.setdefault(node.start_page, set()).add(node.title)
    return toc_by_id, titles_by_page, flat


def _resolve_chapter(
    page: PageData,
    flat_toc: list[TocNode],
    toc_by_id: dict[str, str],
    *,
    allow_page_fallback: bool = True,
) -> tuple[str | None, str | None]:
    if allow_page_fallback and page.chapter_node_id and page.chapter_node_id in toc_by_id:
        return page.chapter_node_id, toc_by_id[page.chapter_node_id]
    matching = [n for n in flat_toc if n.start_page <= page.page_num <= n.end_page]
    if matching:
        deepest = max(matching, key=lambda n: n.level)
        return deepest.node_id, deepest.title
    if allow_page_fallback:
        return page.chapter_node_id, None
    return None, None


def compute_source_revision(
    doc_info: DocSlotInfo,
    ocr_revisions: dict[int, str] | None = None,
    *,
    toc_digest: str | None = None,
) -> str:
    """Compute revision token reflecting source SHA, extraction, reflow, TOC, and active OCR."""
    base = f"{doc_info.sha256[:16]}:e{PAGE_EXTRACTION_VERSION}:r{_REFLOW_SEGMENT_VERSION}"
    if toc_digest:
        base = f"{base}:t{toc_digest}"
    if doc_info.reflow_overlay is not None:
        base = f"{base}:ov{doc_info.reflow_overlay.sha256[:8]}"
    if not ocr_revisions:
        return base
    joined = "|".join(f"{pg}:{rev}" for pg, rev in sorted(ocr_revisions.items()))
    ocr_digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:8]
    return f"{base}:o{ocr_digest}"


def resolve_reflow_pages(
    edition_id: str,
    doc_info: DocSlotInfo,
    pages_doc: PagesDocument,
    toc: TocDocument,
    *,
    start: int = 1,
    end: int | None = None,
    pack_dir: Path | None = None,
    ocr_root: Path | None = None,
    ocr_qualities_out: dict[int, str] | None = None,
    overlay_doc_override: PagesDocument | None = None,
    use_overlay_override: bool = False,
) -> tuple[list[ReflowPage], dict[int, str], dict[int, tuple[str | None, str | None]]]:
    """Build deterministic ReflowPage sequence and collect active OCR revisions."""
    total = pages_doc.page_count
    if total <= 0:
        return [], {}, {}
    safe_start = max(1, min(start, total))
    safe_end = total if end is None else min(total, max(safe_start, end))

    eff_toc, toc_was_junk = effective_toc(toc, total)
    toc_by_id, titles_by_page, flat_toc = _flatten_toc(eff_toc)
    is_structured = doc_info.source_type in ("epub", "markdown")
    resolved_ocr_root = (
        ocr_root
        if ocr_root is not None
        else (
            None
            if pack_dir is None
            else (
                pack_dir
                if edition_id == "primary"
                else (
                    pack_dir / "companion"
                    if edition_id == "companion"
                    else pack_dir / "editions" / edition_id
                )
            )
        )
    )
    overlay_doc: PagesDocument | None = None
    if not is_structured and doc_info.reflow_overlay is not None:
        if use_overlay_override:
            overlay_doc = overlay_doc_override
        elif resolved_ocr_root is not None:
            ov_dir = (
                resolved_ocr_root / "primary"
                if edition_id == "primary"
                else resolved_ocr_root
            )
            ov_path = ov_dir / "reflow_overlay_pages.json"
            if ov_path.is_file():
                try:
                    candidate = PagesDocument.model_validate_json(ov_path.read_bytes())
                    validate_pages(
                        candidate,
                        doc_info.sha256,
                        doc_info.reflow_overlay.page_count,
                        expected_slot=edition_id,
                    )
                    overlay_doc = candidate
                except Exception:
                    overlay_doc = None
    scanned = set(doc_info.textless_pages)
    ocr_revs: dict[int, str] = {}

    if overlay_doc is not None and not doc_info.reflow_overlay.page_mapped:
        out_ov: list[ReflowPage] = []
        ch_ov: dict[int, tuple[str | None, str | None]] = {}
        for ov_pg in overlay_doc.pages:
            if ov_pg.page_num < safe_start or (end is not None and ov_pg.page_num > end):
                continue
            ch_id, ch_title = _resolve_chapter(
                ov_pg,
                flat_toc,
                toc_by_id,
                allow_page_fallback=(not toc_was_junk and bool(flat_toc)),
            )
            ch_ov[ov_pg.page_num] = (ch_id, ch_title)
            out_ov.append(build_epub_reflow_page(ov_pg, chapter_title=ch_title))
        return out_ov, ocr_revs, ch_ov

    def _resolve_one(page_num: int) -> tuple[PageData, str, str | None]:
        raw = pages_doc.pages[page_num - 1]
        if not is_structured and resolved_ocr_root is not None:
            rec = read_cached(resolved_ocr_root, doc_info.sha256, page_num)
            if is_ocr_active_for_page(
                doc_info, page_num, rec, has_native_blocks=bool(raw.blocks)
            ):
                assert rec is not None
                meta = ocr_source(rec)
                tr_page = transcript(rec, total).pages[0]
                src = "ocr_reviewed" if meta.quality == "reviewed" else "ocr_machine"
                ocr_revs[page_num] = meta.revision
                if ocr_qualities_out is not None:
                    ocr_qualities_out[page_num] = meta.quality
                merged = raw.model_copy(update={"text": tr_page.text, "blocks": tr_page.blocks})
                return merged, src, meta.revision
            if not raw.blocks:
                return raw, "scan_only", None
        if not raw.blocks:
            return raw, "scan_only", None
        return raw, "native", None

    pdf_geom_path = (
        doc_info.abs_path
        if (not is_structured and doc_info.source_type == "pdf" and doc_info.abs_path)
        else None
    )

    prev_mid = False
    prev_role = "body"
    if not is_structured and safe_start > 1:
        prev_raw, prev_src, prev_rev = _resolve_one(safe_start - 1)
        prev_rp, prev_mid = build_reflow_page(
            prev_raw,
            toc_titles_on_page=titles_by_page.get(safe_start - 1),
            source=prev_src,
            ocr_revision=prev_rev,
            horizontal_rules=detect_horizontal_rules(pdf_geom_path, safe_start - 1) if pdf_geom_path else None,
        )
        prev_role = next((b.kind for b in reversed(prev_rp.blocks) if b.kind != "footnote"), "body")

    out_pages: list[ReflowPage] = []
    chapters: dict[int, tuple[str | None, str | None]] = {}
    for pnum in range(safe_start, safe_end + 1):
        pg, src, rev = _resolve_one(pnum)
        ch_id, ch_title = _resolve_chapter(
            pg,
            flat_toc,
            toc_by_id,
            allow_page_fallback=(not toc_was_junk and bool(flat_toc)),
        )
        chapters[pnum] = (ch_id, ch_title)
        if is_structured:
            reflowed = build_epub_reflow_page(pg, chapter_title=ch_title)
        elif overlay_doc is not None and pnum <= len(overlay_doc.pages) and overlay_doc.pages[pnum - 1].blocks:
            reflowed = build_epub_reflow_page(overlay_doc.pages[pnum - 1], chapter_title=ch_title)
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
                horizontal_rules=detect_horizontal_rules(pdf_geom_path, pnum) if pdf_geom_path else None,
            )
            prev_role = next((b.kind for b in reversed(reflowed.blocks) if b.kind != "footnote"), "body")
        out_pages.append(reflowed)
    return out_pages, ocr_revs, chapters


def _same_chapter(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return True
    return a == b


def _can_merge_continuation(
    active: SegmentRecord | None,
    blk: ReflowBlock,
    chapter_id: str | None,
    page_num: int,
    page_role: str,
) -> bool:
    if active is None or not blk.continued_from_prev or page_role != "body":
        return False
    if active.page_role != "body":
        return False
    if not active.fragments or active.fragments[-1].page_num != page_num - 1:
        return False
    if blk.kind not in ("paragraph", "quote") or active.kind != blk.kind:
        return False
    return _same_chapter(active.chapter_id, chapter_id)


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    len_ratio = min(len(a), len(b)) / max(len(a), len(b))
    if len_ratio < 0.35:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def reconcile_segments(
    prev_doc: SegmentsDocument,
    new_segments: list[SegmentRecord],
) -> tuple[list[SegmentRecord], list[SegmentMigration]]:
    """Preserve segment UUIDs across minor reparses and flag split/merged ambiguities."""
    old_segs = prev_doc.segments
    if not old_segs or not new_segments:
        migrations = [
            SegmentMigration(old_segment_id=seg.segment_id, new_segment_ids=[], reason="dropped")
            for seg in old_segs
        ]
        return new_segments, migrations

    n_old = len(old_segs)
    n_new = len(new_segments)
    assigned_old: dict[int, tuple[list[int], str]] = {}
    matched_new_to_old: dict[int, int] = {}

    old_by_hash: dict[str, list[int]] = {}
    new_by_hash: dict[str, list[int]] = {}
    for oi, seg in enumerate(old_segs):
        old_by_hash.setdefault(seg.normalized_hash, []).append(oi)
    for ni, seg in enumerate(new_segments):
        new_by_hash.setdefault(seg.normalized_hash, []).append(ni)

    # Pass 1: unique exact hash match.
    for h, old_idxs in old_by_hash.items():
        new_idxs = new_by_hash.get(h)
        if not new_idxs or len(old_idxs) != 1 or len(new_idxs) != 1:
            continue
        oi, ni = old_idxs[0], new_idxs[0]
        assigned_old[oi] = ([ni], "exact")
        matched_new_to_old[ni] = oi

    # Pass 2: duplicate exact hash disambiguation via neighbors + physical page proximity.
    def _neighbor_hashes(segs: list[SegmentRecord], idx: int) -> tuple[str | None, str | None]:
        prev_h = segs[idx - 1].normalized_hash if idx > 0 else None
        next_h = segs[idx + 1].normalized_hash if idx + 1 < len(segs) else None
        return prev_h, next_h

    def _first_page(seg: SegmentRecord) -> int:
        return seg.fragments[0].page_num if seg.fragments else 0

    for h, old_idxs in old_by_hash.items():
        new_idxs = new_by_hash.get(h)
        if not new_idxs:
            continue
        rem_old = [oi for oi in old_idxs if oi not in assigned_old]
        rem_new = [ni for ni in new_idxs if ni not in matched_new_to_old]
        if not rem_old or not rem_new:
            continue
        pairs: list[tuple[int, int, int, int]] = []
        for oi in rem_old:
            op, on = _neighbor_hashes(old_segs, oi)
            opg = _first_page(old_segs[oi])
            for ni in rem_new:
                np_, nn = _neighbor_hashes(new_segments, ni)
                ctx_score = (1 if op and op == np_ else 0) + (1 if on and on == nn else 0)
                page_dist = abs(_first_page(new_segments[ni]) - opg)
                pairs.append((-ctx_score, page_dist, oi, ni))
        pairs.sort()
        used_o: set[int] = set()
        used_n: set[int] = set()
        for _, _, oi, ni in pairs:
            if oi in used_o or ni in used_n:
                continue
            used_o.add(oi)
            used_n.add(ni)
            assigned_old[oi] = ([ni], "context")
            matched_new_to_old[ni] = oi

    # Pass 3: split (1 old -> >=2 contiguous new) and merge (>=2 contiguous old -> 1 new).
    unmatched_new_norms = {
        ni: normalize_segment_text(seg.text)
        for ni, seg in enumerate(new_segments)
        if ni not in matched_new_to_old
    }
    unmatched_old_norms = {
        oi: normalize_segment_text(seg.text)
        for oi, seg in enumerate(old_segs)
        if oi not in assigned_old
    }
    split_or_merged_new: set[int] = set()

    for oi, old_norm in sorted(unmatched_old_norms.items()):
        if len(old_norm) < 12 or oi in assigned_old:
            continue
        opg = _first_page(old_segs[oi])
        candidates = [
            ni for ni in sorted(unmatched_new_norms)
            if ni not in matched_new_to_old and ni not in split_or_merged_new
            and abs(_first_page(new_segments[ni]) - opg) <= 2
        ]
        for start in range(len(candidates)):
            run = [candidates[start]]
            combined = unmatched_new_norms[candidates[start]]
            for end in range(start + 1, min(start + 5, len(candidates))):
                if candidates[end] != run[-1] + 1:
                    break
                run.append(candidates[end])
                combined = f"{combined} {unmatched_new_norms[candidates[end]]}".strip()
                if len(combined) > len(old_norm) * 1.45:
                    break
                if _similar(old_norm, combined) >= 0.85:
                    assigned_old[oi] = (list(run), "split")
                    split_or_merged_new.update(run)
                    for rni in run:
                        new_segments[rni].stale = True
                    break
            if oi in assigned_old:
                break

    for ni, new_norm in sorted(unmatched_new_norms.items()):
        if len(new_norm) < 12 or ni in matched_new_to_old or ni in split_or_merged_new:
            continue
        npg = _first_page(new_segments[ni])
        candidates = [
            oi for oi in sorted(unmatched_old_norms)
            if oi not in assigned_old and abs(_first_page(old_segs[oi]) - npg) <= 2
        ]
        for start in range(len(candidates)):
            run = [candidates[start]]
            combined = unmatched_old_norms[candidates[start]]
            for end in range(start + 1, min(start + 5, len(candidates))):
                if candidates[end] != run[-1] + 1:
                    break
                run.append(candidates[end])
                combined = f"{combined} {unmatched_old_norms[candidates[end]]}".strip()
                if len(combined) > len(new_norm) * 1.45:
                    break
                if _similar(combined, new_norm) >= 0.85:
                    for roi in run:
                        assigned_old[roi] = ([ni], "merged")
                    split_or_merged_new.add(ni)
                    new_segments[ni].stale = True
                    break
            if ni in split_or_merged_new:
                break

    # Pass 4: local 1:1 fuzzy matching (adjacent pages, ratio >= 0.82).
    fuzzy_candidates: list[tuple[float, int, int]] = []
    for oi in range(n_old):
        if oi in assigned_old:
            continue
        old_seg = old_segs[oi]
        old_norm = unmatched_old_norms.get(oi, "")
        opg = _first_page(old_seg)
        for ni in range(n_new):
            if ni in matched_new_to_old or ni in split_or_merged_new:
                continue
            new_seg = new_segments[ni]
            if old_seg.kind != new_seg.kind or abs(_first_page(new_seg) - opg) > 1:
                continue
            ratio = _similar(old_norm, unmatched_new_norms.get(ni, ""))
            if ratio >= 0.82:
                fuzzy_candidates.append((-ratio, oi, ni))
    fuzzy_candidates.sort()
    for _, oi, ni in fuzzy_candidates:
        if oi in assigned_old or ni in matched_new_to_old:
            continue
        assigned_old[oi] = ([ni], "fuzzy")
        matched_new_to_old[ni] = oi

    for ni, oi in matched_new_to_old.items():
        new_segments[ni].segment_id = old_segs[oi].segment_id
        new_segments[ni].stale = False

    migrations: list[SegmentMigration] = []
    for oi, old_seg in enumerate(old_segs):
        entry = assigned_old.get(oi)
        if entry is None:
            migrations.append(
                SegmentMigration(old_segment_id=old_seg.segment_id, new_segment_ids=[], reason="dropped")
            )
            continue
        new_idxs, reason = entry
        migrations.append(
            SegmentMigration(
                old_segment_id=old_seg.segment_id,
                new_segment_ids=[new_segments[ni].segment_id for ni in new_idxs],
                reason=reason,  # type: ignore[arg-type]
            )
        )
    return new_segments, migrations


def build_segments_document(
    edition_id: str,
    doc_info: DocSlotInfo,
    pages_doc: PagesDocument,
    toc: TocDocument,
    *,
    pack_dir: Path | None = None,
    ocr_root: Path | None = None,
    prev_doc: SegmentsDocument | None = None,
    overlay_doc_override: PagesDocument | None = None,
    use_overlay_override: bool = False,
) -> SegmentsDocument:
    """Build persisted SegmentsDocument from extracted pages + TOC (read-only on sources)."""
    eff_toc, toc_was_junk = effective_toc(toc, pages_doc.page_count)
    flat_toc = flatten_toc_nodes(eff_toc.nodes)
    nodes_starting_on_page: dict[int, list[TocNode]] = {}
    for node in flat_toc:
        nodes_starting_on_page.setdefault(node.start_page, []).append(node)

    ocr_qualities: dict[int, str] = {}
    reflow_pages, ocr_revs, _ = resolve_reflow_pages(
        edition_id,
        doc_info,
        pages_doc,
        eff_toc,
        pack_dir=pack_dir,
        ocr_root=ocr_root,
        ocr_qualities_out=ocr_qualities,
        overlay_doc_override=overlay_doc_override,
        use_overlay_override=use_overlay_override,
    )
    toc_digest = toc_structure_digest(eff_toc)
    revision = compute_source_revision(doc_info, ocr_revs or None, toc_digest=toc_digest)
    segments: list[SegmentRecord] = []

    def _merge_text_source(cur: str, page_src: str) -> str:
        if cur == "ocr_machine" or page_src == "ocr_machine":
            return "ocr_machine"
        if cur == "ocr_reviewed" or page_src == "ocr_reviewed":
            return "ocr_reviewed"
        return "native"

    def _deepest_covering(pnum: int) -> TocNode | None:
        covering = [n for n in flat_toc if n.start_page <= pnum <= n.end_page]
        if not covering:
            return None
        return max(covering, key=lambda n: n.level)

    active_node: TocNode | None = None
    activated_ids: set[str] = set()
    last_continuable: SegmentRecord | None = None

    for rpage in reflow_pages:
        pnum = rpage.page_num
        page_src = rpage.source if rpage.source in ("ocr_machine", "ocr_reviewed") else "native"
        page_low = ocr_qualities.get(pnum) == "low"

        if rpage.page_role != "body" or not rpage.blocks:
            last_continuable = None

        pending_starts = [
            n for n in nodes_starting_on_page.get(pnum, []) if n.node_id not in activated_ids
        ]
        matched_blocks: dict[int, TocNode] = {}
        if pending_starts:
            remaining = list(pending_starts)
            for b_idx, blk in enumerate(rpage.blocks):
                if blk.continued_from_prev:
                    continue
                if blk.kind != "heading" and len(blk.text.strip()) > 95:
                    continue
                for idx_n, node in enumerate(remaining):
                    if _matches_toc_node_title(blk.text, node.title):
                        matched_blocks[b_idx] = node
                        remaining.pop(idx_n)
                        break

        fallback_node_id = (
            pages_doc.pages[pnum - 1].chapter_node_id
            if (not toc_was_junk and flat_toc and 1 <= pnum <= len(pages_doc.pages))
            else None
        )

        for b_idx, blk in enumerate(rpage.blocks):
            clean_text = blk.text.strip()
            if not clean_text:
                continue

            # Update block-level active chapter only at matching heading or non-continuation boundary.
            if b_idx in matched_blocks:
                active_node = matched_blocks[b_idx]
                activated_ids.add(active_node.node_id)
            elif not blk.continued_from_prev and not matched_blocks:
                if pending_starts:
                    active_node = pending_starts[-1]
                    for pn_node in pending_starts:
                        activated_ids.add(pn_node.node_id)
                    pending_starts = []
                elif active_node is None or active_node.end_page < pnum:
                    active_node = _deepest_covering(pnum)

            if active_node is not None:
                ch_id: str | None = active_node.node_id
                ch_title: str | None = active_node.title
            elif fallback_node_id and not blk.continued_from_prev:
                ch_id, ch_title = fallback_node_id, None
            else:
                ch_id, ch_title = None, None

            if blk.kind == "footnote":
                pref, suff = _affix(clean_text)
                segments.append(
                    SegmentRecord(
                        segment_id=f"seg_{uuid4().hex[:12]}",
                        edition_id=edition_id,
                        source_revision=revision,
                        kind="footnote",
                        level=0,
                        chapter_id=ch_id,
                        chapter_title=ch_title,
                        text=clean_text,
                        normalized_hash=segment_text_hash(clean_text),
                        prefix=pref,
                        suffix=suff,
                        margin_markers=list(blk.margin_markers),
                        text_source=page_src,  # type: ignore[arg-type]
                        ocr_low_confidence=page_low,
                        page_role=rpage.page_role,
                        fragments=[
                            SourceSpan(
                                page_num=pnum,
                                page_label=rpage.page_label,
                                block_ids=list(blk.source_block_ids),
                                bbox=list(blk.bbox),
                                text=clean_text,
                                char_start=0,
                                char_end=len(clean_text),
                                reflow_block_id=blk.block_id,
                                margin_markers=list(blk.margin_markers),
                            )
                        ],
                    )
                )
                continue

            if _can_merge_continuation(last_continuable, blk, ch_id, pnum, rpage.page_role) and last_continuable is not None:
                merged_text, start_off, stripped_hyphen = join_hyphenated_text(
                    last_continuable.text, clean_text
                )
                if stripped_hyphen and last_continuable.fragments:
                    last_continuable.fragments[-1].char_end = min(
                        last_continuable.fragments[-1].char_end, start_off
                    )
                span = SourceSpan(
                    page_num=pnum,
                    page_label=rpage.page_label,
                    block_ids=list(blk.source_block_ids),
                    bbox=list(blk.bbox),
                    text=clean_text,
                    char_start=start_off,
                    char_end=len(merged_text),
                    reflow_block_id=blk.block_id,
                    margin_markers=list(blk.margin_markers),
                )
                last_continuable.text = merged_text
                last_continuable.normalized_hash = segment_text_hash(merged_text)
                last_continuable.prefix, last_continuable.suffix = _affix(merged_text)
                last_continuable.margin_markers = list(
                    dict.fromkeys([*last_continuable.margin_markers, *blk.margin_markers])
                )
                last_continuable.text_source = _merge_text_source(
                    last_continuable.text_source, page_src
                )  # type: ignore[assignment]
                last_continuable.ocr_low_confidence = last_continuable.ocr_low_confidence or page_low
                last_continuable.fragments.append(span)
                continue

            pref, suff = _affix(clean_text)
            seg_kind = blk.kind if blk.kind in ("heading", "paragraph", "quote", "footnote") else "paragraph"
            new_seg = SegmentRecord(
                segment_id=f"seg_{uuid4().hex[:12]}",
                edition_id=edition_id,
                source_revision=revision,
                kind=seg_kind,  # type: ignore[arg-type]
                level=blk.level,
                chapter_id=ch_id,
                chapter_title=ch_title,
                text=clean_text,
                normalized_hash=segment_text_hash(clean_text),
                prefix=pref,
                suffix=suff,
                margin_markers=list(blk.margin_markers),
                text_source=page_src,  # type: ignore[arg-type]
                ocr_low_confidence=page_low,
                page_role=rpage.page_role,
                fragments=[
                    SourceSpan(
                        page_num=pnum,
                        page_label=rpage.page_label,
                        block_ids=list(blk.source_block_ids),
                        bbox=list(blk.bbox),
                        text=clean_text,
                        char_start=0,
                        char_end=len(clean_text),
                        reflow_block_id=blk.block_id,
                        margin_markers=list(blk.margin_markers),
                    )
                ],
            )
            segments.append(new_seg)
            if blk.kind in ("paragraph", "quote") and rpage.page_role == "body":
                last_continuable = new_seg
            else:
                last_continuable = None

    migrations: list[SegmentMigration] = []
    if prev_doc is not None:
        segments, migrations = reconcile_segments(prev_doc, segments)

    return SegmentsDocument(
        edition_id=edition_id,
        source_sha256=doc_info.sha256,
        source_revision=revision,
        segment_count=len(segments),
        segments=segments,
        migrations=migrations,
    )


def index_segments_by_page_block(
    seg_doc: SegmentsDocument,
) -> tuple[dict[tuple[int, str], tuple[str, int, int]], dict[tuple[int, tuple[str, ...]], tuple[str, int, int]]]:
    """Build fast lookup tables from page blocks to (segment_id, fragment_index, fragment_count)."""
    by_reflow: dict[tuple[int, str], tuple[str, int, int]] = {}
    by_source: dict[tuple[int, tuple[str, ...]], tuple[str, int, int]] = {}
    for seg in seg_doc.segments:
        total = max(1, len(seg.fragments))
        for idx, frag in enumerate(seg.fragments):
            info = (seg.segment_id, idx, total)
            if frag.reflow_block_id:
                by_reflow[(frag.page_num, frag.reflow_block_id)] = info
            if frag.block_ids:
                by_source[(frag.page_num, tuple(frag.block_ids))] = info
    return by_reflow, by_source
