"""Read-only inline footnote and chapter-endnote resolution for Reflow pages."""
from __future__ import annotations

from collections import OrderedDict
import re

from app.ingest.reflow import join_hyphenated_text
from app.schemas.bookpack import (
    InlineNoteItem,
    PagesDocument,
    ReflowBlock,
    TocDocument,
    TocNode,
)

# Inline body marker: 〔3〕, 〔注3〕, 〔译注3〕, [3], [原注3], or ①–㊿ (excludes Stegmüller/Bekker/year tags like 〔A189/B234〕 or [1994]).
_INLINE_NOTE_RE = re.compile(
    r"(〔((?:译注|原注|注)?\d{1,3})〕|\[((?:译注|原注|注)?\d{1,3})\]|([\u2460-\u2473\u3251-\u325f\u32b1-\u32bf]))"
)

# Definition line start inside page footnote blocks or chapter-endnote sections.
_NOTE_DEF_RE = re.compile(
    r"^\s*(?:〔((?:译注|原注|注)?\d{1,3})〕|\[((?:译注|原注|注)?\d{1,3})\]|([\u2460-\u2473\u3251-\u325f\u32b1-\u32bf])|(\d{1,3})(?:[.)、]|(?=\s+(?!年|月|日|世纪)\S)))\s*(.+)$",
    re.DOTALL,
)

# Block-start numbered entry in an endnote section for back-linking to body markers.
_ENDNOTE_HEAD_RE = re.compile(
    r"^\s*(〔((?:译注|原注|注)\d{1,3}|\d{1,3})〕|\[((?:译注|原注|注)\d{1,3}|\d{1,3})\]|((?:译注|原注|注)\d{1,3})(?:[.)、]|(?=\s+\S))|([\u2460-\u2473\u3251-\u325f\u32b1-\u32bf])|(\d{1,3})(?:[.)、]|(?=\s+(?!年|月|日|世纪|卷|章|节|页|版|次|个|种)\S)))"
)

_UNICODE_SUP_TRANS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_UNICODE_SUP_NUM_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,3}")


def _circled_to_int(ch: str) -> int | None:
    if not ch or len(ch) != 1:
        return None
    cp = ord(ch)
    if 0x2460 <= cp <= 0x2473:  # ①–⑳ (1–20)
        return cp - 0x2460 + 1
    if 0x3251 <= cp <= 0x325F:  # ㉑–㉟ (21–35)
        return cp - 0x3251 + 21
    if 0x32B1 <= cp <= 0x32BF:  # ㊱–㊿ (36–50)
        return cp - 0x32B1 + 36
    return None


def _normalize_bracket_label(raw: str) -> str | None:
    s = raw.strip()
    if s.isdigit():
        val = int(s)
        return str(val) if 1 <= val <= 300 else None
    m = re.fullmatch(r"(译注|原注|注)(\d{1,3})", s)
    if m:
        val = int(m.group(2))
        return f"{m.group(1)}{val}" if 1 <= val <= 300 else None
    return None

_NOTES_SECTION_RE = re.compile(
    r"(?:注释|尾注|脚注|\bNotes?\b|\bEndnotes?\b|\bAnmerkungen\b)",
    re.IGNORECASE,
)

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]$")
_CJK_LEAD_RE = re.compile(r"^[\u4e00-\u9fff]")


# Symbol/letter footnote definitions (page-bottom footnotes only, e.g. "* note", "† note", "a) note").
_SYMBOL_LETTER_DEF_RE = re.compile(
    r"^\s*(?:([*\u2020\u2021]{1,2})|([a-z])\s*[.)])\s+(.+)$",
    re.DOTALL,
)

# Superscript inline marker candidate whitelist: 1..300, *, †, ‡, or single lowercase letter.
_SUP_NUM_RE = re.compile(r"^\d{1,3}$")
_SUP_SYM_RE = re.compile(r"^[*\u2020\u2021]{1,2}$")
_SUP_LETTER_RE = re.compile(r"^[a-z]$")


def _join_note_text(prev: str, nxt: str) -> str:
    merged, _, _ = join_hyphenated_text(prev, nxt)
    return merged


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
                label = _normalize_bracket_label(match.group(2))
            elif match.group(3):
                label = _normalize_bracket_label(match.group(3))
            else:
                val = _circled_to_int(match.group(4))
                label = str(val) if val is not None else None
            if not label or label in seen:
                continue
            seen.add(label)
            refs.append((label, raw_marker))
    return refs


