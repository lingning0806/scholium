"""Pure-stdlib Markdown / scholarly draft extractor outputting standard BookPack artifacts."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Literal

from app.ingest.pdf_extractor import (
    ExtractedBook,
    assign_chapter_ids,
    compute_sha256,
    detect_language,
)
from app.schemas.bookpack import (
    BookManifest,
    DocSlotInfo,
    InlineNoteItem,
    InlineStyleSpan,
    PAGE_EXTRACTION_VERSION,
    PageBlock,
    PageData,
    PagesDocument,
    StructureChapterItem,
    StructureMap,
    TocDocument,
    TocNode,
)
from app.storage.pack_store import slugify_title, utc_now_iso

_CHARS_PER_VIRTUAL_PAGE = 1800

_PAGE_COMMENT_RE = re.compile(
    r"<!--\s*(?:(?:pdf|epub)-page|page|p\.?)\s+([^\s>]+?)\s*-->",
    re.IGNORECASE,
)
_STRUCT_NODE_RE = re.compile(
    r"<!--\s*structure-node\b([^>]*?)-->",
    re.IGNORECASE,
)
_ANY_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_ANCHOR_ONLY_RE = re.compile(r"""^\s*<a\s+id=["']([^"']+)["']\s*>\s*</a>\s*$""", re.IGNORECASE)
_ANCHOR_TAG_RE = re.compile(r"""<a\s+id=["']([^"']+)["']\s*>\s*</a>""", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(\s*(?:<[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_PLACEHOLDER_IMG_ALTS = frozenset({"", "image", "img", "图片", "cover", "cover_page", "cover page", "封面"})

# Scholarly bidirectional footnote conventions (06_翻译工程) + GFM [^label]
_REF_LINK_RE = re.compile(
    r"""(?:<a\s+id=["'](ref-[^"']+)["']\s*>\s*</a>\s*)?\[([^\]]+)\]\(#(note-[^)\s]+)\)""",
    re.IGNORECASE,
)
_NOTE_DEF_LINK_RE = re.compile(
    r"""^\s*(?:<a\s+id=["'](note-[^"']+)["']\s*>\s*</a>\s*)?\[([^\]]+)\]\(#(ref-[^)\s]+)\)\s*(.*)$""",
    re.IGNORECASE,
)
_GFM_FOOTNOTE_DEF_RE = re.compile(r"^\[\^([^\]]+)\]:\s*(.*)$")
_GFM_FOOTNOTE_REF_RE = re.compile(r"\[\^([^\]]+)\]")
_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---(?:\r?\n|\Z)", re.DOTALL)

# Inline formatting tokenizer (ordered from most specific to simplest)
_INLINE_TOKEN_RE = re.compile(
    r"""
      (?P<esc>\\[\\*_`\[\]()<>~#])
    | (?P<code>`[^`\n]+`)
    | (?P<sub><sub>.*?</sub>)
    | (?P<sup><sup>.*?</sup>)
    | (?P<strong2>\*\*(?=\S)(.+?)(?<=\S)\*\*)
    | (?P<strong_u>__(?=\S)(.+?)(?<=\S)__)
    | (?P<em>\*(?=\S)(.+?)(?<=\S)\*)
    | (?P<em_u>(?<![A-Za-z0-9_])_(?=\S)([^_\n]+?)(?<=\S)_(?![A-Za-z0-9_]))
    | (?P<link>\[([^\]]+)\]\(([^)\s]+)\))
    """,
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)


@dataclass
class _MdNoteRef:
    note_key: str  # "id:note-..." or "gfm:1"
    label: str
    raw_marker: str


@dataclass
class _MdRawBlock:
    kind: Literal["heading", "paragraph", "quote", "list_item", "table", "footnote"]
    text: str
    inline_styles: list[InlineStyleSpan] = field(default_factory=list)
    level: int = 0
    page_label: str | None = None
    table_rows: list[list[str]] = field(default_factory=list)
    note_refs: list[_MdNoteRef] = field(default_factory=list)
    note_def_key: str | None = None
    note_def_label: str | None = None
    anchor_ids: list[str] = field(default_factory=list)
    in_notes_section: bool = False


def validate_and_decode_markdown_bytes(raw_bytes: bytes) -> str:
    """Reject binary bytes anywhere in the payload and strictly decode UTF-8/UTF-8 BOM."""
    if b"\x00" in raw_bytes:
        raise ValueError("文件内容为二进制，不是有效的 Markdown 文本。")
    try:
        return raw_bytes.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("Markdown 文件必须为有效的 UTF-8 编码文本。") from exc


def _read_markdown_text(md_path: Path) -> tuple[str, str, int]:
    raw_bytes = md_path.read_bytes()
    text = validate_and_decode_markdown_bytes(raw_bytes)
    file_size = len(raw_bytes)
    sha256 = compute_sha256(md_path)
    return text, sha256, file_size


