from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.bookpack import EvidenceTier, OcrSource


ReadingMode = Literal["guide", "close", "research"]
ReadingChoice = Literal["auto", "guide", "close", "research"]


class ReadingModel(BaseModel):
    """A reference to a configured connection. Never accept credentials or URLs here."""

    model_config = ConfigDict(extra="forbid")
    provider: Literal["gemini", "claude_cli", "codex_cli", "deepseek", "openai_compat", "ollama", "mock"]
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SelectionContext(BaseModel):
    ocr_revision: str | None = None
    doc_slot: Literal["primary", "companion"] = "primary"
    edition_id: str | None = None
    block_id: str | None = None
    segment_id: str | None = None
    page_num: int
    selected_text: str
    rects: list[list[float]] = Field(default_factory=list)


class ContextManifest(BaseModel):
    """每次问答实际拼装的上下文透明度清单。"""

    ocr_revision: str | None = None
    book_ocr: bool = False
    ocr_sources: dict[int, OcrSource] = Field(default_factory=dict)
    budget_tokens: int
    estimated_input_tokens: int
    focus_page: int
    active_edition_id: str | None = None
    parallel_edition_id: str | None = None
    parallel_edition_label: str | None = None
    parallel_low_confidence: bool = False
    reading_mode: ReadingMode | None = None
    previous_reading_mode: ReadingMode | None = None
    mode_source: Literal["question", "manual", "auto", "followup"] | None = None
    has_selection: bool
    chapter_node_id: str | None = None
    chapter_title: str | None = None
    injected_terms: list[str] = Field(default_factory=list)
    recalled_pages: list[int] = Field(default_factory=list)
    history_turns: int = 0
    layers_summary: list[str] = Field(default_factory=list)


class CitationRef(BaseModel):
    page_num: int
    edition_id: str | None = None
    edition_short_label: str | None = None
    printed_page_label: str | None = None
    verified: bool = True
    snippet: str = ""
    phrase: str | None = None
    segments: tuple[str, str] | None = None
    requested_quote: str | None = None
    bbox: list[float] | None = None
    tier: EvidenceTier = EvidenceTier.BOOK_TEXT


class ToolTraceItem(BaseModel):
    tool_id: str
    tool_name: str
    args_preview: str = ""
    output_preview: str = ""
    status: Literal["running", "done", "error"] = "done"
    duration_seconds: float | None = None


class QaMessage(BaseModel):
    ocr_revision: str | None = None
    message_id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: str
    selection: SelectionContext | None = None
    context_manifest: ContextManifest | None = None
    citations: list[CitationRef] = Field(default_factory=list)
    # Exact replay scope for new answers. Legacy messages omit this field.
    citation_pages: list[int] | None = None
    citation_edition_pages: dict[str, list[int]] | None = None
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    mode: Literal["fast", "agent"] = "fast"
    thinking_tokens: int = 0
    thinking_seconds: float | None = None
    tool_traces: list[ToolTraceItem] = Field(default_factory=list)
    usage: dict | None = None


class QaThread(BaseModel):
    thread_id: str
    title: str
    created_at: str
    updated_at: str
    messages: list[QaMessage] = Field(default_factory=list)
    native_session_id: str | None = None
    native_provider: str | None = None
    native_model: str | None = None
    mode: Literal["fast", "agent"] = "fast"


class QaStreamRequest(BaseModel):
    include_ocr: bool = False
    reviewed_only: bool = False
    ocr_revision: str | None = None
    thread_id: str | None = None
    question: str
    reading_mode: ReadingChoice = "auto"
    page_num: int = 1
    active_edition_id: str | None = None
    parallel_edition_id: str | None = None
    selection: SelectionContext | None = None
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    mode: Literal["fast", "agent"] = "fast"
    reset_native_session: bool = False
    expected_model: ReadingModel | None = None
