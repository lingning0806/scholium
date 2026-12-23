from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class EvidenceTier(str, Enum):
    """强制来源分层标签（贯穿导读、术语、引文与问答）。"""

    REVIEWED = "reviewed"
    OCR = "ocr"  # 机器转写，未与原图核对
    BOOK_TEXT = "book_text"  # [原书页码实证]
    LOCAL_LIBRARY = "local_library"  # [本地库原典实查]
    TERM_BANK = "term_bank"  # [术语库命中]
    PERSONAL_NOTE = "personal_note"  # [个人笔记]
    MODEL_INFERENCE = "model_inference"  # [外部背景/模型解释]


class ReflowOverlayInfo(BaseModel):
    """绑定在 PDF 版本上的外部精排 Markdown 覆盖层元数据。"""

    abs_path: str
    sha256: str
    filename: str = ""
    page_count: int = 0
    page_mapped: bool = False
    ignore_page_markers: bool = False
    updated_at: str


class DocSlotInfo(BaseModel):
    """单文档槽位元数据（primary、companion 与 editions 共用同构契约）。"""

    slot: str = "primary"
    source_type: Literal["pdf", "epub", "markdown"] = "pdf"
    abs_path: str
    sha256: str
    file_size_bytes: int
    language: str = "en"
    page_count: int = 0
    has_text_layer: bool = True
    textless_pages: list[int] = Field(default_factory=list)
    avg_chars_per_page: float = 0.0
    toc_source: Literal[
        "pdf_outline",
        "printed_toc",
        "heuristic",
        "markdown_headings",
        "epub_toc",
        "ocr_toc",
        "ocr_headings",
        "projected",
    ] = "pdf_outline"
    extracted_at: str
    reflow_overlay: ReflowOverlayInfo | None = None


class AlignmentMeta(BaseModel):
    """Phase 3 双栏对齐元数据预留。"""

    status: Literal["none", "ready", "stale"] = "none"
    strategy: str | None = None
    updated_at: str | None = None


class TokenUsage(BaseModel):
    input: int = 0
    output: int = 0
    total: int = 0


class OcrSource(BaseModel):
    revision: str
    quality: Literal["reviewed", "low", "machine"]
    confidence: float
    engine: str
    language: str


class PreludeState(BaseModel):
    ocr_sources: dict[int, OcrSource] = Field(default_factory=dict)
    scope: Literal["full", "partial"] = "full"
    covered_node_ids: list[str] = Field(default_factory=list)
    selected_node_ids: list[str] = Field(default_factory=list)
    completed_batches: int = 0
    total_batches: int = 0
    status: Literal["idle", "running", "paused", "ready", "error"] = "idle"
    profile_used: Literal["article", "monograph"] | None = None
    provider: str | None = None
    model: str | None = None
    generated_at: str | None = None
    error_message: str | None = None
    token_usage: TokenUsage = Field(default_factory=TokenUsage)


class EditionEntry(BaseModel):
    """挂接在主书包下的对照语言/译本/原典版本元数据。"""

    edition_id: str
    label: str
    short_label: str
    language: str = "en"
    translator: str | None = None
    year: int | None = None
    doc: DocSlotInfo
    alignment: AlignmentMeta = Field(default_factory=AlignmentMeta)
    created_at: str
    updated_at: str


class EditionSummary(BaseModel):
    """面向前端版本选择器的轻量版本摘要。"""

    edition_id: str
    is_primary: bool = False
    is_pivot: bool = False
    label: str
    short_label: str
    language: str
    source_type: Literal["pdf", "epub", "markdown"] = "pdf"
    page_count: int = 0
    translator: str | None = None
    year: int | None = None
    source_exists: bool = True
    has_text_layer: bool = True
    textless_count: int = 0
    ocr_page_count: int = 0
    segment_count: int = 0
    alignment_status: Literal["none", "ready", "stale"] = "none"
    alignment_strategy: str | None = None
    has_reflow_overlay: bool = False
    reflow_overlay_name: str | None = None


class BookManifest(BaseModel):
    """伴生包根清单 manifest.json（以 primary_doc 为权威主轴，支持多版本 editions）。"""

    schema_version: str = "1.0.0"
    book_id: str
    profile: Literal["auto", "article", "monograph"] = "auto"
    title: str
    authors: list[str] = Field(default_factory=list)
    translator: str | None = None
    year: int | None = None
    primary_doc: DocSlotInfo
    companion_doc: DocSlotInfo | None = None
    alignment: AlignmentMeta = Field(default_factory=AlignmentMeta)
    alignment_pivot_id: str = "primary"
    editions: list[EditionEntry] = Field(default_factory=list)
    prelude_state: PreludeState = Field(default_factory=PreludeState)
    created_at: str
    updated_at: str


