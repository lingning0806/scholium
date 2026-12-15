"""Pure-stdlib read-only EPUB2/EPUB3 extractor outputting standard BookPack artifacts."""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import zipfile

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

_MAX_ZIP_ENTRIES = 10_000
_MAX_ENTRY_BYTES = 16 * 1024 * 1024
_MAX_TOTAL_READ_BYTES = 96 * 1024 * 1024
_CHARS_PER_VIRTUAL_PAGE = 1800

_WS_RE = re.compile(r"\s+")
_NUM_ONLY_RE = re.compile(r"^\d{1,3}$")
_NOTE_MARKER_HINT_RE = re.compile(r"^(?:〔?\d{1,3}〕?|\[\d{1,3}\]|[\u2460-\u2473]|\*+|†)$")
_NOTE_FRAG_HINT_RE = re.compile(r"(?:^|[-_])(fn|note|endnote|footnote|rearnote|ftn|n)\d*$", re.IGNORECASE)
_CJK_BOUNDARY_RE = re.compile(r"[\u4e00-\u9fff，。！？；：、（）「」『』]")


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if tag else ""


def _attr(attrs: dict[str, str], name: str) -> str:
    if name in attrs:
        return attrs[name]
    suffix = ":" + name
    for k, v in attrs.items():
        if k.lower().endswith(suffix) or k.lower() == name.lower():
            return v
    return ""


def _norm_zip_path(base_dir: str, href: str) -> str:
    raw = unquote(href.split("#", 1)[0]).strip()
    if not raw or "://" in raw or raw.startswith("mailto:"):
        return ""
    joined = posixpath.join(base_dir, raw) if base_dir and not raw.startswith("/") else raw.lstrip("/")
    norm = posixpath.normpath(joined)
    if norm.startswith("..") or norm == ".":
        return ""
    return norm


def _normalize_lang(raw: str | None, sample_text: str) -> str:
    code = (raw or "").strip().lower().split("-")[0].split("_")[0]
    if code in {"zh", "en", "de", "fr", "ja", "la", "el"}:
        return code
    return detect_language(sample_text)


@dataclass
class _NoteRefStub:
    target_doc: str
    target_frag: str
    label: str
    raw_marker: str


@dataclass
class _RawBlock:
    kind: str  # "heading" | "quote" | "paragraph" | "footnote"
    text: str
    level: int = 0
    anchor_ids: list[str] = field(default_factory=list)
    note_refs: list[_NoteRefStub] = field(default_factory=list)