def _clean_label_from_marker(raw_label: str) -> str:
    cleaned = raw_label.strip()
    cleaned = cleaned.strip("〔〕[]().、。 ")
    return cleaned or raw_label.strip()


def _replace_images(raw: str) -> str:
    def _sub(m: re.Match[str]) -> str:
        alt = m.group(1).strip()
        if alt.lower() in _PLACEHOLDER_IMG_ALTS:
            return ""
        return f"[图：{alt}]"

    return _IMAGE_RE.sub(_sub, raw)


def _strip_comments_keep_last_page(
    raw: str, current_page: str | None
) -> tuple[str, str | None, str | None]:
    """Strip HTML comments while tracking the latest page marker and optional notes-section signal."""
    node_kind: str | None = None
    page_seen: str | None = current_page

    def _on_comment(m: re.Match[str]) -> str:
        nonlocal node_kind, page_seen
        comment = m.group(0)
        pm = _PAGE_COMMENT_RE.fullmatch(comment)
        if pm:
            page_seen = pm.group(1).strip()
            return ""
        sm = _STRUCT_NODE_RE.fullmatch(comment)
        if sm:
            attrs = sm.group(1)
            km = re.search(r"\bkind\s*=\s*([A-Za-z0-9_-]+)", attrs)
            if km:
                node_kind = km.group(1).lower()
            return ""
        return ""

    cleaned = _ANY_COMMENT_RE.sub(_on_comment, raw)
    return cleaned, page_seen, node_kind


def _block_start_page(raw_line: str, before_page: str | None, after_page: str | None) -> str | None:
    """If a page comment appears mid-sentence, attribute the block to the page before the comment."""
    m = _PAGE_COMMENT_RE.search(raw_line)
    if m and raw_line[: m.start()].strip():
        return before_page
    return after_page


def parse_markdown_inline(raw: str) -> tuple[str, list[InlineStyleSpan]]:
    """Convert inline Markdown & <sub>/<sup> tags to plain text + clamped style spans."""
    if not raw:
        return "", []
    text = _replace_images(raw)
    text = _ANCHOR_TAG_RE.sub("", text)
    # Remove any leftover stray HTML tags only for safe structural markup
    out_parts: list[str] = []
    spans: list[InlineStyleSpan] = []
    cur_len = 0
    pos = 0

    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            chunk = text[pos : m.start()]
            out_parts.append(chunk)
            cur_len += len(chunk)

        if m.group("esc"):
            ch = m.group("esc")[1:]
            out_parts.append(ch)
            cur_len += len(ch)
        elif m.group("code"):
            inner = m.group("code")[1:-1]
            if inner:
                start = cur_len
                out_parts.append(inner)
                cur_len += len(inner)
                spans.append(InlineStyleSpan(start=start, end=cur_len, style="code"))
        elif m.group("sub"):
            inner_raw = re.sub(r"</?sub>", "", m.group("sub"), flags=re.IGNORECASE)
            inner_txt, inner_spans = parse_markdown_inline(inner_raw)
            if inner_txt:
                start = cur_len
                out_parts.append(inner_txt)
                for sp in inner_spans:
                    spans.append(InlineStyleSpan(start=start + sp.start, end=start + sp.end, style=sp.style))
                cur_len += len(inner_txt)
                spans.append(InlineStyleSpan(start=start, end=cur_len, style="sub"))
        elif m.group("sup"):
            inner_raw = re.sub(r"</?sup>", "", m.group("sup"), flags=re.IGNORECASE)
            inner_txt, inner_spans = parse_markdown_inline(inner_raw)
            if inner_txt:
                start = cur_len
                out_parts.append(inner_txt)
                for sp in inner_spans:
                    spans.append(InlineStyleSpan(start=start + sp.start, end=start + sp.end, style=sp.style))
                cur_len += len(inner_txt)
                spans.append(InlineStyleSpan(start=start, end=cur_len, style="sup"))
        elif m.group("strong2") or m.group("strong_u"):
            inner_raw = m.group("strong2")[2:-2] if m.group("strong2") else m.group("strong_u")[2:-2]
            inner_txt, inner_spans = parse_markdown_inline(inner_raw)
            if inner_txt:
                start = cur_len
                out_parts.append(inner_txt)
                for sp in inner_spans:
                    spans.append(InlineStyleSpan(start=start + sp.start, end=start + sp.end, style=sp.style))
                cur_len += len(inner_txt)
                spans.append(InlineStyleSpan(start=start, end=cur_len, style="strong"))
        elif m.group("em") or m.group("em_u"):
            inner_raw = m.group("em")[1:-1] if m.group("em") else m.group("em_u")[1:-1]
            inner_txt, inner_spans = parse_markdown_inline(inner_raw)
            if inner_txt:
                start = cur_len
                out_parts.append(inner_txt)
                for sp in inner_spans:
                    spans.append(InlineStyleSpan(start=start + sp.start, end=start + sp.end, style=sp.style))
                cur_len += len(inner_txt)
                spans.append(InlineStyleSpan(start=start, end=cur_len, style="em"))
        elif m.group("link"):
            label_raw = m.group(11) if m.lastindex and m.lastindex >= 11 else ""
            # Extract cleanly from the matched link text
            lm = re.match(r"^\[([^\]]+)\]\(", m.group("link"))
            label_txt_raw = lm.group(1) if lm else label_raw
            inner_txt, inner_spans = parse_markdown_inline(label_txt_raw)
            if inner_txt:
                start = cur_len
                out_parts.append(inner_txt)
                for sp in inner_spans:
                    spans.append(InlineStyleSpan(start=start + sp.start, end=start + sp.end, style=sp.style))
                cur_len += len(inner_txt)

        pos = m.end()

    if pos < len(text):
        tail = text[pos:]
        out_parts.append(tail)
        cur_len += len(tail)

    plain = "".join(out_parts)
    # Trim outer whitespace while keeping span offsets exact
    lead = len(plain) - len(plain.lstrip())
    plain = plain.strip()
    if not plain:
        return "", []
    limit = len(plain)
    adjusted: list[InlineStyleSpan] = []
    for sp in spans:
        s = max(0, sp.start - lead)
        e = min(limit, sp.end - lead)
        if e > s:
            adjusted.append(InlineStyleSpan(start=s, end=e, style=sp.style))
    adjusted.sort(key=lambda sp: (sp.start, sp.end, sp.style))
    return plain, adjusted