class LibraryBookItem(BaseModel):
    """书库列表轻量展示模型。"""

    book_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    language: str
    page_count: int
    source_type: Literal["pdf", "epub", "markdown"] = "pdf"
    profile: Literal["auto", "article", "monograph"]
    prelude_status: Literal["idle", "running", "paused", "ready", "error"]
    prelude_profile_used: Literal["article", "monograph"] | None = None
    last_page: int = 1
    progress_blocked: bool = False
    source_abs_path: str
    local_copy: bool = False
    source_exists: bool = True
    has_companion: bool = False
    edition_count: int = 0
    has_text_layer: bool = True
    textless_count: int = 0
    updated_at: str


class TocNode(BaseModel):
    node_id: str
    title: str
    level: int = 1
    start_page: int
    end_page: int
    children: list[TocNode] = Field(default_factory=list)


class TocDocument(BaseModel):
    doc_slot: str = "primary"
    nodes: list[TocNode] = Field(default_factory=list)


InlineStyleKind = Literal["em", "strong", "sup", "sub", "code"]


class InlineStyleSpan(BaseModel):
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    style: InlineStyleKind


BlockKind = Literal["heading", "paragraph", "quote", "list_item", "table", "footnote", "header_footer"]
ReflowBlockKind = Literal["heading", "paragraph", "quote", "list_item", "table", "footnote"]


class PageBlock(BaseModel):
    block_id: str
    kind: BlockKind = "paragraph"
    text: str
    bbox: list[float]  # 归一化 [x0, y0, x1, y1], 0..1
    level: int | None = None
    inline_styles: list[InlineStyleSpan] | None = None
    table_rows: list[list[str]] | None = None


class ReflowBlock(BaseModel):
    block_id: str
    kind: ReflowBlockKind = "paragraph"
    text: str
    bbox: list[float]  # 归一化 [x0, y0, x1, y1], 0..1
    level: int = 0
    continued_from_prev: bool = False
    margin_markers: list[str] = Field(default_factory=list)
    source_block_ids: list[str] = Field(default_factory=list)
    segment_id: str | None = None
    fragment_index: int = 0
    fragment_count: int = 1
    inline_styles: list[InlineStyleSpan] = Field(default_factory=list)
    table_rows: list[list[str]] = Field(default_factory=list)


class InlineNoteItem(BaseModel):
    label: str
    raw_marker: str
    text: str
    source: Literal["page_footnote", "chapter_endnote", "epub_note", "markdown_note", "endnote_backref"] = "page_footnote"
    target_page: int
    block_id: str | None = None
    body_marker: str | None = None
    char_start: int | None = None
    char_end: int | None = None


class ReflowPage(BaseModel):
    page_num: int
    page_label: str
    chapter_title: str | None = None
    source: Literal["native", "ocr_reviewed", "ocr_machine", "scan_only"] = "native"
    ocr_revision: str | None = None
    page_role: Literal["body", "copyright", "toc", "abbreviations", "frontmatter_sparse"] = "body"
    blocks: list[ReflowBlock] = Field(default_factory=list)
    notes: list[InlineNoteItem] = Field(default_factory=list)
    from_overlay: bool = False


class PageData(BaseModel):
    page_num: int
    page_label: str
    width_pt: float
    height_pt: float
    chapter_node_id: str | None = None
    text: str
    blocks: list[PageBlock] = Field(default_factory=list)


PAGE_EXTRACTION_VERSION = 1


class PagesDocument(BaseModel):
    extractor_version: int | None = None
    source_sha256: str | None = None
    payload_sha256: str | None = None
    doc_slot: str = "primary"
    page_count: int
    pages: list[PageData] = Field(default_factory=list)


class StructureChapterItem(BaseModel):
    node_id: str
    title: str
    start_page: int
    end_page: int
    role_summary: str = ""


class StructureMap(BaseModel):
    """全书压缩骨架（供问答 L1 层直接注入，替代万字导读全文）。"""

    book_id: str
    book_summary: str = ""
    chapters: list[StructureChapterItem] = Field(default_factory=list)


class ReadingState(BaseModel):
    last_page: int = 1
    zoom: float = 1.15
    view_mode: Literal["prelude", "reader"] = "prelude"
    layout_mode: Literal["single", "split"] = "single"
    left_collapsed: bool = False
    right_collapsed: bool = False
    active_right_tab: Literal["qa", "marginalia", "glossary"] = "qa"
    active_thread_id: str | None = None
    updated_at: str | None = None


class StudyNote(BaseModel):
    kind: Literal["摘录", "疑问", "解释", "假说", "反例", "待核查", "译文"]
    locator: str = Field(default="", max_length=160)
    page_label: str = Field(default="", max_length=160)
    translation: str = ""
    translated_by: str = ""
    target: str = ""


class HighlightItem(BaseModel):
    study: StudyNote | None = None
    ocr_revision: str | None = None
    highlight_id: str
    doc_slot: str = "primary"
    edition_id: str | None = None
    block_id: str | None = None
    segment_id: str | None = None
    page_num: int
    text: str
    rects: list[list[float]] = Field(default_factory=list)
    note: str = ""
    color: Literal["gold", "vermilion", "slate"] = "gold"
    created_at: str