def _extract_unicode_sup_markers(blocks: list[ReflowBlock]) -> list[tuple[str, str, str, int, int]]:
    """Extract Unicode superscript numeral candidates (e.g. `¹`, `²³`) with exact spans."""
    out: list[tuple[str, str, str, int, int]] = []
    for blk in blocks:
        if blk.kind == "footnote":
            continue
        for m in _UNICODE_SUP_NUM_RE.finditer(blk.text):
            raw = m.group(0)
            ascii_num = raw.translate(_UNICODE_SUP_TRANS)
            val = int(ascii_num)
            if 1 <= val <= 300:
                out.append((str(val), raw, blk.block_id, m.start(), m.end()))
    return out


def _extract_sup_markers(blocks: list[ReflowBlock]) -> list[tuple[str, str, str, int, int]]:
    """Extract superscript footnote marker candidates with exact code-point spans."""
    out: list[tuple[str, str, str, int, int]] = []
    for blk in blocks:
        if blk.kind == "footnote" or not blk.inline_styles:
            continue
        for sp in blk.inline_styles:
            if sp.style != "sup":
                continue
            s = max(0, sp.start)
            e = min(len(blk.text), sp.end)
            if e <= s:
                continue
            seg = blk.text[s:e]
            raw = seg.strip()
            if not raw:
                continue
            lead_ws = len(seg) - len(seg.lstrip())
            trail_ws = len(seg) - len(seg.rstrip())
            cs = s + lead_ws
            ce = e - trail_ws
            if _SUP_NUM_RE.fullmatch(raw):
                val = int(raw)
                if 1 <= val <= 300:
                    out.append((str(val), raw, blk.block_id, cs, ce))
            elif _SUP_SYM_RE.fullmatch(raw) or _SUP_LETTER_RE.fullmatch(raw):
                out.append((raw, raw, blk.block_id, cs, ce))
    return out


def _parse_note_entries(
    segments: list[tuple[int, str]],
    *,
    allow_symbol_letter: bool = False,
) -> dict[str, tuple[str, int]]:
    """Parse sequential numbered (and optionally symbol/letter) entries from (page_num, block_text) tuples."""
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
                bracket_lbl = m.group(1) or m.group(2)
                circled = m.group(3)
                bare_num = m.group(4)
                body = (m.group(5) or "").strip()
                if bracket_lbl:
                    lbl = _normalize_bracket_label(bracket_lbl)
                    if not lbl:
                        continue
                elif circled:
                    val = _circled_to_int(circled)
                    if val is None:
                        continue
                    lbl = str(val)
                else:
                    lbl = str(int(bare_num))
                is_bare = bare_num is not None
                if lbl.isdigit():
                    num = int(lbl)
                    plausible = 1 <= num <= 300 and (
                        not is_bare
                        or last_num is None
                        or 0 < num - last_num <= 12
                    )
                    has_bare_punct = is_bare and bool(re.match(r"^\d{1,3}[.)、]", line))
                    if plausible and (
                        not is_bare
                        or ln_idx == 0
                        or (last_num is None and has_bare_punct)
                        or (last_num is not None and num == last_num + 1)
                    ):
                        flush()
                        current_label = lbl
                        current_page = pg_num
                        current_text = body
                        last_num = num
                        continue
                else:
                    flush()
                    current_label = lbl
                    current_page = pg_num
                    current_text = body
                    continue
            if allow_symbol_letter:
                sm = _SYMBOL_LETTER_DEF_RE.match(line)
                if sm:
                    lbl = sm.group(1) or sm.group(2)
                    body = (sm.group(3) or "").strip()
                    if lbl and body:
                        flush()
                        current_label = lbl
                        current_page = pg_num
                        current_text = body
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