def _extract_note_refs_and_inline(raw: str) -> tuple[str, list[InlineStyleSpan], list[_MdNoteRef]]:
    refs: list[_MdNoteRef] = []

    def _on_ref(m: re.Match[str]) -> str:
        raw_marker = m.group(2).strip()
        note_id = m.group(3).strip()
        label = _clean_label_from_marker(raw_marker)
        if not (raw_marker.startswith("〔") and raw_marker.endswith("〕")):
            display = f"〔{label}〕"
        else:
            display = raw_marker
        refs.append(_MdNoteRef(note_key=f"id:{note_id}", label=label, raw_marker=display))
        return display

    def _on_gfm_ref(m: re.Match[str]) -> str:
        label = _clean_label_from_marker(m.group(1))
        display = f"〔{label}〕"
        refs.append(_MdNoteRef(note_key=f"gfm:{m.group(1).strip()}", label=label, raw_marker=display))
        return display

    step = _REF_LINK_RE.sub(_on_ref, raw)
    step = _GFM_FOOTNOTE_REF_RE.sub(_on_gfm_ref, step)
    plain, spans = parse_markdown_inline(step)
    return plain, spans, refs


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_markdown_blocks(text: str) -> tuple[list[_MdRawBlock], dict[str, str], str]:
    """Parse Markdown source into structured blocks and a note_key -> plain_text map."""
    text = _FRONTMATTER_RE.sub("", text, count=1)
    lines = text.splitlines()
    blocks: list[_MdRawBlock] = []
    note_defs: dict[str, str] = {}
    first_h1 = ""

    current_page: str | None = None
    in_notes_section = False
    pending_anchors: list[str] = []

    i = 0
    n = len(lines)
    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()

        if not stripped:
            i += 1
            continue

        # Code fence
        fm = _FENCE_RE.match(raw_line)
        if fm:
            fence = fm.group(1)[0] * 3
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith(fence):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            code_txt = "\n".join(code_lines).strip()
            if code_txt:
                blocks.append(
                    _MdRawBlock(
                        kind="quote",
                        text=code_txt,
                        inline_styles=[InlineStyleSpan(start=0, end=len(code_txt), style="code")],
                        page_label=current_page,
                        anchor_ids=pending_anchors,
                        in_notes_section=in_notes_section,
                    )
                )
                pending_anchors = []
            continue

        # Anchor-only line (<a id="..."></a>)
        am = _ANCHOR_ONLY_RE.match(raw_line)
        if am:
            pending_anchors.append(am.group(1).strip())
            i += 1
            continue

        # Pure HTML comment line(s)
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            rem, current_page, node_kind = _strip_comments_keep_last_page(raw_line, current_page)
            if node_kind is not None:
                in_notes_section = node_kind == "notes"
            if not rem.strip():
                i += 1
                continue
            raw_line = rem
            stripped = rem.strip()

        if _HR_RE.match(stripped):
            i += 1
            continue

        # Strip inline page/structure comments on single lines
        page_before_line = current_page
        line_clean, next_page, node_kind = _strip_comments_keep_last_page(raw_line, current_page)
        if node_kind is not None:
            in_notes_section = node_kind == "notes"
        current_page = next_page
        block_start_page = _block_start_page(raw_line, page_before_line, next_page)
        line_stripped = line_clean.strip()
        if not line_stripped:
            i += 1
            continue

        # GFM footnote definition: [^1]: text
        gm = _GFM_FOOTNOTE_DEF_RE.match(line_clean)
        if gm:
            gfm_id = gm.group(1).strip()
            body_parts = [gm.group(2).strip()]
            i += 1
            while i < n and lines[i].startswith(("  ", "\t")) and lines[i].strip():
                cont_clean, current_page, _ = _strip_comments_keep_last_page(lines[i], current_page)
                if cont_clean.strip():
                    body_parts.append(cont_clean.strip())
                i += 1
            body_txt, body_spans, _ = _extract_note_refs_and_inline(" ".join(body_parts))
            label = _clean_label_from_marker(gfm_id)
            key = f"gfm:{gfm_id}"
            note_defs[key] = body_txt
            display = f"{label}. {body_txt}" if body_txt else label
            shifted_spans = [
                InlineStyleSpan(start=sp.start + len(f"{label}. "), end=sp.end + len(f"{label}. "), style=sp.style)
                for sp in body_spans
                if body_txt
            ]
            blocks.append(
                _MdRawBlock(
                    kind="footnote",
                    text=display,
                    inline_styles=shifted_spans,
                    page_label=current_page,
                    note_def_key=key,
                    note_def_label=label,
                    anchor_ids=pending_anchors,
                    in_notes_section=True,
                )
            )
            pending_anchors = []
            continue

        # Scholarly bidirectional footnote definition: <a id="note-..."></a>[1.](#ref-...) body
        nm = _NOTE_DEF_LINK_RE.match(line_clean)
        if nm:
            note_anchor = (nm.group(1) or "").strip()
            if not note_anchor and pending_anchors:
                note_anchor = pending_anchors[-1]
            marker_raw = nm.group(2).strip()
            body_raw = nm.group(4).strip()
            label = _clean_label_from_marker(marker_raw)
            body_txt, body_spans, _ = _extract_note_refs_and_inline(body_raw)
            prefix = marker_raw if marker_raw.endswith((".", "、", "〕", "]")) else f"{marker_raw}."
            display = f"{prefix} {body_txt}".strip()
            offset = len(prefix) + 1
            shifted_spans = [
                InlineStyleSpan(start=sp.start + offset, end=sp.end + offset, style=sp.style)
                for sp in body_spans
                if sp.end + offset <= len(display)
            ]
            key = f"id:{note_anchor}" if note_anchor else f"label:{label}"
            if body_txt:
                note_defs.setdefault(key, body_txt)
            blocks.append(
                _MdRawBlock(
                    kind="footnote",
                    text=display,
                    inline_styles=shifted_spans,
                    page_label=current_page,
                    note_def_key=key,
                    note_def_label=label,
                    anchor_ids=[*pending_anchors, *([note_anchor] if note_anchor else [])],
                    in_notes_section=True,
                )
            )
            pending_anchors = []
            i += 1
            continue

        # Heading
        hm = _HEADING_RE.match(line_stripped)
        if hm:
            lvl = len(hm.group(1))
            h_txt, h_spans, h_refs = _extract_note_refs_and_inline(hm.group(2))
            if h_txt:
                if lvl == 1 and not first_h1:
                    first_h1 = h_txt
                blocks.append(
                    _MdRawBlock(
                        kind="heading",
                        text=h_txt,
                        inline_styles=h_spans,
                        level=lvl,
                        page_label=current_page,
                        note_refs=h_refs,
                        anchor_ids=pending_anchors,
                        in_notes_section=in_notes_section,
                    )
                )
                pending_anchors = []
            i += 1
            continue

        # Markdown Table
        if "|" in line_stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            header_cells_raw = _split_table_row(line_stripped)
            header_cells = [parse_markdown_inline(c)[0] for c in header_cells_raw]
            rows: list[list[str]] = []
            has_header_text = any(c.strip() for c in header_cells)
            if has_header_text:
                rows.append(header_cells)
            i += 2
            while i < n:
                rl = lines[i].strip()
                if not rl or "|" not in rl:
                    break
                rl_clean, current_page, _ = _strip_comments_keep_last_page(rl, current_page)
                if not rl_clean.strip() or "|" not in rl_clean:
                    break
                row_cells = [parse_markdown_inline(c)[0] for c in _split_table_row(rl_clean)]
                if any(c.strip() for c in row_cells):
                    rows.append(row_cells)
                i += 1
            if rows:
                col_count = max(len(r) for r in rows)
                norm_rows = [r + [""] * (col_count - len(r)) for r in rows]
                flat_text = "\n".join(" | ".join(c for c in r if c.strip()) for r in norm_rows).strip()
                if flat_text:
                    blocks.append(
                        _MdRawBlock(
                            kind="table",
                            text=flat_text,
                            page_label=current_page,
                            table_rows=norm_rows,
                            anchor_ids=pending_anchors,
                            in_notes_section=in_notes_section,
                        )
                    )
                    pending_anchors = []
            continue

        # Blockquote (group consecutive '>' lines)
        if line_stripped.startswith(">"):
            q_page = block_start_page
            first_inner = line_stripped[1:].lstrip()
            q_parts: list[str] = [first_inner] if first_inner else []
            i += 1
            while i < n:
                ql_raw = lines[i]
                ql_stripped = ql_raw.strip()
                if ql_stripped.startswith("<!--") and ql_stripped.endswith("-->"):
                    ql_rem, current_page, node_kind_q = _strip_comments_keep_last_page(ql_raw, current_page)
                    if node_kind_q is not None:
                        in_notes_section = node_kind_q == "notes"
                    if not ql_rem.strip():
                        i += 1
                        continue
                    ql_raw = ql_rem
                ql_clean, next_q_page, node_kind_q = _strip_comments_keep_last_page(ql_raw, current_page)
                ql_clean_stripped = ql_clean.strip()
                if not ql_clean_stripped.startswith(">"):
                    break
                if node_kind_q is not None:
                    in_notes_section = node_kind_q == "notes"
                current_page = next_q_page
                inner = ql_clean_stripped[1:].lstrip()
                if inner:
                    q_parts.append(inner)
                i += 1
            q_joined = "\n".join(q_parts).strip()
            if q_joined:
                q_txt, q_spans, q_refs = _extract_note_refs_and_inline(q_joined)
                if q_txt:
                    blocks.append(
                        _MdRawBlock(
                            kind="quote",
                            text=q_txt,
                            inline_styles=q_spans,
                            page_label=q_page,
                            note_refs=q_refs,
                            anchor_ids=pending_anchors,
                            in_notes_section=in_notes_section,
                        )
                    )
                    pending_anchors = []
            continue

        # List item
        lm = _LIST_ITEM_RE.match(line_clean)
        if lm:
            marker_match = re.match(r"^\s*([-*+]|\d+[.)])\s+", line_clean)
            bullet = marker_match.group(1) if marker_match else "•"
            item_raw = lm.group(1).strip()
            i += 1
            while i < n:
                nxt = lines[i]
                if not nxt.strip() or _LIST_ITEM_RE.match(nxt) or _HEADING_RE.match(nxt.strip()) or nxt.strip().startswith(">"):
                    break
                if nxt.startswith(("  ", "\t")):
                    nxt_clean, current_page, _ = _strip_comments_keep_last_page(nxt, current_page)
                    if nxt_clean.strip():
                        item_raw = f"{item_raw} {nxt_clean.strip()}"
                    i += 1
                else:
                    break
            display_prefix = "• " if bullet in {"-", "*", "+"} else f"{bullet} "
            it_txt, it_spans, it_refs = _extract_note_refs_and_inline(item_raw)
            if it_txt:
                full = f"{display_prefix}{it_txt}"
                off = len(display_prefix)
                shifted = [
                    InlineStyleSpan(start=sp.start + off, end=sp.end + off, style=sp.style)
                    for sp in it_spans
                    if sp.end + off <= len(full)
                ]
                blocks.append(
                    _MdRawBlock(
                        kind="list_item",
                        text=full,
                        inline_styles=shifted,
                        page_label=current_page,
                        note_refs=it_refs,
                        anchor_ids=pending_anchors,
                        in_notes_section=in_notes_section,
                    )
                )
                pending_anchors = []
            continue

        # Regular paragraph (merge consecutive plain lines without blank line)
        p_parts = [line_clean.strip()]
        block_page = block_start_page
        i += 1
        while i < n:
            nxt = lines[i]
            nxt_s = nxt.strip()
            if (
                not nxt_s
                or _HEADING_RE.match(nxt_s)
                or _FENCE_RE.match(nxt)
                or _HR_RE.match(nxt_s)
                or _ANCHOR_ONLY_RE.match(nxt)
                or _NOTE_DEF_LINK_RE.match(nxt)
                or _GFM_FOOTNOTE_DEF_RE.match(nxt)
                or _LIST_ITEM_RE.match(nxt)
                or nxt_s.startswith(">")
            ):
                break
            if nxt_s.startswith("<!--") and nxt_s.endswith("-->"):
                rem_nxt, current_page, node_kind = _strip_comments_keep_last_page(nxt, current_page)
                if node_kind is not None:
                    in_notes_section = node_kind == "notes"
                if not rem_nxt.strip():
                    break
                nxt = rem_nxt
            if "|" in nxt_s and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
                break
            nxt_clean, current_page, _ = _strip_comments_keep_last_page(nxt, current_page)
            if nxt_clean.strip():
                p_parts.append(nxt_clean.strip())
            i += 1

        # Avoid injecting spaces between adjacent CJK characters across soft line breaks
        joined_raw = p_parts[0]
        for seg in p_parts[1:]:
            if re.search(r"[\u3400-\u9fff\uf900-\ufaff，。！？；：、（）「」『』]$", joined_raw) or re.match(
                r"^[\u3400-\u9fff\uf900-\ufaff，。！？；：、（）「」『』]", seg
            ):
                joined_raw += seg
            else:
                joined_raw += " " + seg

        p_txt, p_spans, p_refs = _extract_note_refs_and_inline(joined_raw)
        if p_txt:
            blocks.append(
                _MdRawBlock(
                    kind="footnote" if in_notes_section else "paragraph",
                    text=p_txt,
                    inline_styles=p_spans,
                    page_label=block_page or current_page,
                    note_refs=p_refs,
                    anchor_ids=pending_anchors,
                    in_notes_section=in_notes_section,
                )
            )
            pending_anchors = []

    return blocks, note_defs, first_h1


