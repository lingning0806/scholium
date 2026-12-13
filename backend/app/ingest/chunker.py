from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.bookpack import PageData, PagesDocument, TocDocument, TocNode

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")


def estimate_tokens(text: str) -> int:
    """中西文混合 token 粗估（CJK 约 1.4 chars/token，西文约 4 chars/token）。"""
    if not text:
        return 0
    cjk = len(_CJK_CHAR_RE.findall(text))
    non_cjk = len(text) - cjk
    return max(1, int(cjk / 1.4 + non_cjk / 4.0))


@dataclass
class ChapterChunk:
    chunk_id: str
    node_id: str
    title: str
    start_page: int
    end_page: int
    text_with_markers: str
    est_tokens: int


@dataclass
class ChapterBatch:
    """导读 Map 批处理单元：把相邻短小章节自动合批，或拆分超长章。"""

    batch_id: str
    chapter_nodes: list[TocNode]
    start_page: int
    end_page: int
    text_with_markers: str
    est_tokens: int


def format_pages_with_markers(pages: list[PageData]) -> str:
    parts: list[str] = []
    for p in pages:
        body = p.text.strip()
        if not body:
            continue
        parts.append(f"[PAGE {p.page_num}]\n{body}")
    return "\n\n".join(parts)


def build_chapter_chunks(
    toc: TocDocument,
    pages_doc: PagesDocument,
    max_chunk_tokens: int = 15000,
    max_chunk_bytes: int = 130_000,
    selected_node_ids: list[str] | None = None,
) -> list[ChapterChunk]:
    """按一级目录节点切分章节；超大章自动按页边界拆分为多块，保留 [PAGE N] 标记。"""
    pages_by_num = {p.page_num: p for p in pages_doc.pages}
    top_nodes: list[TocNode] = toc.nodes or [
        TocNode(
            node_id="ch-01",
            title="全书正文",
            level=1,
            start_page=1,
            end_page=pages_doc.page_count,
        )
    ]

    chunks: list[ChapterChunk] = []
    selected = set(selected_node_ids or [])
    for node in top_nodes:
        if selected and node.node_id not in selected:
            continue
        node_pages = [
            pages_by_num[n]
            for n in range(node.start_page, min(node.end_page, pages_doc.page_count) + 1)
            if n in pages_by_num and pages_by_num[n].text.strip()
        ]
        if not node_pages:
            continue

        cur_pages: list[PageData] = []
        cur_tokens = 0
        cur_bytes = 0
        part_idx = 1

        for p in node_pages:
            p_formatted = f"[PAGE {p.page_num}]\n{p.text.strip()}"
            p_tok = estimate_tokens(p_formatted)
            p_bytes = len(p_formatted.encode("utf-8"))

            if cur_pages and (
                cur_tokens + p_tok > max_chunk_tokens
                or cur_bytes + p_bytes > max_chunk_bytes
            ):
                joined = format_pages_with_markers(cur_pages)
                chunks.append(
                    ChapterChunk(
                        chunk_id=f"{node.node_id}#part{part_idx}",
                        node_id=node.node_id,
                        title=f"{node.title}（第 {part_idx} 部分）",
                        start_page=cur_pages[0].page_num,
                        end_page=cur_pages[-1].page_num,
                        text_with_markers=joined,
                        est_tokens=estimate_tokens(joined),
                    )
                )
                part_idx += 1
                cur_pages = []
                cur_tokens = 0
                cur_bytes = 0

            cur_pages.append(p)
            cur_tokens += p_tok
            cur_bytes += p_bytes

        if cur_pages:
            joined = format_pages_with_markers(cur_pages)
            title = (
                node.title
                if part_idx == 1
                else f"{node.title}（第 {part_idx} 部分）"
            )
            chunks.append(
                ChapterChunk(
                    chunk_id=node.node_id if part_idx == 1 else f"{node.node_id}#part{part_idx}",
                    node_id=node.node_id,
                    title=title,
                    start_page=cur_pages[0].page_num,
                    end_page=cur_pages[-1].page_num,
                    text_with_markers=joined,
                    est_tokens=estimate_tokens(joined),
                )
            )
    if selected and not chunks:
        raise ValueError("所选章节没有匹配的一级目录或有效正文页")
    return chunks


def build_monograph_batches(
    toc: TocDocument,
    pages_doc: PagesDocument,
    target_batch_tokens: int = 11_000,
    max_batch_tokens: int = 15_000,
    max_batch_bytes: int = 120_000,
    max_chapters_per_batch: int = 6,
    selected_node_ids: list[str] | None = None,
) -> list[ChapterBatch]:
    """将相邻短小章节自动合并成批（超长章节自动拆批），兼顾导读速度与跨节连贯性。"""
    chunks = build_chapter_chunks(
        toc,
        pages_doc,
        max_chunk_tokens=max_batch_tokens,
        max_chunk_bytes=max_batch_bytes,
        selected_node_ids=selected_node_ids,
    )
    if not chunks:
        return []

    node_by_id: dict[str, TocNode] = {}
    for n in toc.nodes:
        node_by_id[n.node_id] = n

    batches: list[ChapterBatch] = []
    cur_nodes: list[TocNode] = []
    cur_parts: list[str] = []
    cur_tokens = 0
    cur_bytes = 0
    cur_start = 1
    cur_end = 1

    def _flush(idx: int) -> None:
        if not cur_parts:
            return
        text = "\n\n".join(cur_parts)
        batches.append(
            ChapterBatch(
                batch_id=f"batch-{idx:03d}",
                chapter_nodes=list(cur_nodes),
                start_page=cur_start,
                end_page=cur_end,
                text_with_markers=text,
                est_tokens=estimate_tokens(text),
            )
        )

    for ch in chunks:
        section_text = (
            f"=== CHAPTER [{ch.node_id}] {ch.title} (p.{ch.start_page}-{ch.end_page}) ===\n"
            f"{ch.text_with_markers}"
        )
        sec_tok = estimate_tokens(section_text)
        sec_bytes = len(section_text.encode("utf-8"))
        node_obj = node_by_id.get(
            ch.node_id,
            TocNode(
                node_id=ch.node_id,
                title=ch.title,
                level=1,
                start_page=ch.start_page,
                end_page=ch.end_page,
            ),
        )

        # 超出目标预算或单批章节上限时先结算当前批
        would_exceed = bool(cur_parts) and (
            cur_tokens + sec_tok > target_batch_tokens
            or cur_bytes + sec_bytes > max_batch_bytes
            or len(cur_nodes) >= max_chapters_per_batch
        )
        # 已被拆片的超大章（含 #part）独立成批
        is_split_part = "#part" in ch.chunk_id
        if would_exceed or (bool(cur_parts) and is_split_part):
            _flush(len(batches) + 1)
            cur_nodes = []
            cur_parts = []
            cur_tokens = 0
            cur_bytes = 0

        if not cur_parts:
            cur_start = ch.start_page
        cur_end = max(cur_end, ch.end_page) if cur_parts else ch.end_page
        if all(n.node_id != node_obj.node_id for n in cur_nodes):
            cur_nodes.append(node_obj)
        cur_parts.append(section_text)
        cur_tokens += sec_tok
        cur_bytes += sec_bytes

        if is_split_part:
            _flush(len(batches) + 1)
            batches[-1].batch_id = ch.chunk_id
            cur_nodes = []
            cur_parts = []
            cur_tokens = 0
            cur_bytes = 0

    if cur_parts:
        _flush(len(batches) + 1)

    return batches