def _find_body_range_for_notes_page(
    nodes: list[TocNode], page_num: int
) -> tuple[int, int] | None:
    """When page_num sits inside a notes section, locate the preceding body page range of that chapter."""
    best_path: list[TocNode] = []
    siblings_by_depth: list[list[TocNode]] = []

    def walk(siblings: list[TocNode], path: list[TocNode], sibs_chain: list[list[TocNode]]) -> None:
        nonlocal best_path, siblings_by_depth
        for node in siblings:
            if node.start_page <= page_num <= node.end_page:
                cur_path = [*path, node]
                cur_sibs = [*sibs_chain, siblings]
                if len(cur_path) > len(best_path):
                    best_path = cur_path
                    siblings_by_depth = cur_sibs
                if node.children:
                    walk(node.children, cur_path, cur_sibs)

    walk(nodes, [], [])
    if not best_path:
        return None

    notes_idx = next(
        (idx for idx, n in enumerate(best_path) if _NOTES_SECTION_RE.search(n.title)),
        -1,
    )
    if notes_idx < 0:
        return None

    notes_node = best_path[notes_idx]
    if notes_idx > 0:
        parent = best_path[notes_idx - 1]
        body_start = parent.start_page
        body_end = min(parent.end_page, notes_node.start_page - 1)
        if 1 <= body_start <= body_end:
            return (body_start, body_end)
        return None

    # Top-level notes section: pair with the immediately preceding non-notes sibling.
    top_siblings = siblings_by_depth[0]
    node_pos = next((i for i, n in enumerate(top_siblings) if n is notes_node), -1)
    for prev_idx in range(node_pos - 1, -1, -1):
        cand = top_siblings[prev_idx]
        if _NOTES_SECTION_RE.search(cand.title):
            continue
        body_start = cand.start_page
        body_end = min(cand.end_page, notes_node.start_page - 1)
        if 1 <= body_start <= body_end:
            return (body_start, body_end)
    return None


_SECTION_CACHE: OrderedDict[tuple[str, str, int, int, str], dict[str, tuple[str, int]]] = OrderedDict()
_BACKREF_CACHE: OrderedDict[tuple[str, str, int, int, str], dict[str, tuple[int, str, str]]] = OrderedDict()
_SECTION_CACHE_MAX = 64


def _compact_snippet(text: str, start: int, end: int, radius: int = 38) -> str:
    left_pos = max(0, start - radius)
    right_pos = min(len(text), end + radius)
    raw = re.sub(r"\s+", " ", text[left_pos:right_pos]).strip()
    if left_pos > 0:
        raw = "…" + raw
    if right_pos < len(text):
        raw = raw + "…"
    return raw


def _cached_body_backrefs(
    book_id: str,
    source_sha256: str,
    start_page: int,
    end_page: int,
    pages_doc_ref: PagesDocument,
) -> dict[str, tuple[int, str, str]]:
    """Index inline note markers in a chapter body range -> {label: (page_num, raw_marker, snippet)}."""
    sig = pages_doc_ref.payload_sha256 or f"n{pages_doc_ref.page_count}"
    key = (book_id, source_sha256, start_page, end_page, sig)
    if key in _BACKREF_CACHE:
        _BACKREF_CACHE.move_to_end(key)
        return _BACKREF_CACHE[key]

    refs: dict[str, tuple[int, str, str]] = {}
    for pno in range(max(1, start_page), min(pages_doc_ref.page_count, end_page) + 1):
        pg = pages_doc_ref.pages[pno - 1]
        joined = "\n".join(
            blk.text.strip()
            for blk in pg.blocks
            if blk.kind not in ("header_footer", "footnote") and blk.text.strip()
        )
        if not joined:
            continue
        # Rejoin markers split across PDF line/block boundaries (e.g. "〔\n15〕" or "〔注\n2〕").
        joined = re.sub(r"([〔\[])\s*((?:译注|原注|注)?\d{1,3})\s*([〕\]])", r"\1\2\3", joined)
        for match in _INLINE_NOTE_RE.finditer(joined):
            raw_marker = match.group(1)
            if match.group(2):
                label = _normalize_bracket_label(match.group(2))
            elif match.group(3):
                label = _normalize_bracket_label(match.group(3))
            else:
                val = _circled_to_int(match.group(4))
                label = str(val) if val is not None else None
            if not label or label in refs:
                continue
            snippet = _compact_snippet(joined, match.start(), match.end())
            refs[label] = (pno, raw_marker, snippet)

    _BACKREF_CACHE[key] = refs
    while len(_BACKREF_CACHE) > _SECTION_CACHE_MAX:
        _BACKREF_CACHE.popitem(last=False)
    return refs


