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


class SegmentGroupLink(BaseModel):
    """N:M logical-segment alignment entry between pivot and target edition."""

    link_id: str
    pivot_segment_ids: list[str] = Field(default_factory=list)
    edition_segment_ids: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    method: Literal["margin_anchor", "anchor_dp", "llm", "manual"] = "anchor_dp"
    locked: bool = False
    stale: bool = False
    pivot_revision: str = ""
    edition_revision: str = ""
    note: str = ""


class ManualAnchor(BaseModel):
    """User-pinned segment mapping anchor that locks a local alignment neighborhood."""

    anchor_id: str
    pivot_segment_ids: list[str] = Field(default_factory=list)
    edition_segment_ids: list[str] = Field(default_factory=list)
    created_at: str
    pivot_revision: str = ""
    edition_revision: str = ""


class AlignmentFile(BaseModel):
    """双栏/多版本对齐持久化表（兼容旧 Phase 3 占位字段，并扩展 N:M 逻辑段对照）。"""

    schema_version: str = "1.0.0"
    pivot_edition_id: str = "primary"
    target_edition_id: str = ""
    pivot_revision: str = ""
    target_revision: str = ""
    page_label_map: dict[str, int] = Field(default_factory=dict)
    chapter_map: list[ChapterAlignment] = Field(default_factory=list)
    page_anchors: list[PageAnchor] = Field(default_factory=list)
    block_links: list[BlockLink] = Field(default_factory=list)
    segment_links: list[SegmentGroupLink] = Field(default_factory=list)
    manual_anchors: list[ManualAnchor] = Field(default_factory=list)