def _block_bbox(kind: str, idx: int, total: int) -> list[float]:
    n = max(1, total)
    step = 0.84 / n
    y0 = round(0.08 + idx * step, 4)
    y1 = round(min(0.96, max(y0 + 0.01, y0 + step * 0.86)), 4)
    x0 = 0.16 if kind == "quote" else 0.08
    return [x0, y0, 0.92, y1]


def _build_toc_tree(items: list[tuple[int, str, int]], total_pages: int) -> list[TocNode]:
    """Convert flat (level, title, start_page) into nested TocNode tree with bounded end_page."""
    if not items:
        return []
    roots: list[TocNode] = []
    stack: list[TocNode] = []
    counter = 0

    for raw_level, raw_title, start_pg in items:
        title = raw_title.strip()
        if not title:
            continue
        lvl = max(1, min(3, raw_level))
        pg = max(1, min(total_pages, start_pg))
        counter += 1
        node = TocNode(
            node_id=f"md-ch-{counter:03d}",
            title=title[:120],
            level=lvl,
            start_page=pg,
            end_page=total_pages,
            children=[],
        )
        while stack and stack[-1].level >= lvl:
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)

    def _fix_ends(nodes: list[TocNode], parent_end: int) -> None:
        for i, node in enumerate(nodes):
            nxt_start = nodes[i + 1].start_page - 1 if i + 1 < len(nodes) else parent_end
            node.end_page = max(node.start_page, min(parent_end, nxt_start))
            if node.children:
                _fix_ends(node.children, node.end_page)

    _fix_ends(roots, total_pages)
    if len(roots) == 1 and roots[0].level == 1 and roots[0].children:
        def _promote(nodes: list[TocNode]) -> None:
            for node in nodes:
                node.level = max(1, node.level - 1)
                if node.children:
                    _promote(node.children)

        promoted = roots[0].children
        _promote(promoted)
        return promoted
    return roots


