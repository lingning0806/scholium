"""Tests for deterministic glossary alignment audit and single-segment AI translation check."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.llm.base import LLMProvider, LLMUsage
from app.main import create_app
from app.pipelines.content_refresh import expected_segments_revision
from app.pipelines.term_audit import (
    ExtraTermInput,
    TermCandidate,
    _split_zh_variants,
    audit_book_alignment,
    audit_pair_terms,
    audit_paragraph_terms,
    audit_zh_zh_terms,
    format_book_audit_markdown,
    resolve_pair_texts,
)
from app.schemas.alignment import AlignmentFile, SegmentGroupLink
from app.schemas.bookpack import BookManifest, DocSlotInfo, EditionEntry, PageData, PagesDocument, TocDocument
from app.schemas.prelude import GlossaryEntry
from app.schemas.segments import SegmentRecord, SegmentsDocument, SourceSpan
from app.storage.pack_store import PackStore, utc_now_iso


def _setup_aligned_pack(tmp_path: Path, monkeypatch) -> tuple[PackStore, str, str]:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    monkeypatch.setenv("SCHOLIUM_TERM_BANK_DIR", str(tmp_path / "no_terms"))
    get_settings.cache_clear()
    settings = get_settings()
    store = PackStore(settings)

    zh_src = tmp_path / "src_zh.pdf"
    en_src = tmp_path / "src_en.pdf"
    zh_src.write_bytes(b"%PDF-1.4 zh")
    en_src.write_bytes(b"%PDF-1.4 en")

    book_id = "kant-audit-test"
    now = utc_now_iso()
    manifest = BookManifest(
        book_id=book_id,
        title="康德测试书",
        created_at=now,
        updated_at=now,
        primary_doc=DocSlotInfo(
            slot="primary",
            source_type="pdf",
            abs_path=str(zh_src),
            filename="src_zh.pdf",
            file_size_bytes=128,
            sha256="zhsha",
            page_count=2,
            language="zh",
            has_text_layer=True,
            extracted_at=now,
        ),
        editions=[
            EditionEntry(
                edition_id="en-ed",
                label="English Edition",
                short_label="EN",
                language="en",
                created_at=now,
                updated_at=now,
                doc=DocSlotInfo(
                    slot="en-ed",
                    source_type="pdf",
                    abs_path=str(en_src),
                    filename="src_en.pdf",
                    file_size_bytes=128,
                    sha256="ensha",
                    page_count=2,
                    language="en",
                    has_text_layer=True,
                    extracted_at=now,
                ),
            )
        ],
    )
    store.save_manifest(manifest)

    p_toc = TocDocument(doc_slot="primary", nodes=[])
    t_toc = TocDocument(doc_slot="en-ed", nodes=[])
    store.save_toc(book_id, p_toc, slot="primary")
    store.save_toc(book_id, t_toc, slot="en-ed")
    store.save_pages(
        book_id,
        PagesDocument(
            doc_slot="primary",
            page_count=2,
            pages=[
                PageData(page_num=1, page_label="1", width_pt=600, height_pt=800, text="p1", blocks=[]),
                PageData(page_num=2, page_label="2", width_pt=600, height_pt=800, text="p2", blocks=[]),
            ],
        ),
        slot="primary",
    )
    store.save_pages(
        book_id,
        PagesDocument(
            doc_slot="en-ed",
            page_count=2,
            pages=[
                PageData(page_num=1, page_label="1", width_pt=600, height_pt=800, text="e1", blocks=[]),
                PageData(page_num=2, page_label="2", width_pt=600, height_pt=800, text="e2", blocks=[]),
            ],
        ),
        slot="en-ed",
    )

    p_rev = expected_segments_revision(store, book_id, "primary", manifest.primary_doc, p_toc)
    t_rev = expected_segments_revision(store, book_id, "en-ed", manifest.editions[0].doc, t_toc)

    p_segs = SegmentsDocument(
        edition_id="primary",
        source_sha256="zhsha",
        source_revision=p_rev,
        segment_count=2,
        segments=[
            SegmentRecord(
                segment_id="primary-p1-s1",
                edition_id="primary",
                source_revision=p_rev,
                kind="paragraph",
                text="先验统觉的统一性使范畴得以应用于一切感性杂多（B131）。",
                normalized_hash="h-p1",
                fragments=[SourceSpan(page_num=1, page_label="1", char_start=0, char_end=28)],
            ),
            SegmentRecord(
                segment_id="primary-p2-s1",
                edition_id="primary",
                source_revision=p_rev,
                kind="paragraph",
                text="在变化之中，实体本身持存不变，只是状态有所更替（A183）。",
                normalized_hash="h-p2",
                fragments=[SourceSpan(page_num=2, page_label="2", char_start=0, char_end=30)],
            ),
        ],
    )
    t_segs = SegmentsDocument(
        edition_id="en-ed",
        source_sha256="ensha",
        source_revision=t_rev,
        segment_count=2,
        segments=[
            SegmentRecord(
                segment_id="en-p1-s1",
                edition_id="en-ed",
                source_revision=t_rev,
                kind="paragraph",
                text="The unity of transcendental apperception allows the categories to apply to all sensible manifold (B131).",
                normalized_hash="h-e1",
                fragments=[SourceSpan(page_num=1, page_label="1", char_start=0, char_end=105)],
            ),
            SegmentRecord(
                segment_id="en-p2-s1",
                edition_id="en-ed",
                source_revision=t_rev,
                kind="paragraph",
                text="Through all alteration, appearance and substance persist in time (A183).",
                normalized_hash="h-e2",
                fragments=[SourceSpan(page_num=2, page_label="2", char_start=0, char_end=72)],
                text_source="ocr_machine",
                ocr_low_confidence=True,
            ),
        ],
    )
    store.save_segments(book_id, p_segs, "primary")
    store.save_segments(book_id, t_segs, "en-ed")
    store.save_glossary(
        book_id,
        [
            GlossaryEntry(
                id="g1",
                original_term="transcendental apperception",
                language="en",
                standard_zh="先验统觉",
                book_specific_sense="B131 统一意识原则",
            ),
            GlossaryEntry(
                id="g2",
                original_term="apperception",
                language="en",
                standard_zh="统觉",
                book_specific_sense="单用统觉",
            ),
            GlossaryEntry(
                id="g3",
                original_term="category",
                language="en",
                standard_zh="范畴",
                book_specific_sense="纯知性概念",
            ),
            GlossaryEntry(
                id="g4",
                original_term="appearance / Erscheinung",
                language="en",
                standard_zh="显象（康德现象界）",
                book_specific_sense="感性直观对象",
            ),
        ],
    )
    store.save_edition_alignment(
        book_id,
        "en-ed",
        AlignmentFile(
            pivot_edition_id="primary",
            target_edition_id="en-ed",
            pivot_revision="p-rev-1",
            target_revision="t-rev-1",
            segment_links=[
                SegmentGroupLink(
                    link_id="lnk-1",
                    pivot_segment_ids=["primary-p1-s1"],
                    edition_segment_ids=["en-p1-s1"],
                    confidence=0.92,
                    method="margin_anchor",
                ),
                SegmentGroupLink(
                    link_id="lnk-2",
                    pivot_segment_ids=["primary-p2-s1"],
                    edition_segment_ids=["en-p2-s1"],
                    confidence=0.88,
                    method="anchor_dp",
                ),
            ],
        ),
    )
    return store, book_id, "en-ed"


def test_deterministic_term_audit_rules() -> None:
    cands = [
        TermCandidate(
            original_terms=["transcendental apperception"],
            expected_zh=["先验统觉"],
            source="book_glossary",
            source_label="本书术语",
        ),
        TermCandidate(
            original_terms=["apperception"],
            expected_zh=["统觉"],
            source="book_glossary",
            source_label="本书术语",
        ),
        TermCandidate(
            original_terms=["category"],
            expected_zh=["范畴"],
            source="book_glossary",
            source_label="本书术语",
        ),
        TermCandidate(
            original_terms=["appearance"],
            expected_zh=_split_zh_variants("显象（感性对象）"),
            source="term_bank",
            source_label="术语主库",
        ),
    ]
    res = audit_paragraph_terms(
        "Transcendental apperception binds the categories of appearance together.",
        "先验统觉把现象界的范畴联结在一起。",
        cands,
    )
    # 'transcendental apperception' suppresses nested 'apperception'; 'categories' matches 'category'
    assert res.total_checked == 3
    assert res.aligned_count == 2
    assert res.mismatch_count == 1
    assert res.hits[0].status == "mismatch"
    assert res.hits[0].matched_foreign.lower() == "appearance"
    assert "显象" in res.hits[0].expected_zh


def test_resolve_pair_texts_both_directions() -> None:
    f1, z1, d1 = resolve_pair_texts("先验自我意识", "zh", "Transcendental apperception", "en")
    assert d1 == "en->zh" and "apperception" in f1 and "先验" in z1
    f2, z2, d2 = resolve_pair_texts("Transcendental apperception", "en", "先验自我意识", "zh")
    assert d2 == "en->zh" and "apperception" in f2 and "先验" in z2


def test_book_term_audit_and_endpoints(tmp_path: Path, monkeypatch) -> None:
    store, book_id, edition_id = _setup_aligned_pack(tmp_path, monkeypatch)
    app = create_app()
    client = TestClient(app, base_url="http://127.0.0.1:8420")

    # 1. Single-segment zero-AI term audit (p1 aligned: transcendental apperception + categories)
    r1 = client.post(
        f"/api/v1/books/{book_id}/term-audit",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p1-s1",
            "target_edition_id": edition_id,
        },
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["total_checked"] == 2
    assert d1["aligned_count"] == 2
    assert d1["mismatch_count"] == 0

    # 2. Reverse direction (primary=en-ed, target=primary) with extra_terms mismatch on p2
    r2 = client.post(
        f"/api/v1/books/{book_id}/term-audit",
        json={
            "source_edition_id": edition_id,
            "source_segment_id": "en-p2-s1",
            "target_edition_id": "primary",
            "extra_terms": [{"original": "substance", "preferred": "实体"}],
        },
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    # appearance -> mismatch (zh used 变化/实体, not 显象), substance -> aligned (实体)
    assert d2["mismatch_count"] == 1
    assert d2["aligned_count"] == 1
    assert d2["hits"][0]["matched_foreign"] == "appearance"

    # 3. Book-wide zero-AI audit endpoint & markdown formatter
    r_book = client.get(
        f"/api/v1/books/{book_id}/editions/{edition_id}/term-audit?only_mismatches=true"
    )
    assert r_book.status_code == 200, r_book.text
    rb = r_book.json()
    assert rb["checked_links"] == 2
    assert rb["links_with_mismatches"] == 1
    assert len(rb["items"]) == 1

    report_obj = audit_book_alignment(
        store,
        get_settings(),
        book_id,
        edition_id,
        only_mismatches=False,
        extra_terms=[ExtraTermInput(original="substance", preferred="实体")],
    )
    md = format_book_audit_markdown(report_obj)
    assert "未见标准译名「显象" in md
    assert "已对齐「实体」" in md


class _StubLLM(LLMProvider):
    provider_name = "openai_compat"

    def __init__(self, reply: str) -> None:
        self.model = "stub-qa-model"
        self.reply = reply
        self.calls = 0

    async def complete_text(self, system_prompt: str, user_prompt: str, temperature: float = 0.2):
        self.calls += 1
        return self.reply, LLMUsage(input_tokens=10, output_tokens=20)

    async def stream_chat(self, system_prompt, messages, **kwargs):
        raise NotImplementedError


def test_translation_check_cache_stub_and_error_cases(tmp_path: Path, monkeypatch) -> None:
    _, book_id, edition_id = _setup_aligned_pack(tmp_path, monkeypatch)
    app = create_app()
    client = TestClient(app, base_url="http://127.0.0.1:8420")

    # No cached check initially -> returns null cleanly
    r_empty = client.get(
        f"/api/v1/books/{book_id}/translation-check",
        params={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p1-s1",
            "target_edition_id": edition_id,
        },
    )
    assert r_empty.status_code == 200
    assert r_empty.json() is None

    # Mock provider path on p2 (has term mismatch 'appearance' -> verdict minor)
    r_mock = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p2-s1",
            "target_edition_id": edition_id,
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert r_mock.status_code == 200, r_mock.text
    dm = r_mock.json()
    assert dm["verdict"] == "minor"
    assert dm["ocr_warning"] is True
    assert dm["cached"] is False
    assert dm["issues"][0]["category"] == "术语"

    # Cached GET now returns cached=True without calling any LLM
    r_cached_get = client.get(
        f"/api/v1/books/{book_id}/translation-check",
        params={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p2-s1",
            "target_edition_id": edition_id,
        },
    )
    assert r_cached_get.status_code == 200
    assert r_cached_get.json()["cached"] is True
    assert r_cached_get.json()["check_key"] == f"primary::primary-p2-s1::{edition_id}"

    # Stub LLM returning markdown-fenced JSON with alias category normalization + cache hit + force rerun
    stub = _StubLLM(
        json.dumps(
            {
                "verdict": "minor",
                "summary": "「变化之中」漏译了 appearance（显象）。",
                "suggested_translation": "在显象与实体的一切更替之中，实体本身持存不变（A183）。",
                "issues": [
                    {
                        "category": "漏译",
                        "original_locus": "appearance and substance",
                        "current_excerpt": "变化之中，实体本身",
                        "suggested_excerpt": "显象与实体的一切更替之中",
                        "reason": "原文并列提及 appearance 与 substance，现译省略了显象一词。",
                    }
                ],
            },
            ensure_ascii=False,
        )
    )
    monkeypatch.setattr("app.pipelines.translation_check.resolve_provider", lambda *a, **kw: stub)

    r_ai_1 = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p2-s1",
            "target_edition_id": edition_id,
            "provider": "openai_compat",
            "model": "stub-qa-model",
        },
    )
    assert r_ai_1.status_code == 200, r_ai_1.text
    d_ai_1 = r_ai_1.json()
    assert stub.calls == 1
    assert d_ai_1["cached"] is False
    assert d_ai_1["issues"][0]["category"] == "漏译增译"

    # Second call hits cache -> stub.calls stays 1
    r_ai_2 = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p2-s1",
            "target_edition_id": edition_id,
            "provider": "openai_compat",
            "model": "stub-qa-model",
        },
    )
    assert r_ai_2.status_code == 200
    assert r_ai_2.json()["cached"] is True
    assert stub.calls == 1

    # force=True bypasses cache
    r_ai_3 = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p2-s1",
            "target_edition_id": edition_id,
            "provider": "openai_compat",
            "model": "stub-qa-model",
            "force": True,
        },
    )
    assert r_ai_3.status_code == 200
    assert r_ai_3.json()["cached"] is False
    assert stub.calls == 2

    # Nonexistent segment returns 422
    r_bad = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "missing-seg",
            "target_edition_id": edition_id,
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert r_bad.status_code == 422


def test_zh_zh_term_audit_and_effort_cache_isolation(tmp_path: Path, monkeypatch) -> None:
    store, book_id, edition_id = _setup_aligned_pack(tmp_path, monkeypatch)
    # 1. Deterministic zh-zh terminology comparison
    cands = [
        TermCandidate(
            original_terms=["Verstand"],
            expected_zh=["知性", "悟性"],
            source="book_glossary",
            source_label="本书术语",
        ),
        TermCandidate(
            original_terms=["Apperzeption"],
            expected_zh=["统觉"],
            source="book_glossary",
            source_label="本书术语",
        ),
    ]
    res = audit_zh_zh_terms(
        "知性的综合统一源自统觉。",
        "悟性的综合统一源自统觉。",
        cands,
    )
    assert res.mode == "zh_zh"
    assert res.total_checked == 2
    assert res.aligned_count == 1
    assert res.mismatch_count == 1
    assert res.hits[0].original_term == "Verstand"
    assert "知性" in res.hits[0].matched_foreign
    assert "悟性" in (res.hits[0].matched_zh or "")

    # 2. audit_pair_terms auto-routes zh-zh pairs
    _, _, auto_res = audit_pair_terms(
        store,
        get_settings(),
        book_id,
        "先验统觉把范畴联结起来。",
        "zh",
        "先验统觉并不使用这一词。",
        "zh",
    )
    assert auto_res.mode == "zh_zh"
    assert auto_res.total_checked >= 1

    # 3. POST /editions/{eid}/term-audit endpoint accepts body parameters
    client = TestClient(create_app(), base_url="http://127.0.0.1:8420")
    r_post = client.post(
        f"/api/v1/books/{book_id}/editions/{edition_id}/term-audit",
        json={
            "only_mismatches": False,
            "extra_terms": [{"original": "substance", "preferred": "实体"}],
        },
    )
    assert r_post.status_code == 200, r_post.text
    assert r_post.json()["aligned_count"] >= 3

    # 4. Translation-check preserves effort and isolates cache keys by effort
    captured_efforts: list[str | None] = []

    class _EffortStub(_StubLLM):
        provider_name = "claude_cli"

        async def complete_text(self, system_prompt: str, user_prompt: str, temperature: float = 0.2):
            self.calls += 1
            return json.dumps({"verdict": "ok", "summary": "ok", "suggested_translation": "", "issues": []}), LLMUsage()

    stub = _EffortStub("")

    def _fake_resolve(*args, **kwargs):
        captured_efforts.append(kwargs.get("effort_override"))
        return stub

    monkeypatch.setattr("app.pipelines.translation_check.resolve_provider", _fake_resolve)

    r_low = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p1-s1",
            "target_edition_id": edition_id,
            "provider": "claude_cli",
            "model": "sonnet",
            "effort": "low",
        },
    )
    assert r_low.status_code == 200, r_low.text
    assert r_low.json()["effort"] == "low"
    assert captured_efforts == ["low"]

    # Calling again with different effort ("high") misses cache and forwards "high"
    r_high = client.post(
        f"/api/v1/books/{book_id}/translation-check",
        json={
            "source_edition_id": "primary",
            "source_segment_id": "primary-p1-s1",
            "target_edition_id": edition_id,
            "provider": "claude_cli",
            "model": "sonnet",
            "effort": "high",
        },
    )
    assert r_high.status_code == 200, r_high.text
    assert r_high.json()["cached"] is False
    assert r_high.json()["effort"] == "high"
    assert captured_efforts == ["low", "high"]