class _XhtmlExtractor(HTMLParser):
    def __init__(self, doc_path: str):
        super().__init__(convert_charrefs=True)
        self.doc_path = doc_path
        self.doc_dir = posixpath.dirname(doc_path)
        self.blocks: list[_RawBlock] = []
        self.id_notes: dict[str, str] = {}

        self._skip_depth = 0
        self._quote_depth = 0
        self._aside_note_depth = 0
        self._id_stack: list[tuple[str, int]] = []  # (id, depth)
        self._depth = 0

        self._cur_kind: str | None = None
        self._cur_level = 0
        self._cur_parts: list[str] = []
        self._cur_anchors: list[str] = []
        self._cur_refs: list[_NoteRefStub] = []
        self._cur_depth = 0

        self._in_noteref = False
        self._noteref_href = ""
        self._noteref_parts: list[str] = []

        self._note_collectors: dict[str, list[str]] = {}

    def _active_ids(self) -> list[str]:
        return [item[0] for item in self._id_stack if item[0]]

    def _flush_block(self) -> None:
        if self._cur_kind is None:
            return
        text = _WS_RE.sub(" ", "".join(self._cur_parts)).strip()
        if text:
            anchors = list(dict.fromkeys(self._cur_anchors))
            self.blocks.append(
                _RawBlock(
                    kind=self._cur_kind,
                    text=text,
                    level=self._cur_level,
                    anchor_ids=anchors,
                    note_refs=list(self._cur_refs),
                )
            )
        self._cur_kind = None
        self._cur_level = 0
        self._cur_parts.clear()
        self._cur_anchors.clear()
        self._cur_refs.clear()

    def _start_block(self, kind: str, level: int = 0) -> None:
        self._flush_block()
        self._cur_kind = kind
        self._cur_level = level
        self._cur_depth = self._depth
        self._cur_anchors = self._active_ids()

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        self._depth += 1

        if tag_l in {"script", "style", "head", "svg"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return

        epub_type = _attr(attrs, "type").lower()
        role = attrs.get("role", "").lower()
        if tag_l == "nav" and ("toc" in epub_type.split() or role == "doc-toc"):
            self._skip_depth += 1
            return

        elem_id = attrs.get("id", "").strip()
        if elem_id:
            self._id_stack.append((elem_id, self._depth))
            self._note_collectors.setdefault(elem_id, [])
            if self._cur_kind is not None and elem_id not in self._cur_anchors:
                self._cur_anchors.append(elem_id)

        if tag_l == "blockquote":
            self._quote_depth += 1
        if tag_l == "aside" and (
            any(tok in epub_type.split() for tok in ("footnote", "endnote", "rearnote"))
            or role in {"doc-footnote", "doc-endnote", "doc-rearnote"}
        ):
            self._aside_note_depth += 1

        if tag_l in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            lvl = min(3, max(1, int(tag_l[1])))
            self._start_block("heading", level=lvl)
            return

        if tag_l in {"p", "li", "dd", "dt"} or (tag_l == "blockquote" and self._cur_kind is None):
            kind = "footnote" if self._aside_note_depth > 0 else ("quote" if self._quote_depth > 0 else "paragraph")
            self._start_block(kind)
            return

        if tag_l == "aside" and self._aside_note_depth > 0 and self._cur_kind is None:
            self._start_block("footnote")
            return

        if tag_l == "br" and self._cur_kind is not None:
            self._cur_parts.append(" ")
            return

        if tag_l == "a" and self._aside_note_depth == 0:
            href = attrs.get("href", "").strip()
            is_noteref = (
                "noteref" in epub_type.split()
                or role == "doc-noteref"
                or (
                    "#" in href
                    and not href.startswith(("http://", "https://"))
                    and bool(_NOTE_FRAG_HINT_RE.search(href.split("#", 1)[1]))
                )
            )
            if is_noteref and "#" in href:
                self._in_noteref = True
                self._noteref_href = href
                self._noteref_parts.clear()

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()

        if self._skip_depth > 0:
            if tag_l in {"script", "style", "head", "svg", "nav"}:
                self._skip_depth -= 1
            self._pop_id_at_depth()
            self._depth -= 1
            return

        if tag_l == "a" and self._in_noteref:
            raw_text = _WS_RE.sub("", "".join(self._noteref_parts))
            target_part, frag = self._noteref_href.split("#", 1)
            target_doc = _norm_zip_path(self.doc_dir, target_part) if target_part else self.doc_path
            if raw_text and (_NOTE_MARKER_HINT_RE.match(raw_text) or "noteref" in raw_text or len(raw_text) <= 6):
                if _NUM_ONLY_RE.match(raw_text):
                    marker = f"〔{raw_text}〕"
                    label = raw_text
                elif raw_text.startswith("〔") and raw_text.endswith("〕"):
                    marker = raw_text
                    label = raw_text[1:-1]
                elif raw_text.startswith("[") and raw_text.endswith("]"):
                    marker = raw_text
                    label = raw_text[1:-1]
                elif len(raw_text) == 1 and "\u2460" <= raw_text <= "\u2473":
                    marker = raw_text
                    label = str(ord(raw_text) - 0x2460 + 1)
                else:
                    marker = raw_text
                    label = raw_text.strip("〔〕[]() ") or raw_text
                if self._cur_kind is None:
                    self._start_block("quote" if self._quote_depth > 0 else "paragraph")
                self._cur_parts.append(marker)
                self._cur_refs.append(
                    _NoteRefStub(
                        target_doc=target_doc or self.doc_path,
                        target_frag=frag,
                        label=label,
                        raw_marker=marker,
                    )
                )
            else:
                if self._cur_kind is None:
                    self._start_block("paragraph")
                self._cur_parts.append(raw_text)
            self._in_noteref = False
            self._noteref_href = ""
            self._noteref_parts.clear()

        if self._cur_kind is not None and self._depth == self._cur_depth:
            self._flush_block()

        if tag_l == "blockquote" and self._quote_depth > 0:
            self._quote_depth -= 1
        if tag_l == "aside" and self._aside_note_depth > 0:
            self._aside_note_depth -= 1

        self._pop_id_at_depth()
        self._depth -= 1

    def _pop_id_at_depth(self) -> None:
        while self._id_stack and self._id_stack[-1][1] >= self._depth:
            eid, _ = self._id_stack.pop()
            collected = _WS_RE.sub(" ", "".join(self._note_collectors.pop(eid, []))).strip()
            if collected:
                self.id_notes[eid] = collected

    def handle_data(self, data: str) -> None:
        if self._skip_depth or not data:
            return
        for eid, _ in self._id_stack:
            self._note_collectors.setdefault(eid, []).append(data)
        if self._in_noteref:
            self._noteref_parts.append(data)
            return
        if self._cur_kind is None:
            if not data.strip():
                return
            kind = "footnote" if self._aside_note_depth > 0 else ("quote" if self._quote_depth > 0 else "paragraph")
            self._start_block(kind)
        self._cur_parts.append(data)

    def finish(self) -> None:
        self._flush_block()
        for eid, parts in list(self._note_collectors.items()):
            txt = _WS_RE.sub(" ", "".join(parts)).strip()
            if txt and eid not in self.id_notes:
                self.id_notes[eid] = txt


class _NavTocParser(HTMLParser):
    """Parse EPUB3 nav.xhtml `<nav epub:type="toc">` nested `<ol>/<li>/<a>`."""

    def __init__(self, nav_path: str):
        super().__init__(convert_charrefs=True)
        self.nav_dir = posixpath.dirname(nav_path)
        self._in_toc = False
        self._toc_depth = 0
        self._ol_depth = 0
        self._in_a = False
        self._cur_href = ""
        self._cur_title: list[str] = []
        self.items: list[tuple[int, str, str, str]] = []  # (level, title, doc_path, frag)

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        if not self._in_toc:
            if tag_l == "nav":
                epub_type = _attr(attrs, "type").lower().split()
                role = attrs.get("role", "").lower()
                if "toc" in epub_type or role == "doc-toc":
                    self._in_toc = True
                    self._toc_depth = 1
            return

        if tag_l == "nav":
            self._toc_depth += 1
        elif tag_l == "ol":
            self._ol_depth += 1
        elif tag_l == "a":
            self._in_a = True
            self._cur_href = attrs.get("href", "").strip()
            self._cur_title.clear()

    def handle_endtag(self, tag: str) -> None:
        if not self._in_toc:
            return
        tag_l = tag.lower()
        if tag_l == "a" and self._in_a:
            title = _WS_RE.sub(" ", "".join(self._cur_title)).strip()
            if title and self._cur_href:
                doc_part, _, frag = self._cur_href.partition("#")
                doc_path = _norm_zip_path(self.nav_dir, doc_part) if doc_part else ""
                if doc_path:
                    self.items.append((max(1, min(3, self._ol_depth)), title, doc_path, frag))
            self._in_a = False
            self._cur_href = ""
            self._cur_title.clear()
        elif tag_l == "ol" and self._ol_depth > 0:
            self._ol_depth -= 1
        elif tag_l == "nav":
            self._toc_depth -= 1
            if self._toc_depth <= 0:
                self._in_toc = False

    def handle_data(self, data: str) -> None:
        if self._in_toc and self._in_a:
            self._cur_title.append(data)


def _read_zip_member(zf: zipfile.ZipFile, info_map: dict[str, zipfile.ZipInfo], path: str, budget: list[int]) -> bytes:
    clean = path.lstrip("/")
    info = info_map.get(clean)
    if info is None:
        raise ValueError(f"EPUB 缺少必需条目: {clean}")
    if info.file_size > _MAX_ENTRY_BYTES or budget[0] + info.file_size > _MAX_TOTAL_READ_BYTES:
        raise ValueError("EPUB 文本体积超出单本安全解析上限")
    data = zf.read(info)
    if len(data) > _MAX_ENTRY_BYTES or budget[0] + len(data) > _MAX_TOTAL_READ_BYTES:
        raise ValueError("EPUB 文本体积超出单本安全解析上限")
    budget[0] += len(data)
    return data


def _parse_ncx_toc(ncx_bytes: bytes, ncx_path: str) -> list[tuple[int, str, str, str]]:
    ncx_dir = posixpath.dirname(ncx_path)
    root = ET.fromstring(ncx_bytes)
    items: list[tuple[int, str, str, str]] = []

    def walk(elem: ET.Element, level: int) -> None:
        for child in elem:
            if _local_tag(child.tag) != "navpoint":
                continue
            label_text = ""
            src = ""
            for sub in child:
                st = _local_tag(sub.tag)
                if st == "navlabel":
                    label_text = _WS_RE.sub(" ", "".join(sub.itertext())).strip()
                elif st == "content":
                    src = sub.attrib.get("src", "").strip()
            if label_text and src:
                doc_part, _, frag = src.partition("#")
                doc_path = _norm_zip_path(ncx_dir, doc_part)
                if doc_path:
                    items.append((max(1, min(3, level)), label_text, doc_path, frag))
            walk(child, level + 1)

    for child in root:
        if _local_tag(child.tag) == "navmap":
            walk(child, 1)
    return items


def _build_toc_tree(flat_items: list[tuple[int, str, int]], total_pages: int) -> list[TocNode]:
    """Build nested TocNode hierarchy and fill end_page bounds."""
    if not flat_items:
        return []
    nodes: list[TocNode] = []
    stack: list[TocNode] = []
    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"epub-ch-{counter:03d}"

    for level, title, start_page in flat_items:
        node = TocNode(
            node_id=next_id(),
            title=title[:120],
            level=max(1, min(3, level)),
            start_page=max(1, min(total_pages, start_page)),
            end_page=total_pages,
        )
        while stack and stack[-1].level >= node.level:
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            nodes.append(node)
        stack.append(node)

    # Set end_page based on sibling ordering
    def finalize(siblings: list[TocNode], parent_end: int) -> None:
        for i, node in enumerate(siblings):
            if i + 1 < len(siblings):
                nxt_start = siblings[i + 1].start_page
                node.end_page = max(node.start_page, nxt_start - 1 if nxt_start > node.start_page else node.start_page)
            else:
                node.end_page = max(node.start_page, parent_end)
            if node.children:
                finalize(node.children, node.end_page)

    finalize(nodes, total_pages)
    return nodes


def _block_bbox(kind: str, idx: int, total: int) -> list[float]:
    top = 0.06
    span = 0.88
    step = span / max(1, total)
    y0 = round(top + idx * step, 4)
    y1 = round(min(0.96, y0 + max(0.015, step * 0.88)), 4)
    if y1 <= y0:
        y1 = round(min(0.99, y0 + 0.01), 4)
    if kind == "quote":
        return [0.16, y0, 0.88, y1]
    if kind == "heading":
        return [0.08, y0, 0.90, y1]
    return [0.08, y0, 0.92, y1]


def extract_epub_book(
    epub_path: Path,
    profile: str = "auto",
    title_override: str | None = None,
    fallback_name: str | None = None,
) -> tuple[ExtractedBook, dict[int, list[InlineNoteItem]]]:
    """只读解析 EPUB2/EPUB3 为统一 BookPack 结构与跨页内联注释表。"""
    file_size = epub_path.stat().st_size
    sha256 = compute_sha256(epub_path)

    with zipfile.ZipFile(epub_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise ValueError("EPUB 文件条目过多，无法安全解析")
        info_map: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            if info.is_dir() or "\\" in info.filename:
                continue
            norm = posixpath.normpath(info.filename.lstrip("/"))
            if norm.startswith(".."):
                continue
            info_map[norm] = info

        budget = [0]
        container_bytes = _read_zip_member(zf, info_map, "META-INF/container.xml", budget)
        try:
            croot = ET.fromstring(container_bytes)
        except ET.ParseError as exc:
            raise ValueError("EPUB container.xml 格式损坏") from exc

        opf_path = ""
        for elem in croot.iter():
            if _local_tag(elem.tag) == "rootfile":
                opf_path = elem.attrib.get("full-path", "").strip().lstrip("/")
                if opf_path:
                    break
        if not opf_path:
            raise ValueError("EPUB 缺少 OPF 清单路径")

        opf_dir = posixpath.dirname(opf_path)
        opf_bytes = _read_zip_member(zf, info_map, opf_path, budget)
        try:
            opf = ET.fromstring(opf_bytes)
        except ET.ParseError as exc:
            raise ValueError("EPUB OPF 清单格式损坏") from exc

        meta_title = ""
        authors: list[str] = []
        meta_lang = ""
        manifest_items: dict[str, tuple[str, str, str]] = {}  # id -> (href, media_type, properties)
        spine_ids: list[str] = []
        spine_toc_id = ""

        for child in opf:
            lt = _local_tag(child.tag)
            if lt == "metadata":
                for m in child:
                    mlt = _local_tag(m.tag)
                    txt = _WS_RE.sub(" ", "".join(m.itertext())).strip()
                    if not txt:
                        continue
                    if mlt == "title" and not meta_title:
                        meta_title = txt
                    elif mlt == "creator" and txt not in authors:
                        authors.append(txt)
                    elif mlt == "language" and not meta_lang:
                        meta_lang = txt
            elif lt == "manifest":
                for item in child:
                    if _local_tag(item.tag) != "item":
                        continue
                    iid = item.attrib.get("id", "").strip()
                    href = item.attrib.get("href", "").strip()
                    mtype = item.attrib.get("media-type", "").strip().lower()
                    props = item.attrib.get("properties", "").strip().lower()
                    if iid and href:
                        norm_href = _norm_zip_path(opf_dir, href)
                        if norm_href:
                            manifest_items[iid] = (norm_href, mtype, props)
            elif lt == "spine":
                spine_toc_id = child.attrib.get("toc", "").strip()
                for ref in child:
                    if _local_tag(ref.tag) == "itemref":
                        idref = ref.attrib.get("idref", "").strip()
                        if idref and ref.attrib.get("linear", "yes").lower() != "no":
                            spine_ids.append(idref)
                # Append non-linear endnotes if explicitly referenced or fallback
                for ref in child:
                    if _local_tag(ref.tag) == "itemref" and ref.attrib.get("linear", "yes").lower() == "no":
                        idref = ref.attrib.get("idref", "").strip()
                        if idref and idref not in spine_ids:
                            spine_ids.append(idref)

        if not spine_ids:
            raise ValueError("EPUB 书脊（spine）为空，无法提取正文")

        # 1. Extract TOC candidates
        raw_toc: list[tuple[int, str, str, str]] = []
        nav_item = next(
            (v for v in manifest_items.values() if "nav" in v[2].split() and "html" in v[1]),
            None,
        )
        if nav_item and nav_item[0] in info_map:
            try:
                nav_bytes = _read_zip_member(zf, info_map, nav_item[0], budget)
                np = _NavTocParser(nav_item[0])
                np.feed(nav_bytes.decode("utf-8", errors="replace"))
                np.close()
                raw_toc = np.items
            except Exception:
                raw_toc = []

        if not raw_toc:
            ncx_item = manifest_items.get(spine_toc_id) or next(
                (v for v in manifest_items.values() if v[1] == "application/x-dtbncx+xml"),
                None,
            )
            if ncx_item and ncx_item[0] in info_map:
                try:
                    ncx_bytes = _read_zip_member(zf, info_map, ncx_item[0], budget)
                    raw_toc = _parse_ncx_toc(ncx_bytes, ncx_item[0])
                except Exception:
                    raw_toc = []

        # 2. Parse each spine document into raw blocks & id -> note text map
        doc_blocks: list[tuple[str, list[_RawBlock]]] = []
        global_id_notes: dict[tuple[str, str], str] = {}
        heading_toc_fallback: list[tuple[int, str, str, str]] = []

        for idref in spine_ids:
            item = manifest_items.get(idref)
            if not item:
                continue
            doc_path, media_type, props = item
            if "nav" in props.split():
                # Still inspect in case TOC-only nav isn't needed as reading chapter
                continue
            if media_type and not ("html" in media_type or "xml" in media_type):
                continue
            if doc_path not in info_map:
                continue
            raw_html = _read_zip_member(zf, info_map, doc_path, budget).decode("utf-8", errors="replace")
            parser = _XhtmlExtractor(doc_path)
            parser.feed(raw_html)
            parser.close()
            parser.finish()
            for eid, note_txt in parser.id_notes.items():
                global_id_notes[(doc_path, eid)] = note_txt
            if parser.blocks:
                doc_blocks.append((doc_path, parser.blocks))
                for b in parser.blocks:
                    if b.kind == "heading":
                        frag = b.anchor_ids[0] if b.anchor_ids else ""
                        heading_toc_fallback.append((max(1, min(3, b.level)), b.text, doc_path, frag))

        if not doc_blocks:
            raise ValueError("EPUB 中未检测到可读正文文本")

        # 3. Paginate into virtual reading pages (~1800 chars, new page at spine boundary)
        pages_raw: list[tuple[str, list[_RawBlock]]] = []
        doc_start_page: dict[str, int] = {}
        anchor_page: dict[tuple[str, str], int] = {}

        for doc_path, blocks in doc_blocks:
            chunk: list[_RawBlock] = []
            char_sum = 0
            for blk in blocks:
                if chunk and char_sum + len(blk.text) > _CHARS_PER_VIRTUAL_PAGE:
                    pg_num = len(pages_raw) + 1
                    pages_raw.append((doc_path, chunk))
                    doc_start_page.setdefault(doc_path, pg_num)
                    for prev_b in chunk:
                        for aid in prev_b.anchor_ids:
                            anchor_page.setdefault((doc_path, aid), pg_num)
                    chunk = []
                    char_sum = 0
                chunk.append(blk)
                char_sum += len(blk.text)
            if chunk:
                pg_num = len(pages_raw) + 1
                pages_raw.append((doc_path, chunk))
                doc_start_page.setdefault(doc_path, pg_num)
                for prev_b in chunk:
                    for aid in prev_b.anchor_ids:
                        anchor_page.setdefault((doc_path, aid), pg_num)

        total_pages = len(pages_raw)
        pages: list[PageData] = []
        notes_by_page: dict[int, list[InlineNoteItem]] = {}
        sample_parts: list[str] = []
        total_chars = 0

        for pg_idx, (doc_path, blocks) in enumerate(pages_raw, start=1):
            pblocks: list[PageBlock] = []
            seen_labels: set[str] = set()
            pg_notes: list[InlineNoteItem] = []

            for b_idx, rb in enumerate(blocks):
                schema_kind = "heading" if rb.kind == "heading" else ("footnote" if rb.kind == "footnote" else "paragraph")
                pblocks.append(
                    PageBlock(
                        block_id=f"p{pg_idx}-b{b_idx + 1}",
                        kind=schema_kind,
                        text=rb.text,
                        bbox=_block_bbox(rb.kind, b_idx, len(blocks)),
                    )
                )
                for ref in rb.note_refs:
                    if ref.label in seen_labels:
                        continue
                    note_txt = global_id_notes.get((ref.target_doc, ref.target_frag), "").strip()
                    if not note_txt:
                        continue
                    target_pg = anchor_page.get(
                        (ref.target_doc, ref.target_frag),
                        doc_start_page.get(ref.target_doc, pg_idx),
                    )
                    seen_labels.add(ref.label)
                    pg_notes.append(
                        InlineNoteItem(
                            label=ref.label,
                            raw_marker=ref.raw_marker,
                            text=note_txt,
                            source="epub_note",
                            target_page=target_pg,
                        )
                    )

            if pg_notes:
                notes_by_page[pg_idx] = pg_notes

            pg_text = "\n\n".join(b.text for b in pblocks)
            total_chars += len(pg_text)
            if len(sample_parts) < 12 and pg_text.strip():
                sample_parts.append(pg_text[:1000])

            pages.append(
                PageData(
                    page_num=pg_idx,
                    page_label=str(pg_idx),
                    width_pt=420.0,
                    height_pt=595.0,
                    text=pg_text,
                    blocks=pblocks,
                )
            )

        # 4. Build TOC & StructureMap
        toc_source_list = raw_toc or heading_toc_fallback
        toc_items_mapped: list[tuple[int, str, int]] = []
        for level, title, doc_path, frag in toc_source_list:
            pg_num = anchor_page.get((doc_path, frag)) if frag else None
            if pg_num is None:
                pg_num = doc_start_page.get(doc_path)
            if pg_num is not None:
                toc_items_mapped.append((level, title, pg_num))

        if not toc_items_mapped:
            toc_items_mapped = [(1, title_override or meta_title or fallback_name or epub_path.stem, 1)]

        toc_nodes = _build_toc_tree(toc_items_mapped, total_pages)
        assign_chapter_ids(pages, toc_nodes)

        sample_text = "\n".join(sample_parts)
        title = (title_override or "").strip() or meta_title or fallback_name or epub_path.stem
        lang = _normalize_lang(meta_lang, sample_text)
        avg_chars = round(total_chars / max(1, total_pages), 1)
        inferred_profile = "article" if total_pages <= 50 else "monograph"
        book_profile = profile if profile in {"article", "monograph"} else "auto"
        book_id = f"{slugify_title(title)}-{sha256[:8]}"
        now = utc_now_iso()

        manifest = BookManifest(
            book_id=book_id,
            profile=book_profile,  # type: ignore[arg-type]
            title=title,
            authors=authors,
            primary_doc=DocSlotInfo(
                slot="primary",
                source_type="epub",
                abs_path=str(epub_path),
                sha256=sha256,
                file_size_bytes=file_size,
                language=lang,
                page_count=total_pages,
                has_text_layer=True,
                textless_pages=[],
                avg_chars_per_page=avg_chars,
                toc_source="epub_toc" if raw_toc else "heuristic",
                extracted_at=now,
            ),
            created_at=now,
            updated_at=now,
        )

        # Flat chapter list for StructureMap
        flat_chapters: list[StructureChapterItem] = []

        def collect_struct(nodes: list[TocNode]) -> None:
            for n in nodes:
                flat_chapters.append(
                    StructureChapterItem(
                        node_id=n.node_id,
                        title=n.title,
                        start_page=n.start_page,
                        end_page=n.end_page,
                    )
                )
                if n.children:
                    collect_struct(n.children)

        collect_struct(toc_nodes)
        smap = StructureMap(book_id=book_id, chapters=flat_chapters)
        pages_doc = PagesDocument(
            extractor_version=PAGE_EXTRACTION_VERSION,
            source_sha256=sha256,
            doc_slot="primary",
            page_count=total_pages,
            pages=pages,
        )
        toc_doc = TocDocument(doc_slot="primary", nodes=toc_nodes)
        _ = inferred_profile

        return ExtractedBook(
            manifest=manifest,
            toc=toc_doc,
            pages=pages_doc,
            structure_map=smap,
        ), notes_by_page
