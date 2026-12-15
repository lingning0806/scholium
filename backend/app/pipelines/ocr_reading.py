"""Transient, single-page evidence. OCR matches never certify original wording."""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import replace

from app.citation_text import fold_text
from app.ingest.reflow import matches_reflow_selection
from app.llm.base import StreamChunk
from app.pipelines.page_ocr import PageOcr
from app.pipelines.verifier import verify_qa_citations
from app.schemas.bookpack import EvidenceTier, PageBlock, PageData, PagesDocument
from app.schemas.qa import CitationRef


def transcript(record: PageOcr, count: int) -> PagesDocument:
    blocks = [PageBlock(block_id=f"ocr-{i}", text=line.text, bbox=list(line.bbox))
              for i, line in enumerate(record.lines)]
    page = PageData(page_num=record.page_num, page_label=str(record.page_num),
                    width_pt=1, height_pt=1, blocks=blocks,
                    text="\n".join(b.text for b in blocks))
    return PagesDocument(page_count=count, pages=[page])


def selection_matches(pages: PagesDocument, text: str) -> bool:
    needle = fold_text(text)
    page = pages.pages[0]
    return bool(needle) and (needle in fold_text(page.text) or matches_reflow_selection(page, needle))


def ocr_labels(text: str) -> str:
    text = re.sub(r"\[(?:原书页码实证|原书实证(?:\s*p\.\d+)?|术语库命中|本地库原典实查)\]",
                  "【OCR 转写】", text)
    return re.sub(r"【OCR 转写】(?:\s*【OCR 转写】)+", "【OCR 转写】", text.replace("【原文】", "【OCR 转写】"))


async def ocr_stream(chunks: AsyncIterator[StreamChunk], label: str = "【OCR 转写】") -> AsyncIterator[StreamChunk]:
    """Prevent a transient 'verified' badge even when a tag spans SSE events."""
    pending = ""
    async for chunk in chunks:
        if chunk.event_type == "delta":
            text = pending + chunk.delta
            partial = re.search(r"(?:\[[^\[\]\n]{0,48}|【[^【】\n]{0,16})$", text)
            pending = partial[0] if partial and not chunk.done else ""
            # The model cannot promote an unreviewed transcript to human-reviewed.
            visible = text[:len(text)-len(pending)].replace("【人工校订】", label)
            chunk = replace(chunk, delta=ocr_labels(visible).replace("【OCR 转写】", label))
        if chunk.done and pending:
            yield StreamChunk(delta=ocr_labels(pending))
            pending = ""
        yield chunk
    if pending:
        yield StreamChunk(delta=ocr_labels(pending))


def ocr_citations(text: str, pages: PagesDocument, page: int) -> tuple[str, list[CitationRef]]:
    normalized, refs = verify_qa_citations(ocr_labels(text), pages, {page})
    for ref in refs:
        # phrase/bbox describe a match in a transcript, not a check against pixels.
        ref.verified = False
        ref.tier = EvidenceTier.OCR if ref.page_num == page else EvidenceTier.MODEL_INFERENCE
        if not ref.phrase:
            ref.bbox = None
            ref.snippet = ""
    return normalized, refs
