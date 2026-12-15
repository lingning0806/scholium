"""Read-only inline footnote and chapter-endnote resolution for Reflow pages."""
from __future__ import annotations

from collections import OrderedDict
import re

from app.schemas.bookpack import (
    InlineNoteItem,
    PagesDocument,
    ReflowBlock,
    TocDocument,
    TocNode,
)

# Inline body marker: 〔3〕, [3], or ①–⑳ (excludes Stegmüller/Bekker/year tags like 〔A189/B234〕 or [1994]).
_INLINE_NOTE_RE = re.compile(
    r"(〔(\d{1,3})〕|\[(\d{1,3})\]|([\u2460-\u2473]))"
)

# Definition line start inside page footnote blocks or chapter-endnote sections.
_NOTE_DEF_RE = re.compile(
    r"^\s*(?:〔(\d{1,3})〕|\[(\d{1,3})\]|([\u2460-\u2473])|(\d{1,3})(?:[.)、]|(?=\s+(?!年|月|日|世纪)\S)))\s*(.+)$",
    re.DOTALL,
)

_NOTES_SECTION_RE = re.compile(
    r"(?:注释|尾注|脚注|\bNotes?\b|\bEndnotes?\b|\bAnmerkungen\b)",
    re.IGNORECASE,
)

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]$")
_CJK_LEAD_RE = re.compile(r"^[\u4e00-\u9fff]")


def _join_note_text(prev: str, nxt: str) -> str:
    left = prev.rstrip()
    right = nxt.lstrip()
    if not left:
        return right
    if not right:
        return left
    if left.endswith("-") and right[:1].isascii() and right[:1].isalpha():
        return left[:-1] + right
    if _CJK_CHAR_RE.search(left) and _CJK_LEAD_RE.search(right):
        return left + right
    return left + " " + right


def _extract_inline_markers(blocks: list[ReflowBlock]) -> list[tuple[str, str]]:
    """Return ordered deduplicated (label, raw_marker) pairs appearing in non-footnote blocks."""
    seen: set[str] = set()
    refs: list[tuple[str, str]] = []
    for blk in blocks:
        if blk.kind == "footnote":
            continue
        for match in _INLINE_NOTE_RE.finditer(blk.text):
            raw_marker = match.group(1)
            if match.group(2):
                label = match.group(2)
            elif match.group(3):
                label = match.group(3)
            else:
                ch = match.group(4)
                label = str(ord(ch) - 0x2460 + 1)
            if int(label) <= 0 or int(label) > 300:
                continue
            if label in seen:
                continue
            seen.add(label)
            refs.append((label, raw_marker))
    return refs


def _parse_note_entries(
    segments: list[tuple[int, str]],
) -> dict[str, tuple[str, int]]:
    """Parse sequential numbered entries from (page_num, block_text) tuples."""
    entries: dict[str, tuple[str, int]] = {}
    current_label: str | None = None
    current_page = 1
    current_text = ""
    last_num: int | None = None

    def flush() -> None:
        nonlocal current_label, current_text
        if current_label and current_text.strip() and current_label not in entries:
            entries[current_label] = (current_text.strip(), current_page)
        current_label = None
        current_text = ""

    for pg_num, raw_text in segments:
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        for ln_idx, line in enumerate(lines):
            m = _NOTE_DEF_RE.match(line)
            if m:
                bracket_num = m.group(1) or m.group(2)
                circled = m.group(3)
                bare_num = m.group(4)
                body = (m.group(5) or "").strip()
                if bracket_num:
                    lbl = str(int(bracket_num))
                elif circled:
                    lbl = str(ord(circled) - 0x2460 + 1)
                else:
                    lbl = str(int(bare_num))
                num = int(lbl)
                is_bare = bare_num is not None
                plausible = 1 <= num <= 300 and (
                    not is_bare
                    or last_num is None
                    or 0 < num - last_num <= 12
                )
                # Bare numbers mid-block can occur on line wraps; require start of block or sequential increment.
                if plausible and (not is_bare or ln_idx == 0 or (last_num is not None and num == last_num + 1)):
                    flush()
                    current_label = lbl
                    current_page = pg_num
                    current_text = body
                    last_num = num
                    continue
            if current_label is not None:
                current_text = _join_note_text(current_text, line)

    flush()
    return entries