def _page_label_from_blocks(blocks: list[_MdRawBlock], fallback_num: int) -> str:
    body_blocks = [b for b in blocks if not b.in_notes_section]
    source_blocks = body_blocks if any((b.page_label or "").strip() for b in body_blocks) else blocks
    labels: list[str] = []
    for b in source_blocks:
        lbl = (b.page_label or "").strip()
        if lbl and lbl not in labels:
            labels.append(lbl)
    if not labels:
        return str(fallback_num)
    if len(labels) == 1:
        return labels[0]
    return f"{labels[0]}–{labels[-1]}"


def _assemble_pages_and_notes(
    pages_raw: list[list[_MdRawBlock]],
    note_defs: dict[str, str],
    *,
    doc_slot: str,
    source_sha256: str,
    force_numeric_labels: bool = False,
) -> tuple[list[PageData], dict[int, list[InlineNoteItem]], dict[str, int]]:
    note_def_page: dict[str, int] = {}
    note_def_entry: dict[str, tuple[str, int]] = {}
    for pg_idx, blks in enumerate(pages_raw, start=1):
        for b in blks:
            if not b.note_def_key:
                continue
            note_def_page.setdefault(b.note_def_key, pg_idx)
            body_text = b.text
            if b.kind == "footnote" and b.note_def_key in note_defs:
                # Extract body matching this block's own occurrence when duplicate keys exist
                m_body = re.match(r"^(?:[^\s]+\s+)(.+)$", b.text, re.DOTALL)
                body_text = (m_body.group(1).strip() if m_body else note_defs.get(b.note_def_key, "")).strip()
            if body_text and b.note_def_key not in note_def_entry:
                note_def_entry[b.note_def_key] = (body_text, pg_idx)
            for aid in b.anchor_ids:
                a_key = f"id:{aid}"
                note_def_page.setdefault(a_key, pg_idx)
                if body_text and a_key not in note_def_entry:
                    note_def_entry[a_key] = (body_text, pg_idx)

    pages: list[PageData] = []
    notes_by_page: dict[int, list[InlineNoteItem]] = {}
    for pg_idx, blocks in enumerate(pages_raw, start=1):
        pblocks: list[PageBlock] = []
        seen_keys: set[str] = set()
        pg_notes: list[InlineNoteItem] = []

        for b_idx, rb in enumerate(blocks):
            pblocks.append(
                PageBlock(
                    block_id=f"p{pg_idx}-b{b_idx + 1}",
                    kind=rb.kind,
                    text=rb.text,
                    bbox=_block_bbox(rb.kind, b_idx, max(1, len(blocks))),
                    level=rb.level if rb.kind == "heading" and rb.level > 0 else None,
                    inline_styles=rb.inline_styles or None,
                    table_rows=rb.table_rows or None,
                )
            )
            for ref in rb.note_refs:
                if ref.note_key in seen_keys:
                    continue
                entry = note_def_entry.get(ref.note_key)
                if entry is not None:
                    note_txt, target_pg = entry
                else:
                    note_txt = note_defs.get(ref.note_key, "").strip()
                    target_pg = note_def_page.get(ref.note_key, pg_idx)
                if not note_txt:
                    continue
                seen_keys.add(ref.note_key)
                pg_notes.append(
                    InlineNoteItem(
                        label=ref.label,
                        raw_marker=ref.raw_marker,
                        text=note_txt,
                        source="markdown_note",
                        target_page=target_pg,
                    )
                )

        if pg_notes:
            notes_by_page[pg_idx] = pg_notes
        pg_text = "\n\n".join(b.text for b in pblocks)
        lbl = str(pg_idx) if force_numeric_labels else _page_label_from_blocks(blocks, pg_idx)
        pages.append(
            PageData(
                page_num=pg_idx,
                page_label=lbl,
                width_pt=420.0,
                height_pt=595.0,
                text=pg_text,
                blocks=pblocks,
            )
        )
    return pages, notes_by_page, note_def_page


