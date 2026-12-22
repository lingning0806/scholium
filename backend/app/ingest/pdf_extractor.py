from __future__ import annotations

import hashlib
import re
import statistics
from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz

from app.ingest.printed_toc import TocLine, build_printed_toc_from_pages
from app.ingest.reading_order import line_bands, reading_columns
from app.ingest.reflow import join_hyphenated_text
from app.ingest.toc_filter import is_scanner_junk_toc
from app.schemas.bookpack import (
    BlockKind,
    BookManifest,
    DocSlotInfo,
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

_FOOTNOTE_START_RE = re.compile(r"^\s*(\d{1,3}[.)\s]|\*+|†)\s*\S")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_DE_HINT_RE = re.compile(r"[äöüßÄÖÜ]|\b(der|die|das|und|nicht|ist|des|dem)\b", re.IGNORECASE)
_FR_HINT_RE = re.compile(r"[éèêëàâùûôîïç]|\b(les|des|une|est|dans|pour|avec)\b", re.IGNORECASE)
_BOLD_FONT_RE = re.compile(
    r"(?:bold|black|heavy|semibold|demibold|demi|simhei|heiti|fzh|黑体|粗体|雅黑|^黑$)",
    re.IGNORECASE,
)
_ITALIC_FONT_RE = re.compile(
    r"(?:italic|oblique|slant|kursiv|\bital\b)",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"[。！？；.?!;:,，、…—]$")
_PURE_SYMBOL_RE = re.compile(r"^[\W_\d]+$")

# 学术章节编号模式（Level 1 / Level 2）
_L1_CN_NUM_RE = re.compile(r"^[一二三四五六七八九十百]+(?:[、.]|[\s\u3000]+).{2,60}$")
_L1_CN_CHAPTER_RE = re.compile(
    r"^第[一二三四五六七八九十百\d]+[编卷部篇章回节](?:[\s\u3000:：].{0,60})?$"
)
_L1_WEST_CHAPTER_RE = re.compile(
    r"^(?:Chapter|Part|Book|Kapitel|Teil|Abschnitt|Chapitre|Livre)\s+[\dIVXLCDM]+(?:[\s:：.\-—].{0,70})?$",
    re.IGNORECASE,
)
_L1_ROMAN_RE = re.compile(
    r"^(?:I\.|(?:II|III|IV|V|VI|VII|VIII|IX|X|XI|XII|XIII|XIV|XV)[.\s\u3000]+)[\s\u3000]*(?![a-z]).{2,70}$"
)
_L1_FIXED_SECTION_RE = re.compile(
    r"^(?:导言|引言|绪论|前言|序言|代序|译者序|结语|结论|余论|附录|参考文献|后记|Introduction|Preface|Conclusion|Appendix|References|Bibliography|Einleitung|Vorwort|Schluss)$",
    re.IGNORECASE,
)
_L2_CN_PAREN_RE = re.compile(r"^[（(][一二三四五六七八九十\d]+[）)][\s\u3000]*.{2,60}$")
_L2_MULTI_NUM_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?[\s\u3000]+.{2,70}$")
_L2_SECTION_SIGN_RE = re.compile(r"^§\s*\d+.*$")
_L2_ARABIC_RE = re.compile(r"^\d+[、.][\s\u3000]+.{2,60}$")
_NOISE_HEADING_RE = re.compile(
    r"(?:译者按|译\s*[（(]?trans\.?|trans\.|作者简介|Author|\*\*|^\*+$|^摘要$|^Abstract$|^关键词|^Keywords|收稿日期|基金项目|中图分类号|文献标识码|DOI\s*[:：]|"
    r"^(?:1[5-9]\d\d|20\d\d)[.\s]|(?:->|→|-►|►)|Siehe\s+Erkl\.\s*Anm\.|Erkl\.\s*Anm\.\s*zu\b|\bS\.\s*\d+\s*[-–—]\s*\d+|^\d+\.\d+\s+(?:Siehe|Vgl\.|Cf\.|See\s+))",
    re.IGNORECASE,
)
_REAL_WORD_3_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
_ROMAN_PREFIX_SPLIT_RE = re.compile(
    r"^(?:I\.|(?:II|III|IV|V|VI|VII|VIII|IX|X|XI|XII|XIII|XIV|XV)[.\s\u3000]+)[\s\u3000]*(.+)$"
)
_CONCORDANCE_TAIL_RE = re.compile(
    r"^(?:[IVXLCDM\d\s,\-–—fJ.;:()\[\]]+)$"
)


@dataclass
class ExtractedBook:
    manifest: BookManifest
    toc: TocDocument
    pages: PagesDocument
    structure_map: StructureMap


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def detect_language(sample_text: str) -> str:
    if not sample_text.strip():
        return "en"
    total = len(sample_text)
    cjk_count = len(_CJK_RE.findall(sample_text))
    if cjk_count / max(total, 1) > 0.12:
        return "zh"
    de_hits = len(_DE_HINT_RE.findall(sample_text))
    fr_hits = len(_FR_HINT_RE.findall(sample_text))
    if de_hits > fr_hits and de_hits >= 4:
        return "de"
    if fr_hits > de_hits and fr_hits >= 4:
        return "fr"
    return "en"


def _clamp01(v: float) -> float:
    return round(max(0.0, min(1.0, v)), 4)


def _normalize_bbox(bbox: tuple[float, float, float, float], w: float, h: float) -> list[float]:
    if w <= 0 or h <= 0:
        return [0.0, 0.0, 1.0, 1.0]
    x0, y0, x1, y1 = bbox
    return [_clamp01(x0 / w), _clamp01(y0 / h), _clamp01(x1 / w), _clamp01(y1 / h)]


def _decode_pdf_font_name(raw_font: str) -> str:
    """兼容 CNKI / 方正 / Word 导出的 GBK 字体名（将 Latin-1 字节安全还原为中文名）。"""
    if not raw_font:
        return ""
    cleaned = raw_font.split("+", 1)[-1].strip()
    try:
        return cleaned.encode("latin-1").decode("gbk")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return cleaned


def _weighted_median(pairs: list[tuple[float, int]]) -> float:
    if not pairs:
        return 10.5
    sorted_pairs = sorted(pairs, key=lambda x: x[0])
    total_w = sum(max(1, w) for _, w in sorted_pairs)
    half = total_w / 2.0
    acc = 0
    for val, w in sorted_pairs:
        acc += max(1, w)
        if acc >= half:
            return val
    return sorted_pairs[-1][0]


def _split_columns(block: dict):
    """MuPDF may group separate columns on a shared baseline into one block."""
    lines = block.get("lines", [])
    cuts = [0]
    for i in range(1, len(lines)):
        a, b = (line["bbox"] for line in lines[i - 1:i + 1])
        gap = max(a[0] - b[2], b[0] - a[2])
        height = max(a[3] - a[1], b[3] - b[1])
        if min(a[3], b[3]) > max(a[1], b[1]) and gap > 2 * height:
            cuts.append(i)
    if len(cuts) == 1:
        yield block
        return
    cuts.append(len(lines))
    for start, end in zip(cuts, cuts[1:]):
        group = lines[start:end]
        rect = fitz.Rect()
        for line in group:
            rect |= fitz.Rect(line["bbox"])
        yield {**block, "lines": group, "bbox": tuple(rect)}


def _merge_style_spans(text: str, spans: list[InlineStyleSpan]) -> list[InlineStyleSpan]:
    """Merge adjacent identical style spans (bridging single spaces) and clamp to text bounds."""
    limit = len(text)
    if limit <= 0 or not spans:
        return []
    by_style: dict[str, list[tuple[int, int]]] = {}
    for sp in spans:
        s = max(0, min(limit, sp.start))
        e = max(s, min(limit, sp.end))
        if e > s:
            by_style.setdefault(sp.style, []).append((s, e))
    merged: list[InlineStyleSpan] = []
    for style, pairs in by_style.items():
        pairs.sort()
        cur_s, cur_e = pairs[0]
        for s, e in pairs[1:]:
            gap = text[cur_e:s]
            if s <= cur_e or (style in ("em", "strong") and gap in (" ", "\u00a0")):
                cur_e = max(cur_e, e)
            else:
                merged.append(InlineStyleSpan(start=cur_s, end=cur_e, style=style))  # type: ignore[arg-type]
                cur_s, cur_e = s, e
        merged.append(InlineStyleSpan(start=cur_s, end=cur_e, style=style))  # type: ignore[arg-type]
    merged.sort(key=lambda sp: (sp.start, sp.end, sp.style))
    return merged


def _extract_block_features(
    raw_block: dict,
) -> tuple[str, float, float, str, bool, int, list[InlineStyleSpan]]:
    """从 PyMuPDF dict block 提取连字符修复后文本、中位/最大字号、主字体、是否粗体、字符数与行内样式。"""
    lines_out: list[tuple[str, list[InlineStyleSpan]]] = []
    sizes: list[float] = []
    font_weights: dict[str, int] = {}
    bold_chars = 0
    total_chars = 0

    for line in raw_block.get("lines", []):
        spans = line.get("spans", [])
        line_sizes: list[float] = []
        line_mids: list[float] = []
        for sp in spans:
            t = sp.get("text", "")
            if not t.strip():
                continue
            sz = sp.get("size")
            if isinstance(sz, (int, float)) and sz > 0:
                line_sizes.append(float(sz))
            bbox = sp.get("bbox")
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                line_mids.append((float(bbox[1]) + float(bbox[3])) / 2.0)
        line_med_sz = statistics.median(line_sizes) if line_sizes else 10.5
        line_mid_y = statistics.median(line_mids) if line_mids else 0.0
        line_h = max(line_med_sz, 1.0)

        parts: list[str] = []
        raw_line_styles: list[InlineStyleSpan] = []
        cur_pos = 0
        for sp in spans:
            txt = sp.get("text", "")
            if not txt:
                continue
            sp_start = cur_pos
            parts.append(txt)
            cur_pos += len(txt)
            sz = sp.get("size")
            if isinstance(sz, (int, float)) and sz > 0:
                sizes.append(float(sz))
            non_ws = len(re.sub(r"\s+", "", txt))
            if non_ws > 0:
                total_chars += non_ws
                font_name = _decode_pdf_font_name(str(sp.get("font") or ""))
                if font_name:
                    font_weights[font_name] = font_weights.get(font_name, 0) + non_ws
                flags = int(sp.get("flags") or 0)
                is_sp_bold = bool((flags & 16) or (font_name and _BOLD_FONT_RE.search(font_name)))
                is_sp_italic = bool((flags & 2) or (font_name and _ITALIC_FONT_RE.search(font_name)))
                if is_sp_bold:
                    bold_chars += non_ws
                sp_sz = float(sz) if isinstance(sz, (int, float)) and sz > 0 else line_med_sz
                bbox = sp.get("bbox")
                sp_mid_y = (
                    (float(bbox[1]) + float(bbox[3])) / 2.0
                    if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                    else line_mid_y
                )
                is_sup = bool(flags & 1) or (
                    non_ws <= 6
                    and sp_sz <= line_med_sz * 0.78
                    and sp_mid_y < line_mid_y - line_h * 0.14
                )
                is_sub = (
                    not is_sup
                    and non_ws <= 10
                    and sp_sz <= line_med_sz * 0.78
                    and sp_mid_y > line_mid_y + line_h * 0.14
                )
                if is_sp_italic:
                    raw_line_styles.append(InlineStyleSpan(start=sp_start, end=cur_pos, style="em"))
                if is_sp_bold:
                    raw_line_styles.append(InlineStyleSpan(start=sp_start, end=cur_pos, style="strong"))
                if is_sup:
                    raw_line_styles.append(InlineStyleSpan(start=sp_start, end=cur_pos, style="sup"))
                elif is_sub:
                    raw_line_styles.append(InlineStyleSpan(start=sp_start, end=cur_pos, style="sub"))

        raw_joined = "".join(parts)
        lead_ws = len(raw_joined) - len(raw_joined.lstrip())
        joined = raw_joined.strip()
        if joined:
            trimmed_styles: list[InlineStyleSpan] = []
            for st in raw_line_styles:
                s = max(0, st.start - lead_ws)
                e = min(len(joined), st.end - lead_ws)
                if e > s:
                    trimmed_styles.append(InlineStyleSpan(start=s, end=e, style=st.style))
            lines_out.append((joined, trimmed_styles))

    # 修复西文/德文行尾连字符断词并保护硬复合词与悬空连字符，同时精确映射行内样式偏移
    merged_lines: list[tuple[str, list[InlineStyleSpan]]] = []
    for ln_txt, ln_styles in lines_out:
        if merged_lines:
            prev_txt, prev_styles = merged_lines[-1]
            prev_r = prev_txt.rstrip()
            if prev_r and prev_r[-1] in "-\u00ad\u2010\u2011\u00ac" and ln_txt[:1].isalpha():
                joined, right_offset, stripped = join_hyphenated_text(prev_txt, ln_txt)
                cut = len(prev_r) - 1 if stripped else len(prev_r)
                new_prev_styles = [
                    InlineStyleSpan(start=st.start, end=min(st.end, cut), style=st.style)
                    for st in prev_styles
                    if st.start < cut
                ]
                lead_trim = len(ln_txt) - len(ln_txt.lstrip())
                shifted_cur: list[InlineStyleSpan] = []
                for st in ln_styles:
                    s = max(0, st.start - lead_trim) + right_offset
                    e = max(0, st.end - lead_trim) + right_offset
                    if e > s and s < len(joined):
                        shifted_cur.append(
                            InlineStyleSpan(start=s, end=min(e, len(joined)), style=st.style)
                        )
                merged_lines[-1] = (joined, new_prev_styles + shifted_cur)
                continue
        merged_lines.append((ln_txt, ln_styles))

    out_parts: list[str] = []
    all_styles: list[InlineStyleSpan] = []
    offset = 0
    for idx, (ln_txt, ln_styles) in enumerate(merged_lines):
        if idx > 0:
            out_parts.append("\n")
            offset += 1
        out_parts.append(ln_txt)
        for st in ln_styles:
            all_styles.append(InlineStyleSpan(start=st.start + offset, end=st.end + offset, style=st.style))
        offset += len(ln_txt)

    text = "".join(out_parts).strip()
    median_size = statistics.median(sizes) if sizes else 10.5
    max_size = max(sizes) if sizes else median_size
    dominant_font = (
        max(font_weights.items(), key=lambda kv: kv[1])[0] if font_weights else ""
    )
    is_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.5
    return text, median_size, max_size, dominant_font, is_bold, total_chars, _merge_style_spans(text, all_styles)


def _sort_blocks_reading_order(blocks: list[dict], page_width: float) -> list[dict]:
    """支持单栏与双栏学术 PDF 的阅读顺序排序（左栏先于右栏）。"""
    def bbox(block: dict):
        return block["bbox"]

    columns = reading_columns(blocks, page_width, bbox, lambda b: b.get("text", ""))
    return [block for column in columns for band in line_bands(column, bbox, page_width) for block in band]


def _detect_heading_level(text: str) -> int | None:
    """识别中外学术章节编号标题并返回建议层级（1 或 2）。"""
    flat = re.sub(r"\s+", " ", text.replace("\n", " ")).strip()
    if len(flat) < 2 or len(flat) > 90:
        return None
    if _PURE_SYMBOL_RE.match(flat) or _SENTENCE_END_RE.search(flat):
        return None
    if _NOISE_HEADING_RE.search(flat):
        return None

    if _L1_ROMAN_RE.match(flat):
        rm = _ROMAN_PREFIX_SPLIT_RE.match(flat)
        tail = rm.group(1).strip() if rm else ""
        if tail and not _CONCORDANCE_TAIL_RE.fullmatch(tail) and _REAL_WORD_3_RE.search(tail):
            return 1
        return None
    if (
        _L1_CN_NUM_RE.match(flat)
        or _L1_CN_CHAPTER_RE.match(flat)
        or _L1_WEST_CHAPTER_RE.match(flat)
        or _L1_FIXED_SECTION_RE.match(flat)
    ):
        return 1
    if (
        _L2_CN_PAREN_RE.match(flat)
        or _L2_MULTI_NUM_RE.match(flat)
        or _L2_SECTION_SIGN_RE.match(flat)
        or _L2_ARABIC_RE.match(flat)
    ):
        return 2
    return None


def _classify_block(
    text: str,
    norm_bbox: list[float],
    block_size: float,
    body_size: float,
    dominant_font: str = "",
    body_font: str = "",
    is_bold: bool = False,
) -> tuple[BlockKind, int | None]:
    y0, y1 = norm_bbox[1], norm_bbox[3]
    line_count = text.count("\n") + 1
    if (y1 <= 0.085 or y0 >= 0.925) and len(text) <= 90 and line_count <= 2:
        return "header_footer", None
    if y0 >= 0.72 and (
        block_size <= body_size * 0.90 or _FOOTNOTE_START_RE.match(text)
    ):
        return "footnote", None

    flat = re.sub(r"\s+", " ", text.replace("\n", " ")).strip()
    if (
        line_count <= 2
        and 2 <= len(flat) <= 90
        and not _PURE_SYMBOL_RE.match(flat)
        and not _SENTENCE_END_RE.search(flat)
    ):
        heading_level = _detect_heading_level(flat)
        font_switched = bool(
            dominant_font
            and body_font
            and dominant_font != body_font
            and _BOLD_FONT_RE.search(dominant_font)
        )
        # (A) 字号显著放大
        if block_size >= body_size * 1.18 and not _NOISE_HEADING_RE.search(flat):
            return "heading", heading_level or 1
        # (B) 粗体/黑体切换且字号略大于正文（覆盖 11pt 宋体正文 + 12pt 黑体标题）
        if (is_bold or font_switched) and block_size >= body_size * 1.05 and not _NOISE_HEADING_RE.search(flat):
            return "heading", heading_level or 1
        # (C) 命中学术编号正则且伴随字号/字体/加粗强调
        if heading_level is not None:
            if heading_level == 2 and _L2_ARABIC_RE.match(flat):
                if is_bold or font_switched or block_size >= body_size * 1.05:
                    return "heading", 2
            elif is_bold or font_switched or (dominant_font and body_font and dominant_font != body_font) or block_size >= body_size * 1.03:
                return "heading", heading_level

    return "paragraph", None


def _build_toc_tree(raw_toc: list, page_count: int) -> list[TocNode]:
    """将 PyMuPDF flat toc [[level, title, page], ...] 转为嵌套 TocNode 并填充起止页。"""
    if not raw_toc:
        return []

    flat: list[tuple[int, str, int]] = []
    for entry in raw_toc:
        if len(entry) < 3:
            continue
        lvl = max(1, int(entry[0]))
        title = str(entry[1]).strip() or "未命名章节"
        pg = max(1, min(page_count, int(entry[2]) if entry[2] > 0 else 1))
        flat.append((lvl, title, pg))

    if not flat:
        return []

    # 先按同级及更高级别计算扁平 end_page
    end_pages: list[int] = [page_count] * len(flat)
    for i, (lvl_i, _, _) in enumerate(flat):
        for j in range(i + 1, len(flat)):
            lvl_j, _, pg_j = flat[j]
            if lvl_j <= lvl_i:
                end_pages[i] = max(flat[i][2], pg_j - 1 if pg_j > flat[i][2] else pg_j)
                break

    roots: list[TocNode] = []
    stack: list[tuple[int, TocNode]] = []
    counters: dict[int, int] = {}

    for idx, (lvl, title, start_pg) in enumerate(flat):
        counters[lvl] = counters.get(lvl, 0) + 1
        # 重置更深层级计数
        for deeper in list(counters.keys()):
            if deeper > lvl:
                counters.pop(deeper, None)

        while stack and stack[-1][0] >= lvl:
            stack.pop()

        prefix = stack[-1][1].node_id if stack else "ch"
        node_id = f"{prefix}-{counters[lvl]:02d}"
        node = TocNode(
            node_id=node_id,
            title=title,
            level=lvl,
            start_page=start_pg,
            end_page=max(start_pg, end_pages[idx]),
            children=[],
        )
        if stack:
            stack[-1][1].children.append(node)
        else:
            roots.append(node)
        stack.append((lvl, node))

    return roots


def _build_heuristic_toc(
    pages: list[PageData],
    block_levels: dict[str, int | None] | None = None,
) -> tuple[list[TocNode], int]:
    """当 PDF 无内置书签目录（或极残缺）时，基于学术编号标题与字号切换构建层次化目录。"""
    block_levels = block_levels or {}
    structured: list[tuple[int, str, int]] = []
    fallback_headings: list[tuple[int, str, int]] = []

    for p in pages:
        for b in p.blocks:
            if b.kind != "heading":
                continue
            title = re.sub(r"\s+", " ", b.text.replace("\n", " ")).strip()
            if len(title) < 2 or _PURE_SYMBOL_RE.match(title):
                continue
            if _NOISE_HEADING_RE.search(title):
                continue
            explicit_lvl = _detect_heading_level(title)
            if explicit_lvl is not None:
                structured.append((explicit_lvl, title[:80], p.page_num))
            else:
                # 排除封面英文副标题或作者装饰行后作为兜底候选
                if p.page_num <= 2 and len(fallback_headings) >= 2:
                    continue
                lvl = block_levels.get(b.block_id) or 1
                if not fallback_headings or fallback_headings[-1][2] != p.page_num:
                    fallback_headings.append((lvl, title[:80], p.page_num))

    total = len(pages)
    chosen: list[tuple[int, str, int]] = []
    structured_count = len(structured)

    if structured_count >= 2:
        chosen = list(structured)
        first_pg = chosen[0][2]
        if first_pg > 1:
            chosen.insert(0, (1, "篇首与引言", 1))
    elif len(fallback_headings) + structured_count >= 2:
        # 混合少量编号标题与普通大字号标题（按页码去重）
        seen_keys: set[tuple[int, str]] = set()
        merged = structured + fallback_headings
        merged.sort(key=lambda item: item[2])
        for lvl, title, pg in merged:
            if (pg, title) in seen_keys:
                continue
            seen_keys.add((pg, title))
            chosen.append((lvl, title, pg))

    if len(chosen) >= 2:
        # 复用 _build_toc_tree([level, title, page]) 构造规范嵌套树与起止页
        nodes = _build_toc_tree([[lvl, t, pg] for lvl, t, pg in chosen], total)
        return nodes, structured_count

    # 兜底每 15 页切一段
    step = 15 if total > 20 else max(1, total)
    nodes = []
    idx = 1
    for start in range(1, total + 1, step):
        end = min(total, start + step - 1)
        nodes.append(
            TocNode(
                node_id=f"ch-{idx:02d}",
                title=f"第 {idx} 节（p.{start}–{end}）",
                level=1,
                start_page=start,
                end_page=end,
            )
        )
        idx += 1
    return nodes, structured_count


def flatten_toc(nodes: list[TocNode]) -> list[TocNode]:
    out: list[TocNode] = []
    for n in nodes:
        out.append(n)
        if n.children:
            out.extend(flatten_toc(n.children))
    return out


def assign_chapter_ids(pages: list[PageData], toc_nodes: list[TocNode]) -> None:
    """为每页分配最细粒度的所属章节 node_id。"""
    flat = flatten_toc(toc_nodes)
    for page in pages:
        matched: TocNode | None = None
        for node in flat:
            if node.start_page <= page.page_num <= node.end_page:
                if matched is None or node.level >= matched.level:
                    matched = node
        page.chapter_node_id = matched.node_id if matched else None


def extract_pdf_book(
    abs_path: Path,
    profile: str = "auto",
    title_override: str | None = None,
    *, fallback_name: str | None = None,
) -> ExtractedBook:
    """只读打开本地 PDF，提取目录、逐页文本层与归一化坐标。扫描页保留尺寸和页序，OCR 单独按需生成。"""
    resolved = abs_path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"PDF 文件不存在: {resolved}")
    if resolved.suffix.lower() != ".pdf":
        raise ValueError(f"仅支持 .pdf 文件，当前文件为: {resolved.name}")

    sha256 = compute_sha256(resolved)
    file_size = resolved.stat().st_size

    doc = fitz.open(str(resolved))
    try:
        if not doc.is_pdf:
            raise ValueError("文件内容不是 PDF。")
        if doc.is_encrypted and not doc.authenticate(""):
            raise ValueError("该 PDF 受密码加密保护，无法读取文本层。")

        page_count = doc.page_count
        if page_count == 0:
            raise ValueError("PDF 页数为 0，无法导入。")

        raw_meta = doc.metadata or {}
        raw_title = (title_override or raw_meta.get("title") or "").strip()
        if not raw_title or raw_title.lower() in {"untitled", "unknown"}:
            raw_title = (fallback_name or resolved.stem).replace("_", " ").strip() or resolved.name
        raw_author = (raw_meta.get("author") or "").strip()
        authors = (
            [a.strip() for a in re.split(r"[;,/]", raw_author) if a.strip()]
            if raw_author
            else []
        )

        # 第一遍抽取原始块并按字符权重估算全书正文基准字号与主字体
        raw_pages_blocks: list[tuple[int, str, float, float, list[dict]]] = []
        raw_toc_lines_by_page: dict[int, list[TocLine]] = {}
        size_pairs: list[tuple[float, int]] = []
        font_weights: dict[str, int] = {}
        total_non_ws_chars = 0

        flags = fitz.TEXTFLAGS_TEXT | fitz.TEXT_DEHYPHENATE
        for page_idx in range(page_count):
            page = doc.load_page(page_idx)
            # MuPDF returns unrotated text geometry even for rotated pages.
            rect = page.rect * page.derotation_matrix
            w, h = float(rect.width), float(rect.height)
            label = (page.get_label() or "").strip() or str(page_idx + 1)
            page_dict = page.get_text("dict", flags=flags, sort=True)

            # Collect lightweight normalized raw lines for printed TOC detection & offset verification
            if w > 0 and h > 0:
                page_toc_lines: list[TocLine] = []
                for raw_b in page_dict.get("blocks", []):
                    if raw_b.get("type", 0) != 0:
                        continue
                    for raw_l in raw_b.get("lines", []):
                        l_txt = "".join(s.get("text", "") for s in raw_l.get("spans", [])).strip()
                        if not l_txt:
                            continue
                        lx0, ly0, lx1, ly1 = raw_l.get("bbox", (0.0, 0.0, 0.0, 0.0))
                        page_toc_lines.append(
                            TocLine(
                                text=l_txt,
                                bbox=(
                                    max(0.0, min(1.0, lx0 / w)),
                                    max(0.0, min(1.0, ly0 / h)),
                                    max(0.0, min(1.0, lx1 / w)),
                                    max(0.0, min(1.0, ly1 / h)),
                                ),
                            )
                        )
                if page_toc_lines:
                    raw_toc_lines_by_page[page_idx + 1] = page_toc_lines

            text_blocks: list[dict] = []
            chunks = (part for raw in page_dict.get("blocks", [])
                      if raw.get("type", 0) == 0 for part in _split_columns(raw))
            for blk in chunks:
                txt, med_sz, max_sz, dom_font, is_bold, n_chars, inline_styles = _extract_block_features(blk)
                if not txt:
                    continue
                total_non_ws_chars += n_chars
                if n_chars > 0:
                    size_pairs.append((med_sz, n_chars))
                    if dom_font:
                        font_weights[dom_font] = font_weights.get(dom_font, 0) + n_chars
                text_blocks.append(
                    {
                        "bbox": tuple(blk.get("bbox", (0.0, 0.0, w, h))),
                        "text": txt,
                        "size": max_sz if len(txt) <= 90 else med_sz,
                        "font": dom_font,
                        "is_bold": is_bold,
                        "inline_styles": inline_styles,
                    }
                )
            sorted_blocks = _sort_blocks_reading_order(text_blocks, w)
            raw_pages_blocks.append((page_idx + 1, label, w, h, sorted_blocks))

        avg_chars = total_non_ws_chars / max(page_count, 1)
        body_size = _weighted_median(size_pairs)
        body_font = (
            max(font_weights.items(), key=lambda kv: kv[1])[0] if font_weights else ""
        )

        pages: list[PageData] = []
        sample_chunks: list[str] = []
        block_levels: dict[str, int | None] = {}
        for page_num, label, w, h, sorted_blocks in raw_pages_blocks:
            source_page = doc.load_page(page_num - 1)
            display = source_page.rect
            rotation = source_page.rotation_matrix
            page_blocks: list[PageBlock] = []
            body_texts: list[str] = []
            for b_idx, blk in enumerate(sorted_blocks, start=1):
                nbbox = _normalize_bbox(blk["bbox"], w, h)
                kind, h_lvl = _classify_block(
                    blk["text"],
                    nbbox,
                    blk["size"],
                    body_size,
                    dominant_font=blk["font"],
                    body_font=body_font,
                    is_bold=blk["is_bold"],
                )
                if source_page.rotation:
                    nbbox = _normalize_bbox(tuple(fitz.Rect(blk["bbox"]) * rotation),
                                            display.width, display.height)
                bid = f"p{page_num}-b{b_idx:02d}"
                block_levels[bid] = h_lvl
                page_blocks.append(
                    PageBlock(
                        block_id=bid,
                        kind=kind,
                        text=blk["text"],
                        bbox=nbbox,
                        inline_styles=(blk.get("inline_styles") or None) if kind != "heading" else None,
                    )
                )
                if kind != "header_footer":
                    body_texts.append(blk["text"])
            page_text = "\n\n".join(body_texts).strip()
            if len(sample_chunks) < 12 and page_text:
                sample_chunks.append(page_text[:600])
            pages.append(
                PageData(
                    page_num=page_num,
                    page_label=label,
                    width_pt=round(display.width, 2),
                    height_pt=round(display.height, 2),
                    text=page_text,
                    blocks=page_blocks,
                )
            )

        raw_toc = doc.get_toc(simple=False)
        toc_nodes = _build_toc_tree(raw_toc, page_count)
        toc_source = "pdf_outline"
        if toc_nodes and is_scanner_junk_toc(TocDocument(doc_slot="primary", nodes=toc_nodes), page_count):
            toc_nodes = []
            raw_toc = []
        if not toc_nodes:
            printed_toc_doc, _, printed_verified = build_printed_toc_from_pages(
                raw_toc_lines_by_page,
                page_count,
                doc_slot="primary",
                detect_heading_level_fn=_detect_heading_level,
                build_toc_tree_fn=_build_toc_tree,
                scan_limit=25,
                require_verified_offset=True,
            )
            if printed_verified and len(flatten_toc(printed_toc_doc.nodes)) >= 2:
                toc_nodes = printed_toc_doc.nodes
                toc_source = "printed_toc"
            else:
                toc_nodes, structured_cnt = _build_heuristic_toc(pages, block_levels)
                toc_source = "heuristic" if toc_nodes else "pdf_outline"
                # 对无文字层纯扫描 PDF 不生成人工 `第 1 节 (p.1–15)` 合成切分，保持空目录由后续真实章节驱动
                if not any(p.text.strip() for p in pages) and structured_cnt == 0:
                    toc_nodes = []
        elif len(raw_toc) <= 2 and page_count >= 15:
            printed_toc_doc, _, printed_verified = build_printed_toc_from_pages(
                raw_toc_lines_by_page,
                page_count,
                doc_slot="primary",
                detect_heading_level_fn=_detect_heading_level,
                build_toc_tree_fn=_build_toc_tree,
                scan_limit=25,
                require_verified_offset=True,
            )
            if printed_verified and len(flatten_toc(printed_toc_doc.nodes)) >= 2:
                toc_nodes = printed_toc_doc.nodes
                toc_source = "printed_toc"
            else:
                heuristic_nodes, structured_cnt = _build_heuristic_toc(pages, block_levels)
                if structured_cnt >= 3:
                    toc_nodes = heuristic_nodes
                    toc_source = "heuristic"

        assign_chapter_ids(pages, toc_nodes)
        empty_pages = [p.page_num for p in pages if not p.text.strip()]
        has_body = len(empty_pages) < page_count
        language = detect_language("\n".join(sample_chunks)) if has_body else "und"
        now = utc_now_iso()
        book_id = f"{slugify_title(raw_title)}-{sha256[:8]}"

        manifest = BookManifest(
            book_id=book_id,
            profile=profile if profile in {"auto", "article", "monograph"} else "auto",  # type: ignore[arg-type]
            title=raw_title,
            authors=authors,
            primary_doc=DocSlotInfo(
                slot="primary",
                source_type="pdf",
                abs_path=str(resolved),
                sha256=sha256,
                file_size_bytes=file_size,
                language=language,
                page_count=page_count,
                has_text_layer=has_body,
                textless_pages=empty_pages,
                avg_chars_per_page=round(avg_chars, 1),
                toc_source=toc_source,  # type: ignore[arg-type]
                extracted_at=now,
            ),
            created_at=now,
            updated_at=now,
        )

        toc_doc = TocDocument(doc_slot="primary", nodes=toc_nodes)
        pages_doc = PagesDocument(
            doc_slot="primary", page_count=page_count, pages=pages,
            extractor_version=PAGE_EXTRACTION_VERSION, source_sha256=sha256,
        )
        structure_map = StructureMap(
            book_id=book_id,
            book_summary=f"《{raw_title}》（共 {page_count} 页，尚未生成导读总纲）。",
            chapters=[
                StructureChapterItem(
                    node_id=n.node_id,
                    title=n.title,
                    start_page=n.start_page,
                    end_page=n.end_page,
                )
                for n in toc_nodes
            ],
        )

        return ExtractedBook(
            manifest=manifest,
            toc=toc_doc,
            pages=pages_doc,
            structure_map=structure_map,
        )
    finally:
        doc.close()