def _find_notes_section(nodes: list[TocNode], page_num: int) -> TocNode | None:
    """Find the chapter-scoped notes/endnotes section covering or following page_num."""
    best_path: list[TocNode] = []

    def walk(siblings: list[TocNode], path: list[TocNode]) -> None:
        nonlocal best_path
        for node in siblings:
            if node.start_page <= page_num <= node.end_page:
                cur_path = [*path, node]
                if len(cur_path) > len(best_path):
                    best_path = cur_path
                if node.children:
                    walk(node.children, cur_path)

    walk(nodes, [])
    if not best_path:
        return None

    # If the reader is already inside the notes section, do not treat its numbers as anchors.
    if any(_NOTES_SECTION_RE.search(n.title) for n in best_path):
        return None

    # Search from innermost containing ancestor upward for a sibling/child notes section at or after page_num.
    for ancestor in reversed(best_path):
        for child in ancestor.children:
            if _NOTES_SECTION_RE.search(child.title) and child.end_page >= page_num:
                return child
    return None


_SECTION_CACHE: OrderedDict[tuple[str, str, int, int, str], dict[str, tuple[str, int]]] = OrderedDict()
_SECTION_CACHE_MAX = 64


def _cached_section_notes(
    book_id: str,
    source_sha256: str,
    start_page: int,
    end_page: int,
    section_title: str,
    pages_doc_ref: PagesDocument,
) -> dict[str, tuple[str, int]]:
    # Fall back to page_count if test fixtures omit payload_sha256.
    sig = pages_doc_ref.payload_sha256 or f"n{pages_doc_ref.page_count}"
    key = (book_id, source_sha256, start_page, end_page, sig)
    if key in _SECTION_CACHE:
        _SECTION_CACHE.move_to_end(key)
        return _SECTION_CACHE[key]
    segments: list[tuple[int, str]] = []
    norm_title = section_title.strip()
    for pno in range(max(1, start_page), min(pages_doc_ref.page_count, end_page) + 1):
        pg = pages_doc_ref.pages[pno - 1]
        for blk in pg.blocks:
            if blk.kind == "header_footer":
                continue
            txt = blk.text.strip()
            if not txt:
                continue
            if blk.kind == "heading" and (txt == norm_title or norm_title in txt):
                continue
            segments.append((pno, txt))
    parsed = _parse_note_entries(segments)
    _SECTION_CACHE[key] = parsed
    while len(_SECTION_CACHE) > _SECTION_CACHE_MAX:
        _SECTION_CACHE.popitem(last=False)
    return parsed


def resolve_page_notes(
    *,
    book_id: str,
    source_sha256: str,
    page_num: int,
    reflow_blocks: list[ReflowBlock],
    pages_doc: PagesDocument,
    toc: TocDocument,
    stored_epub_notes: list[InlineNoteItem] | None = None,
) -> list[InlineNoteItem]:
    """Resolve inline markers on a Reflow page against EPUB notes, page footnotes, or chapter endnotes."""
    if stored_epub_notes:
        return list(stored_epub_notes)

    markers = _extract_inline_markers(reflow_blocks)
    if not markers:
        return []

    page_footnotes = _parse_note_entries(
        [(page_num, blk.text) for blk in reflow_blocks if blk.kind == "footnote"]
    )

    resolved: list[InlineNoteItem] = []
    missing: list[tuple[str, str]] = []
    for label, raw_marker in markers:
        hit = page_footnotes.get(label)
        if hit:
            resolved.append(
                InlineNoteItem(
                    label=label,
                    raw_marker=raw_marker,
                    text=hit[0],
                    source="page_footnote",
                    target_page=page_num,
                )
            )
        else:
            missing.append((label, raw_marker))

    if missing and toc.nodes:
        notes_node = _find_notes_section(toc.nodes, page_num)
        if notes_node is not None:
            endnote_map = _cached_section_notes(
                book_id,
                source_sha256,
                notes_node.start_page,
                notes_node.end_page,
                notes_node.title,
                pages_doc,
            )
            for label, raw_marker in missing:
                hit = endnote_map.get(label)
                if hit:
                    resolved.append(
                        InlineNoteItem(
                            label=label,
                            raw_marker=raw_marker,
                            text=hit[0],
                            source="chapter_endnote",
                            target_page=hit[1],
                        )
                    )

    order = {lbl: idx for idx, (lbl, _) in enumerate(markers)}
    resolved.sort(key=lambda item: order.get(item.label, 9999))
    return resolved