def _paginate_virtual(blocks: list[_MdRawBlock]) -> tuple[list[list[_MdRawBlock]], list[tuple[int, str, int]]]:
    pages_raw: list[list[_MdRawBlock]] = []
    heading_toc: list[tuple[int, str, int]] = []
    chunk: list[_MdRawBlock] = []
    char_sum = 0

    for blk in blocks:
        prev_in_notes = bool(chunk and chunk[-1].in_notes_section)
        entering_notes = blk.in_notes_section and (not prev_in_notes or blk.kind == "heading")
        is_major_break = blk.kind == "heading" and blk.level <= 2 and char_sum >= 300
        if chunk and (entering_notes or is_major_break or char_sum + len(blk.text) > _CHARS_PER_VIRTUAL_PAGE):
            pages_raw.append(chunk)
            chunk = []
            char_sum = 0
        pg_num = len(pages_raw) + 1
        chunk.append(blk)
        char_sum += len(blk.text)
        if blk.kind == "heading" and blk.level <= 3:
            heading_toc.append((blk.level, blk.text, pg_num))
    if chunk:
        pages_raw.append(chunk)
    return pages_raw, heading_toc


def extract_markdown_book(
    md_path: Path,
    *,
    profile: str = "auto",
    title_override: str | None = None,
    fallback_name: str | None = None,
) -> tuple[ExtractedBook, dict[int, list[InlineNoteItem]]]:
    """Extract a Markdown file (including scholarly drafts) into standard BookPack artifacts."""
    text, sha256, file_size = _read_markdown_text(md_path)
    blocks, note_defs, first_h1 = _parse_markdown_blocks(text)
    if not blocks:
        raise ValueError("Markdown 文件中未检测到可读正文内容。")

    pages_raw, heading_toc = _paginate_virtual(blocks)
    total_pages = len(pages_raw)
    pages, notes_by_page, _ = _assemble_pages_and_notes(
        pages_raw,
        note_defs,
        doc_slot="primary",
        source_sha256=sha256,
    )

    title = (title_override or "").strip() or first_h1 or (fallback_name or "").strip() or md_path.stem
    if not heading_toc:
        heading_toc = [(1, title, 1)]
    toc_nodes = _build_toc_tree(heading_toc, total_pages)
    assign_chapter_ids(pages, toc_nodes)

    sample_text = "\n".join(p.text[:1000] for p in pages[:12] if p.text.strip())
    lang = detect_language(sample_text)
    total_chars = sum(len(p.text) for p in pages)
    avg_chars = round(total_chars / max(1, total_pages), 1)
    book_profile = profile if profile in {"article", "monograph"} else "auto"
    book_id = f"{slugify_title(title)}-{sha256[:8]}"
    now = utc_now_iso()

    manifest = BookManifest(
        book_id=book_id,
        profile=book_profile,  # type: ignore[arg-type]
        title=title,
        authors=[],
        primary_doc=DocSlotInfo(
            slot="primary",
            source_type="markdown",
            abs_path=str(md_path),
            sha256=sha256,
            file_size_bytes=file_size,
            language=lang,
            page_count=total_pages,
            has_text_layer=True,
            textless_pages=[],
            avg_chars_per_page=avg_chars,
            toc_source="markdown_headings" if any(b.kind == "heading" for b in blocks) else "heuristic",
            extracted_at=now,
        ),
        created_at=now,
        updated_at=now,
    )

    flat_chapters: list[StructureChapterItem] = []

    def _collect(nodes: list[TocNode]) -> None:
        for node in nodes:
            flat_chapters.append(
                StructureChapterItem(
                    node_id=node.node_id,
                    title=node.title,
                    start_page=node.start_page,
                    end_page=node.end_page,
                )
            )
            if node.children:
                _collect(node.children)

    _collect(toc_nodes)

    extracted = ExtractedBook(
        manifest=manifest,
        toc=TocDocument(doc_slot="primary", nodes=toc_nodes),
        pages=PagesDocument(
            extractor_version=PAGE_EXTRACTION_VERSION,
            source_sha256=sha256,
            doc_slot="primary",
            page_count=total_pages,
            pages=pages,
        ),
        structure_map=StructureMap(
            book_id=book_id,
            book_summary="",
            chapters=flat_chapters,
        ),
    )
    return extracted, notes_by_page


