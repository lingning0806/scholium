from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ChapterAlignment(BaseModel):
    primary_node_id: str
    companion_node_id: str
    confidence: float = 1.0


class CompanionLocator(BaseModel):
    type: Literal["pdf_page", "md_comment", "md_heading"]
    page_num: int | None = None
    anchor: str | None = None
    line: int | None = None


class PageAnchor(BaseModel):
    primary_page: int
    companion_locator: CompanionLocator


class BlockLink(BaseModel):
    primary_block_id: str
    companion_block_id: str
    score: float = 1.0


class AlignmentFile(BaseModel):
    """Phase 3 双栏同步对照对齐表预留结构。"""

    schema_version: str = "1.0.0"
    chapter_map: list[ChapterAlignment] = Field(default_factory=list)
    page_anchors: list[PageAnchor] = Field(default_factory=list)
    block_links: list[BlockLink] = Field(default_factory=list)
