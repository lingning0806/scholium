"""Tests for versioned QA context assembly, multi-edition citation verification, and translation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import AsyncIterator

import pymupdf
from fastapi.testclient import TestClient

from app.config import get_settings
from app.llm.base import LLMUsage, StreamChunk
from app.main import create_app
from app.pipelines.context_assembler import ParallelContextExcerpt, assemble_qa_context
from app.pipelines.verifier import (
    EditionVerificationContext,
    normalize_and_verify_edition_anchors,
    verify_qa_citations,
)
from app.routers import qa as qa_router
from app.schemas.bookpack import (
    EvidenceTier,
    PageBlock,
    PageData,
    PagesDocument,
    StructureMap,
)


def _client(monkeypatch, data_dir: Path) -> TestClient:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    return TestClient(create_app(), base_url="http://127.0.0.1")


def _make_pdf(dest: Path, pages_lines: list[list[str]], *, title: str = "Book", chinese: bool = False) -> Path:
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page(width=595, height=842)
        y = 72
        for idx, line in enumerate(lines):
            fontsize = 16 if idx == 0 and len(line) < 40 else 11
            page.insert_text(
                (72, y),
                line,
                fontsize=fontsize,
                fontname="china-s" if chinese else "helv",
            )
            y += 52
    doc.set_metadata({"title": title, "author": "Henry E. Allison"})
    doc.save(dest)
    doc.close()
    return dest


def test_verifier_edition_anchors_printed_page_mapping_and_classical_refs():
    primary_pages = PagesDocument(
        doc_slot="primary",
        page_count=2,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=595,
                height_pt=842,
                text="先验统觉的综合统一性是一切经验可能的最高条件。",
                blocks=[
                    PageBlock(
                        block_id="p1-b1",
                        kind="paragraph",
                        text="先验统觉的综合统一性是一切经验可能的最高条件。",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                width_pt=595,
                height_pt=842,
                text="纯粹知性概念由此获得客观实在性。",
                blocks=[
                    PageBlock(
                        block_id="p2-b1",
                        kind="paragraph",
                        text="纯粹知性概念由此获得客观实在性。",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
        ],
    )
    en_pages = PagesDocument(
        doc_slot="en-ed",
        page_count=3,
        pages=[
            PageData(page_num=1, page_label="1", width_pt=595, height_pt=842, text="Front matter.", blocks=[]),
            PageData(
                page_num=2,
                page_label="244",
                width_pt=595,
                height_pt=842,
                text="Transcendental apperception grounds every objective unity of representations.",
                blocks=[
                    PageBlock(
                        block_id="e2-b1",
                        kind="paragraph",
                        text="Transcendental apperception grounds every objective unity of representations.",
                        bbox=[0.1, 0.2, 0.85, 0.3],
                    )
                ],
            ),
            PageData(
                page_num=3,
                page_label="245",
                width_pt=595,
                height_pt=842,
                text="Unauthorized page snippet that was not injected into context.",
                blocks=[
                    PageBlock(
                        block_id="e3-b1",
                        kind="paragraph",
                        text="Unauthorized page snippet that was not injected into context.",
                        bbox=[0.1, 0.2, 0.85, 0.3],
                    )
                ],
            ),
        ],
    )

    contexts = {
        "primary": EditionVerificationContext(
            edition_id="primary",
            short_label="ZH",
            pages_doc=primary_pages,
        ),
        "en-ed": EditionVerificationContext(
            edition_id="en-ed",
            short_label="EN",
            pages_doc=en_pages,
            page_label_map={"244": 2, "245": 3},
        ),
    }

    raw = (
        "中文本指出「先验统觉的综合统一性」[p.1]，对应英文 OUP 版为"
        "「Transcendental apperception grounds every objective unity」[EN p.244]。"
        "同时参见 [AA IV 393] 与 [KrV B132]。越界锚点 [EN p.9999] 应被剥离，"
        "未注入上下文的页码「Unauthorized page snippet」[EN p.245] 应标为未核实。"
    )
    pre_norm = normalize_and_verify_edition_anchors(raw, contexts)
    assert "[AA IV 393]" in pre_norm
    assert "[KrV B132]" in pre_norm
    assert "[[ed:EN:244]]" in pre_norm
    assert "[页码越界已剥离: EN p.9999]" in pre_norm

    verified_text, refs = verify_qa_citations(
        raw,
        primary_pages,
        allowed_pages={("primary", 1), ("en-ed", 2)},
        edition_contexts=contexts,
        primary_edition_id="primary",
    )
    assert "[AA IV 393]" in verified_text
    assert "[KrV B132]" in verified_text
    assert "[[p:1]]" in verified_text
    assert "[[ed:EN:244]]" in verified_text
    assert "[页码越界已剥离: EN p.9999]" in verified_text

    zh_ref = next(r for r in refs if (r.edition_id or "primary") == "primary" and r.page_num == 1)
    assert zh_ref.verified is True
    assert zh_ref.tier == EvidenceTier.BOOK_TEXT

    en_ok = next(r for r in refs if r.edition_id == "en-ed" and r.page_num == 2)
    assert en_ok.verified is True
    assert en_ok.edition_short_label == "EN"
    assert en_ok.printed_page_label == "244"
    assert en_ok.bbox == [0.1, 0.2, 0.85, 0.3]

    en_unauth = next(r for r in refs if r.edition_id == "en-ed" and r.page_num == 3)
    assert en_unauth.verified is False
    assert en_unauth.tier == EvidenceTier.MODEL_INFERENCE


def test_context_assembler_l05_budget_and_low_confidence_warning():
    pages_doc = PagesDocument(
        doc_slot="primary",
        page_count=2,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=595,
                height_pt=842,
                text="先验演绎需要证明纯粹范畴对一切经验对象都具有必然的有效性。",
                blocks=[
                    PageBlock(
                        block_id="b1",
                        kind="paragraph",
                        text="先验演绎需要证明纯粹范畴对一切经验对象都具有必然的有效性。",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                width_pt=595,
                height_pt=842,
                text="次页后续讨论概念与直观的结合方式。",
                blocks=[
                    PageBlock(
                        block_id="b2",
                        kind="paragraph",
                        text="次页后续讨论概念与直观的结合方式。",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
        ],
    )
    excerpt = ParallelContextExcerpt(
        edition_id="en-ed",
        label="OUP 2015 EN",
        short_label="EN",
        language="en",
        text="The transcendental deduction must demonstrate the objective validity of pure concepts.",
        pages=[18, 19],
        page_labels=["18", "19"],
        confidence=0.41,
        low_confidence=True,
        stale=False,
    )
    assembled = assemble_qa_context(
        book_title="康德的先验演绎",
        pages_doc=pages_doc,
        structure_map=StructureMap(book_id="bk1", book_summary="导论摘要"),
        chapter_briefs=[],
        glossary=[],
        question="这段译文里的客观有效性在英文里对应怎么表述？",
        page_num=1,
        active_edition_id="primary",
        parallel_excerpt=excerpt,
    )
    assert ("primary", 1) in assembled.allowed_edition_pages
    assert ("en-ed", 18) in assembled.allowed_edition_pages
    assert ("en-ed", 19) in assembled.allowed_edition_pages
    assert assembled.manifest.parallel_edition_id == "en-ed"
    assert assembled.manifest.parallel_low_confidence is True
    assert assembled.manifest.estimated_input_tokens <= assembled.manifest.budget_tokens
    assert "【低置信度对齐提示】" in assembled.messages[-1]["content"]
    assert "L0.5 并行版本对照原文" in assembled.messages[-1]["content"]
    assert "[EN p.N]" in assembled.system_prompt


def test_qa_stream_citation_index_roundtrip_and_versioned_translation(monkeypatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path / "data")
    zh_pdf = _make_pdf(
        tmp_path / "zh_deduction.pdf",
        [
            [
                "第一章 先验演绎",
                "康德在 B132 指出先验统觉奠定了判断中经验的综合统一性。",
                "纯粹知性概念的客观有效性仅适用于可能的经验直观对象。",
            ],
            [
                "第二章 经验的类比",
                "实体在显象的一切时间变更中始终持存不变 A183。",
            ],
        ],
        title="先验演绎中译本",
        chinese=True,
    )
    en_pdf = _make_pdf(
        tmp_path / "en_deduction.pdf",
        [
            [
                "Contents",
                "Editorial Preface page i",
            ],
            [
                "244",
                "Chapter 1 Deduction",
                "Kant B132 transcendental apperception unifies given representations objectively.",
                "Objective validity pertains strictly to possible empirical cognition.",
            ],
            [
                "245",
                "Chapter 2 Analogies",
                "Persistence of substance anchors temporal succession in A183.",
            ],
            [
                "246",
                "Chapter 2 Analogies continued",
                "Succession of appearances obeys causal rule in experience A189.",
            ],
        ],
        title="Deduction EN",
    )

    imp = client.post(
        "/api/v1/books/import",
        json={"abs_path": str(zh_pdf), "profile": "monograph", "title_override": "Deduction ZH"},
    )
    assert imp.status_code == 200, imp.text
    book_id = imp.json()["book_id"]

    att = client.post(
        f"/api/v1/books/{book_id}/editions",
        json={"path": str(en_pdf), "label": "OUP 2015 EN", "short_label": "EN", "language": "en"},
    )
    assert att.status_code == 200, att.text
    en_id = att.json()["edition"]["edition_id"]

    aligned = client.post(f"/api/v1/books/{book_id}/editions/{en_id}/align")
    assert aligned.status_code == 200, aligned.text

    # 1) Verify /segments?q=... search filter used by ReanchorPopover
    filtered_segs = client.get(
        f"/api/v1/books/{book_id}/editions/{en_id}/segments",
        params={"q": "B132"},
    )
    assert filtered_segs.status_code == 200
    assert filtered_segs.json()["segment_count"] >= 1
    assert any("B132" in s["text"] for s in filtered_segs.json()["segments"])
    en_seg_p2 = next(
        s for s in filtered_segs.json()["segments"] if any(f["page_num"] == 2 for f in s["fragments"])
    )

    # 2) Verify /translate on attached non-primary edition + segment_id
    tr_ok = client.post(
        f"/api/v1/books/{book_id}/translate",
        json={
            "page_num": 2,
            "edition_id": en_id,
            "segment_id": en_seg_p2["segment_id"],
            "text": "Kant B132 transcendental apperception unifies given representations objectively.",
            "target": "简体中文",
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert tr_ok.status_code == 200, tr_ok.text
    assert tr_ok.json()["source"] == "EN 文本层"

    tr_tampered = client.post(
        f"/api/v1/books/{book_id}/translate",
        json={
            "page_num": 2,
            "edition_id": en_id,
            "text": "Completely fabricated sentence absent from edition text.",
            "target": "简体中文",
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert tr_tampered.status_code == 409

    tr_bad_ed = client.post(
        f"/api/v1/books/{book_id}/translate",
        json={
            "page_num": 1,
            "edition_id": "invalid/../id",
            "text": "test",
            "target": "简体中文",
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert tr_bad_ed.status_code == 409

    # 3) Verify POST /qa/stream with L0.5 + CitationIndex roundtrip on GET /threads
    class _EditionMockLLM:
        provider_name = "mock"
        model = "mock-scholar"
        supports_native_harness = False

        async def stream_chat(
            self, system_prompt: str, messages: list[dict[str, str]], temperature: float = 0.2
        ) -> AsyncIterator[StreamChunk]:
            assert "L0.5 并行版本对照原文" in messages[-1]["content"]
            reply = (
                "主本提及「康德在 B132 指出先验统觉奠定了判断中经验的综合统一性」[p.1]，"
                "英文版对应写为「Kant B132 transcendental apperception unifies given representations objectively」"
                "[EN p.244]，见 [AA IV 393]。"
            )
            yield StreamChunk(delta=reply, done=False)
            yield StreamChunk(delta="", done=True, usage=LLMUsage(input_tokens=100, output_tokens=40, total_tokens=140))

    monkeypatch.setattr(qa_router, "resolve_provider", lambda *a, **kw: _EditionMockLLM())

    with client.stream(
        "POST",
        f"/api/v1/books/{book_id}/qa/stream",
        json={
            "question": "英文对照版对应怎么说的？",
            "page_num": 1,
            "active_edition_id": "primary",
            "parallel_edition_id": en_id,
            "mode": "fast",
            "provider": "mock",
            "model": "mock-scholar",
        },
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())

    assert "event: citations_verified" in body
    done_payload = None
    for line in body.splitlines():
        if line.startswith("data:") and '"message":' in line:
            done_payload = json.loads(line[5:].strip())
    assert done_payload is not None
    msg = done_payload["message"]
    en_cits = [c for c in msg["citations"] if c.get("edition_id") == en_id]
    assert en_cits and en_cits[0]["verified"] is True
    assert en_cits[0]["edition_short_label"] == "EN"
    assert en_cits[0]["printed_page_label"] == "244"

    # Re-fetch threads via CitationIndex.history to verify round-trip stability
    threads_resp = client.get(f"/api/v1/books/{book_id}/threads")
    assert threads_resp.status_code == 200
    reloaded = threads_resp.json()[0]["messages"][-1]
    reloaded_en = [c for c in reloaded["citations"] if c.get("edition_id") == en_id]
    assert reloaded_en and reloaded_en[0]["verified"] is True
    assert reloaded_en[0]["page_num"] == en_cits[0]["page_num"]
    assert "[AA IV 393]" in reloaded["content"]


def test_verifier_ocr_truthfulness_matrix():
    import pytest
    from app.pipelines.verifier import verify_qa_citations
    from app.schemas.bookpack import OcrSource

    pages_doc = PagesDocument(
        doc_slot="primary",
        page_count=2,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=400,
                height_pt=600,
                text="Authentic passage on page one.",
                blocks=[
                    PageBlock(
                        block_id="b1",
                        kind="paragraph",
                        text="Authentic passage on page one.",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                width_pt=400,
                height_pt=600,
                text="Page two text outside allowed context.",
                blocks=[
                    PageBlock(
                        block_id="b2",
                        kind="paragraph",
                        text="Page two text outside allowed context.",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
        ],
    )

    cases = [
        (None, "Authentic passage", 1, True, EvidenceTier.BOOK_TEXT),
        (None, "Fabricated quote", 1, False, EvidenceTier.MODEL_INFERENCE),
        ("machine", "Authentic passage", 1, False, EvidenceTier.OCR),
        ("reviewed", "Authentic passage", 1, False, EvidenceTier.REVIEWED),
        ("machine", "Fabricated quote", 1, False, EvidenceTier.MODEL_INFERENCE),
        ("reviewed", "Fabricated quote", 1, False, EvidenceTier.MODEL_INFERENCE),
        ("reviewed", "Page two text", 2, False, EvidenceTier.MODEL_INFERENCE),
    ]
    for kind, quote, pg, exp_verified, exp_tier in cases:
        ocr_map = (
            {
                pg: OcrSource(
                    engine="tesseract",
                    language="eng",
                    confidence=0.95,
                    revision="rev-1",
                    corrected=(kind == "reviewed"),
                    quality=kind,
                )
            }
            if kind is not None
            else {}
        )
        ctxs = {
            "ed-1": EditionVerificationContext(
                edition_id="ed-1",
                short_label="EN",
                pages_doc=pages_doc,
                ocr_sources=ocr_map,
            )
        }
        _, refs = verify_qa_citations(
            f"「{quote}」[EN p.{pg}]",
            pages_doc,
            allowed_pages={("ed-1", 1)},
            edition_contexts=ctxs,
            primary_edition_id="primary",
        )
        assert len(refs) == 1
        assert refs[0].verified is exp_verified, (kind, quote, pg, refs[0])
        assert refs[0].tier == exp_tier, (kind, quote, pg, refs[0])


def test_secondary_scan_qa_book_ocr_history_and_highlight_isolation(monkeypatch, tmp_path: Path):
    import time

    from app.pipelines import page_ocr
    from app.pipelines.ocr_archive import revise
    from app.storage.pack_store import PackStore

    client = _client(monkeypatch, tmp_path / "data")
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})
    monkeypatch.setattr(
        page_ocr,
        "recognize",
        lambda _pdf, pg, *_a: [
            page_ocr.OcrLine(
                text=f"Secondary edition OCR sentence on page {pg} B132.",
                confidence=0.94,
                bbox=(0.1, 0.1, 0.85, 0.2),
            )
        ],
    )

    zh_pdf = _make_pdf(tmp_path / "zh_pri.pdf", [["主本第一章", "主本正文。"]], chinese=True)
    src = pymupdf.open()
    out = pymupdf.open()
    for i in range(2):
        p = src.new_page(width=460, height=640)
        p.insert_text((52, 72), f"Scan {i + 1}", fontsize=14)
        pix = p.get_pixmap(dpi=72)
        op = out.new_page(width=460, height=640)
        op.insert_image(op.rect, pixmap=pix)
    src.close()
    en_scan = tmp_path / "en_scan_only.pdf"
    out.save(en_scan)
    out.close()

    bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
    eid = client.post(
        f"/api/v1/books/{bid}/editions",
        json={"path": str(en_scan), "label": "EN Scan", "short_label": "EN", "language": "en"},
    ).json()["edition"]["edition_id"]

    # Recognize both pages of secondary edition via OCR endpoint.
    rec1 = client.post(
        f"/api/v1/books/{bid}/ocr/1",
        params={"edition": eid},
        json={"engine": "tesseract", "language": "eng", "force": True},
    )
    rec1.raise_for_status()
    rev1 = rec1.json()["revision"]
    client.post(
        f"/api/v1/books/{bid}/ocr/2",
        params={"edition": eid},
        json={"engine": "tesseract", "language": "eng", "force": True},
    ).raise_for_status()

    # Delete primary original PDF so primary source check would fail if book_ocr leaked to primary!
    zh_pdf.unlink()

    class _ScanMockLLM:
        provider_name = "mock"
        model = "mock-scholar"
        supports_native_harness = False

        async def stream_chat(self, system_prompt: str, messages: list[dict[str, str]], temperature: float = 0.2):
            yield StreamChunk(
                delta="英文扫描本写作「Secondary edition OCR sentence on page 1 B132」[p.1]。",
                done=False,
            )
            yield StreamChunk(delta="", done=True, usage=LLMUsage(input_tokens=10, output_tokens=10, total_tokens=20))

    monkeypatch.setattr(qa_router, "resolve_provider", lambda *a, **kw: _ScanMockLLM())

    # 1) Single-page OCR QA on secondary edition -> history roundtrip preserves active_edition_id & OCR tier.
    with client.stream(
        "POST",
        f"/api/v1/books/{bid}/qa/stream",
        json={
            "question": "第1页说了什么？",
            "page_num": 1,
            "active_edition_id": eid,
            "ocr_revision": rev1,
            "mode": "fast",
            "provider": "mock",
            "model": "mock-scholar",
        },
    ) as resp:
        assert resp.status_code == 200, "".join(resp.iter_text())
        _ = "".join(resp.iter_text())

    # 2) Whole-book include_ocr QA on secondary edition uses secondary ocr_root without reading deleted primary PDF.
    with client.stream(
        "POST",
        f"/api/v1/books/{bid}/qa/stream",
        json={
            "question": "全书伴读如何？",
            "page_num": 1,
            "active_edition_id": eid,
            "include_ocr": True,
            "mode": "fast",
            "provider": "mock",
            "model": "mock-scholar",
        },
    ) as resp2:
        assert resp2.status_code == 200, "".join(resp2.iter_text())
        _ = "".join(resp2.iter_text())

    threads = client.get(f"/api/v1/books/{bid}/threads").json()
    assert len(threads) == 2
    for th in threads:
        msg = th["messages"][-1]
        assert msg["context_manifest"]["active_edition_id"] == eid
        assert msg["citations"]
        assert msg["citations"][0]["edition_id"] == eid
        assert msg["citations"][0]["verified"] is False
        assert msg["citations"][0]["tier"] == EvidenceTier.OCR.value

    # 3) Non-primary highlight edition_id isolation + 422 on invalid edition_id.
    hl_ok = client.post(
        f"/api/v1/books/{bid}/highlights",
        json={
            "doc_slot": "primary",
            "edition_id": eid,
            "page_num": 1,
            "text": "Secondary OCR note",
            "rects": [],
            "note": "EN Note only",
        },
    )
    assert hl_ok.status_code == 200, hl_ok.text
    assert hl_ok.json()["edition_id"] == eid
    hl_bad = client.post(
        f"/api/v1/books/{bid}/highlights",
        json={"edition_id": "../bad", "page_num": 1, "text": "x", "rects": []},
    )
    assert hl_bad.status_code == 422
    assert time


def test_translation_rejects_foreign_page_and_stale_segment_and_history_cache_delete(monkeypatch, tmp_path: Path):
    from app.pipelines import page_ocr
    from app.pipelines.ocr_archive import revise
    from app.storage.pack_store import PackStore

    client = _client(monkeypatch, tmp_path / "data")
    zh_pdf = _make_pdf(tmp_path / "zh.pdf", [["第一页", "主本第一页内容。"]], chinese=True)
    en_pdf = _make_pdf(
        tmp_path / "en.pdf",
        [
            ["244", "Unique page one sentence alpha."],
            ["245", "Unique page two sentence beta."],
        ],
    )

    bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
    en_id = client.post(
        f"/api/v1/books/{bid}/editions",
        json={"path": str(en_pdf), "label": "EN", "short_label": "EN", "language": "en"},
    ).json()["edition"]["edition_id"]
    client.post(f"/api/v1/books/{bid}/editions/{en_id}/align").raise_for_status()

    segs = client.get(f"/api/v1/books/{bid}/editions/{en_id}/segments").json()["segments"]
    p2_seg = next(s for s in segs if any(f["page_num"] == 2 for f in s["fragments"]))

    # Foreign page_num=1 combined with page 2 segment_id & text must be rejected (409).
    foreign = client.post(
        f"/api/v1/books/{bid}/translate",
        json={
            "page_num": 1,
            "edition_id": en_id,
            "segment_id": p2_seg["segment_id"],
            "text": "Unique page two sentence beta.",
            "target": "简体中文",
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert foreign.status_code == 409

    # QA history verified EN citation -> then delete EN edition -> history must NOT keep verified=True!
    class _CiteEnLLM:
        provider_name = "mock"
        model = "mock-scholar"
        supports_native_harness = False

        async def stream_chat(self, system_prompt: str, messages: list[dict[str, str]], temperature: float = 0.2):
            yield StreamChunk(
                delta="英文写作「Unique page one sentence alpha」[EN p.1]。",
                done=False,
            )
            yield StreamChunk(delta="", done=True, usage=LLMUsage(input_tokens=10, output_tokens=10, total_tokens=20))

    monkeypatch.setattr(qa_router, "resolve_provider", lambda *a, **kw: _CiteEnLLM())
    with client.stream(
        "POST",
        f"/api/v1/books/{bid}/qa/stream",
        json={
            "question": "英文怎么说的？",
            "page_num": 1,
            "active_edition_id": "primary",
            "parallel_edition_id": en_id,
            "mode": "fast",
            "provider": "mock",
            "model": "mock-scholar",
        },
    ) as resp:
        assert resp.status_code == 200
        _ = "".join(resp.iter_text())

    th1 = client.get(f"/api/v1/books/{bid}/threads").json()[0]
    assert th1["messages"][-1]["citations"][0]["verified"] is True

    client.delete(f"/api/v1/books/{bid}/editions/{en_id}").raise_for_status()
    th2 = client.get(f"/api/v1/books/{bid}/threads").json()[0]
    en_cits_after = [c for c in th2["messages"][-1]["citations"] if c.get("edition_id") == en_id]
    assert all(not c["verified"] for c in en_cits_after)

    # Stale OCR segment test: mount scan edition, OCR + build segments, revise away old text, keep stale segments.
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})
    monkeypatch.setattr(
        page_ocr,
        "recognize",
        lambda *_a: [page_ocr.OcrLine(text="Old unreviewed typo phrase.", confidence=0.92, bbox=(0.1, 0.1, 0.8, 0.2))],
    )
    src = pymupdf.open()
    out = pymupdf.open()
    p = src.new_page(width=400, height=600)
    p.insert_text((50, 70), "Scan")
    op = out.new_page(width=400, height=600)
    op.insert_image(op.rect, pixmap=p.get_pixmap(dpi=72))
    src.close()
    scan_pdf = tmp_path / "scan_stale.pdf"
    out.save(scan_pdf)
    out.close()

    sc_id = client.post(
        f"/api/v1/books/{bid}/editions",
        json={"path": str(scan_pdf), "label": "Scan Stale", "short_label": "SC", "language": "en"},
    ).json()["edition"]["edition_id"]
    r_ocr = client.post(
        f"/api/v1/books/{bid}/ocr/1",
        params={"edition": sc_id},
        json={"engine": "tesseract", "language": "eng", "force": True},
    )
    r_ocr.raise_for_status()
    client.post(f"/api/v1/books/{bid}/editions/{sc_id}/align").raise_for_status()
    stale_seg = client.get(f"/api/v1/books/{bid}/editions/{sc_id}/segments").json()["segments"][0]

    store = PackStore(get_settings())
    revise(store.ocr_root(bid, sc_id), store.resolve_edition(bid, sc_id)[1].doc.sha256, 1, r_ocr.json()["revision"], ["Corrected genuine wording."], None)

    stale_tr = client.post(
        f"/api/v1/books/{bid}/translate",
        json={
            "page_num": 1,
            "edition_id": sc_id,
            "segment_id": stale_seg["segment_id"],
            "text": "Old unreviewed typo phrase.",
            "target": "简体中文",
            "provider": "mock",
            "model": "mock-scholar",
        },
    )
    assert stale_tr.status_code == 409