def build_toc_from_pages_doc(pages_doc: PagesDocument, *, doc_slot: str) -> TocDocument:
    """Build a virtual-page TocDocument from heading blocks in a PagesDocument."""
    heading_toc: list[tuple[int, str, int]] = []
    for page in pages_doc.pages:
        for blk in page.blocks:
            if blk.kind == "heading" and blk.text.strip():
                heading_toc.append((blk.level or 2, blk.text.strip(), page.page_num))
    if not heading_toc:
        return TocDocument(doc_slot=doc_slot, nodes=[])
    nodes = _build_toc_tree(heading_toc, max(1, pages_doc.page_count))
    return TocDocument(doc_slot=doc_slot, nodes=nodes)


def build_pdf_overlay_from_markdown(
    md_path: Path,
    *,
    pdf_page_count: int,
    doc_slot: str,
    source_sha256: str,
    ignore_page_markers: bool = False,
) -> tuple[PagesDocument, dict[int, list[InlineNoteItem]], str, bool]:
    """Build a structured reflow overlay PagesDocument bound to an existing PDF edition.

    Returns (pages_doc, notes_by_page, md_sha256, page_mapped).
    """
    text, md_sha256, _ = _read_markdown_text(md_path)
    blocks, note_defs, _ = _parse_markdown_blocks(text)
    if not blocks:
        raise ValueError("Markdown 精排底稿中未检测到可读正文内容。")

    numeric_pages = {
        int(b.page_label)
        for b in blocks
        if b.page_label and b.page_label.isdigit() and 1 <= int(b.page_label) <= max(1, pdf_page_count)
    }
    page_mapped = (not ignore_page_markers) and len(numeric_pages) >= 2 and pdf_page_count > 0

    if page_mapped:
        pages_raw: list[list[_MdRawBlock]] = [[] for _ in range(pdf_page_count)]
        last_pg = min(numeric_pages)
        for blk in blocks:
            if blk.page_label and blk.page_label.isdigit():
                pg = int(blk.page_label)
                if 1 <= pg <= pdf_page_count:
                    last_pg = pg
            pages_raw[last_pg - 1].append(blk)
        pages, notes_by_page, _ = _assemble_pages_and_notes(
            pages_raw,
            note_defs,
            doc_slot=doc_slot,
            source_sha256=source_sha256,
            force_numeric_labels=True,
        )
    else:
        pages_raw, _ = _paginate_virtual(blocks)
        pages, notes_by_page, _ = _assemble_pages_and_notes(
            pages_raw,
            note_defs,
            doc_slot=doc_slot,
            source_sha256=source_sha256,
        )

    overlay_doc = PagesDocument(
        extractor_version=PAGE_EXTRACTION_VERSION,
        source_sha256=source_sha256,
        doc_slot=doc_slot,
        page_count=len(pages),
        pages=pages,
    )
    return overlay_doc, notes_by_page, md_sha256, page_mapped
