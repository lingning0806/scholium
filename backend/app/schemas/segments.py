"""Persistent logical segment identity and source-span mapping across editions."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SourceSpan(BaseModel):
    """Physical page / EPUB fragment belonging to a persistent logical segment."""

    page_num: int
    page_label: str = ""
    block_ids: list[str] = Field(default_factory=list)
    bbox: list[float] = Field(default_factory=list)
    text: str = ""
    char_start: int = 0
    char_end: int = 0
    reflow_block_id: str | None = None
    margin_markers: list[str] = Field(default_factory=list)
    spine_href: str | None = None


class SegmentMigration(BaseModel):
    """Identity trace recorded when rebuilding segments after reparse or OCR edits."""

    old_segment_id: str
    new_segment_ids: list[str] = Field(default_factory=list)
    reason: Literal["exact", "context", "fuzzy", "split", "merged", "dropped"]


class SegmentRecord(BaseModel):
    """Persistent logical paragraph/heading/quote unit independent of layout block_id."""

    segment_id: str
    edition_id: str
    source_revision: str
    kind: Literal["heading", "paragraph", "quote", "footnote"] = "paragraph"
    level: int = 0
    chapter_id: str | None = None
    chapter_title: str | None = None
    text: str
    normalized_hash: str
    prefix: str = ""
    suffix: str = ""
    margin_markers: list[str] = Field(default_factory=list)
    fragments: list[SourceSpan] = Field(default_factory=list)
    text_source: Literal["native", "ocr_machine", "ocr_reviewed"] = "native"
    ocr_low_confidence: bool = False
    page_role: Literal["body", "copyright", "toc", "abbreviations", "frontmatter_sparse"] = "body"
    stale: bool = False


class SegmentsDocument(BaseModel):
    """Per-edition logical segment store persisted at segments.json."""

    schema_version: str = "1.0.0"
    edition_id: str = "primary"
    source_sha256: str = ""
    source_revision: str = ""
    segment_count: int = 0
    segments: list[SegmentRecord] = Field(default_factory=list)
    migrations: list[SegmentMigration] = Field(default_factory=list)
