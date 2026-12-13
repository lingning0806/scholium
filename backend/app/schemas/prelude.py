from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.bookpack import EvidenceTier, OcrSource
from app.schemas.qa import CitationRef


def coerce_evidence_tier(raw: Any) -> str:
    """兼容模型直接输出中文来源标签或英文枚举值。"""
    if isinstance(raw, EvidenceTier):
        return raw.value
    s = str(raw or "").strip().lower()
    if s in {"ocr", "reviewed", "book_text", "local_library", "term_bank", "model_inference"}:
        return s
    if "术语" in s or "term" in s:
        return EvidenceTier.TERM_BANK.value
    if "本地" in s or "批判版" in s or "原典" in s or "local" in s:
        return EvidenceTier.LOCAL_LIBRARY.value
    if "外部" in s or "解释" in s or "model" in s or "infer" in s:
        return EvidenceTier.MODEL_INFERENCE.value
    return EvidenceTier.BOOK_TEXT.value


class ChapterBrief(BaseModel):
    """逐章微导读卡（左栏实时联动 + 问答 L2 局部注入）。"""

    node_id: str
    title: str
    start_page: int
    end_page: int
    core_thesis: str
    argument_steps: list[str] = Field(default_factory=list)
    polemical_targets: list[str] = Field(default_factory=list)
    key_terms: list[str] = Field(default_factory=list)
    key_pages: list[int] = Field(default_factory=list)
    evidence_tier: EvidenceTier = EvidenceTier.BOOK_TEXT


class GlossaryEntry(BaseModel):
    """本书专属核心术语表词条。"""

    id: str = ""
    original_term: str
    language: str = "de"
    standard_zh: str
    book_specific_sense: str
    first_page: int = 1
    key_pages: list[int] = Field(default_factory=list)
    evidence_tier: EvidenceTier = EvidenceTier.BOOK_TEXT
    term_bank_match: dict | None = None  # 命中 术语与人名/ 主库后填充

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "evidence_tier" in out:
            out["evidence_tier"] = coerce_evidence_tier(out["evidence_tier"])
        if not out.get("first_page") and out.get("key_pages"):
            out["first_page"] = int(out["key_pages"][0])
        return out


class CitationEntry(BaseModel):
    """全书高频原典引文索引。"""

    id: str = ""
    raw_ref: str
    normalized_key: str = ""
    author: str = ""
    work: str = ""
    mentioned_pages: list[int] = Field(default_factory=list)
    # PDF 物理页码 -> 该页首个命中块的归一化坐标
    page_bboxes: dict[int, list[float]] = Field(default_factory=dict)
    page_segments: dict[int, tuple[str, str]] = Field(default_factory=dict)
    local_status: Literal["unverified_phase1", "matched_local", "missing_local"] = (
        "unverified_phase1"
    )
    local_locator: dict | None = None  # 命中 00_检索数据/ 后填充
    evidence_tier: EvidenceTier = EvidenceTier.BOOK_TEXT

    @model_validator(mode="before")
    @classmethod
    def _normalize_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("normalized_key") and out.get("raw_ref"):
            out["normalized_key"] = str(out["raw_ref"])
        if "evidence_tier" in out:
            out["evidence_tier"] = coerce_evidence_tier(out["evidence_tier"])
        return out


class PreludeBundle(BaseModel):
    """前置导读完整聚合响应。"""

    book_id: str
    scope: Literal["full", "partial"] = "full"
    covered_node_ids: list[str] = Field(default_factory=list)
    selected_node_ids: list[str] = Field(default_factory=list)
    completed_batches: int = 0
    total_batches: int = 0
    status: Literal["idle", "running", "paused", "ready", "error"]
    profile_used: Literal["article", "monograph"] | None = None
    reading_map_md: str = ""
    context_memo_md: str = ""
    chapter_briefs: list[ChapterBrief] = Field(default_factory=list)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    citations: list[CitationEntry] = Field(default_factory=list)
    ocr_sources: dict[int, OcrSource] = Field(default_factory=dict)
    stale_ocr: list[int] = Field(default_factory=list)
    inline_citations: list[CitationRef] = Field(default_factory=list)