def _build_endnote_backrefs(
    reflow_blocks: list[ReflowBlock],
    backref_map: dict[str, tuple[int, str, str]],
) -> list[InlineNoteItem]:
    if not backref_map:
        return []
    out: list[InlineNoteItem] = []
    seen_blocks: set[str] = set()
    for blk in reflow_blocks:
        if blk.kind == "heading" or blk.block_id in seen_blocks:
            continue
        m = _ENDNOTE_HEAD_RE.match(blk.text)
        if not m:
            continue
        raw_prefix = m.group(1).strip()
        if m.group(2):
            lbl_raw = m.group(2)
            label = str(int(lbl_raw)) if lbl_raw.isdigit() else lbl_raw
        elif m.group(3):
            lbl_raw = m.group(3)
            label = str(int(lbl_raw)) if lbl_raw.isdigit() else lbl_raw
        elif m.group(4):
            label = m.group(4)
        elif m.group(5):
            val = _circled_to_int(m.group(5))
            if val is None:
                continue
            label = str(val)
        else:
            label = str(int(m.group(6)))
        hit = backref_map.get(label)
        if not hit:
            continue
        body_page, body_marker, snippet = hit
        seen_blocks.add(blk.block_id)
        out.append(
            InlineNoteItem(
                label=label,
                raw_marker=raw_prefix,
                text=snippet,
                source="endnote_backref",
                target_page=body_page,
                block_id=blk.block_id,
                body_marker=body_marker,
            )
        )
    return out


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
    all_epub_notes: dict[int, list[InlineNoteItem]] | None = None,
) -> list[InlineNoteItem]:
    """Resolve inline markers on a Reflow page against EPUB notes, page footnotes, chapter endnotes, or backrefs."""
    if stored_epub_notes:
        return list(stored_epub_notes)

    if all_epub_notes:
        epub_backref_map: dict[str, tuple[int, str, str]] = {}
        for src_page, items in sorted(all_epub_notes.items()):
            if src_page == page_num:
                continue
            for item in items:
                if item.target_page != page_num or item.label in epub_backref_map:
                    continue
                snippet = f"正文中引用 {item.raw_marker}"
                if 1 <= src_page <= pages_doc.page_count:
                    pg = pages_doc.pages[src_page - 1]
                    for blk in pg.blocks:
                        pos = blk.text.find(item.raw_marker)
                        if pos >= 0:
                            snippet = _compact_snippet(blk.text, pos, pos + len(item.raw_marker))
                            break
                epub_backref_map[item.label] = (src_page, item.raw_marker, snippet)
        if epub_backref_map:
            backrefs = _build_endnote_backrefs(reflow_blocks, epub_backref_map)
            if backrefs:
                return backrefs

    if toc.nodes:
        body_range = _find_body_range_for_notes_page(toc.nodes, page_num)
        if body_range is not None:
            backref_map = _cached_body_backrefs(
                book_id,
                source_sha256,
                body_range[0],
                body_range[1],
                pages_doc,
            )
            backrefs = _build_endnote_backrefs(reflow_blocks, backref_map)
            if backrefs:
                return backrefs

    markers = _extract_inline_markers(reflow_blocks)
    sup_candidates = _extract_sup_markers(reflow_blocks) + _extract_unicode_sup_markers(reflow_blocks)
    if not markers and not sup_candidates:
        return []

    page_footnotes = _parse_note_entries(
        [(page_num, blk.text) for blk in reflow_blocks if blk.kind == "footnote"],
        allow_symbol_letter=True,
    )

    resolved: list[InlineNoteItem] = []
    missing: list[tuple[str, str]] = []
    seen_labels: set[str] = set()
    for label, raw_marker in markers:
        seen_labels.add(label)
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

    endnote_map: dict[str, tuple[str, int]] = {}
    if (missing or sup_candidates) and toc.nodes:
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

    # Secondary channel: exact superscript spans matched ONLY when a real footnote/endnote definition exists.
    seen_sup_keys: set[tuple[str, str, int, int]] = set()
    for label, raw_marker, blk_id, cs, ce in sup_candidates:
        if label in seen_labels:
            continue
        sk = (label, blk_id, cs, ce)
        if sk in seen_sup_keys:
            continue
        hit_pf = page_footnotes.get(label)
        if hit_pf:
            seen_sup_keys.add(sk)
            seen_labels.add(label)
            resolved.append(
                InlineNoteItem(
                    label=label,
                    raw_marker=raw_marker,
                    text=hit_pf[0],
                    source="page_footnote",
                    target_page=page_num,
                    block_id=blk_id,
                    char_start=cs,
                    char_end=ce,
                )
            )
            continue
        hit_en = endnote_map.get(label) if label.isdigit() else None
        if hit_en:
            seen_sup_keys.add(sk)
            seen_labels.add(label)
            resolved.append(
                InlineNoteItem(
                    label=label,
                    raw_marker=raw_marker,
                    text=hit_en[0],
                    source="chapter_endnote",
                    target_page=hit_en[1],
                    block_id=blk_id,
                    char_start=cs,
                    char_end=ce,
                )
            )

    order = {lbl: idx for idx, (lbl, _) in enumerate(markers)}
    sup_order = {lbl: len(markers) + idx for idx, (lbl, _, _, _, _) in enumerate(sup_candidates)}
    resolved.sort(key=lambda item: order.get(item.label, sup_order.get(item.label, 9999)))
    return resolved
