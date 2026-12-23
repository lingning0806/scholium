"""Tests for paragraph-anchored scholia notes, IME/flush backend contracts, and personal note QA injection."""
from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.pipelines.context_assembler import _select_personal_notes, assemble_qa_context
from app.pipelines.reading_modes import source_rules
from app.schemas.bookpack import (
    EvidenceTier,
    HighlightItem,
    PageBlock,
    PageData,
    PagesDocument,
    StructureMap,
    StudyNote,
)
from app.schemas.qa import SelectionContext


def _client(monkeypatch, data_dir: Path) -> TestClient:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    return TestClient(create_app(), base_url="http://127.0.0.1")


def _make_pdf(dest: Path, pages_lines: list[list[str]], *, title: str = "Scholia Book") -> Path:
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page(width=595, height=842)
        y = 72
        for idx, line in enumerate(lines):
            fontsize = 15 if idx == 0 else 11
            page.insert_text((72, y), line, fontsize=fontsize, fontname="helv")
            y += 40
    doc.set_metadata({"title": title, "author": "Test Author"})
    doc.save(dest)
    doc.close()
    return dest


def test_evidence_tier_and_highlight_backwards_compatibility():
    assert EvidenceTier.PERSONAL_NOTE.value == "personal_note"

    legacy = HighlightItem(
        highlight_id="hl-legacy",
        page_num=2,
        text="Pure reason",
        note="Old note without anchor",
        created_at="2026-01-01T00:00:00+00:00",
    )
    assert legacy.block_id is None
    assert legacy.segment_id is None

    anchored = HighlightItem(
        highlight_id="hl-new",
        page_num=2,
        text="",
        block_id="p2-b3",
        segment_id="seg-0002-0003",
        note="整段夹批测试",
        created_at="2026-01-02T00:00:00+00:00",
    )
    assert anchored.block_id == "p2-b3"
    assert anchored.segment_id == "seg-0002-0003"


def test_source_rules_personal_notes_isolation():
    without = source_rules(terms=False, library=False)
    assert "[个人笔记]" not in without

    with_notes = source_rules(terms=False, library=False, personal_notes=True)
    assert "[个人笔记]" in with_notes
    assert "[原书页码实证]" in with_notes


def test_select_personal_notes_priority_budget_and_redaction():
    sel = SelectionContext(
        page_num=5,
        block_id="p5-b2",
        segment_id="seg-5-2",
        selected_text="synthetic unity of apperception",
        rects=[[0.1, 0.2, 0.8, 0.3]],
    )
    highlights = [
        # Tier 0: same-page plain highlight
        HighlightItem(
            highlight_id="hl-t0-a",
            page_num=5,
            text="unrelated same page highlight alpha",
            note="",
            created_at="2026-01-01T00:00:01+00:00",
        ),
        HighlightItem(
            highlight_id="hl-t0-b",
            page_num=5,
            text="unrelated same page highlight beta",
            note="",
            created_at="2026-01-01T00:00:02+00:00",
        ),
        HighlightItem(
            highlight_id="hl-t0-c",
            page_num=5,
            text="unrelated same page highlight gamma",
            note="",
            created_at="2026-01-01T00:00:03+00:00",
        ),
        # Tier 1: adjacent-page written note
        HighlightItem(
            highlight_id="hl-t1",
            page_num=6,
            text="next page concept",
            note="T1邻页文字笔记",
            created_at="2026-01-01T00:00:04+00:00",
        ),
        # Tier 2: overlapping plain highlight
        HighlightItem(
            highlight_id="hl-t2",
            page_num=5,
            text="unity of apperception",
            note="",
            rects=[[0.15, 0.22, 0.5, 0.28]],
            created_at="2026-01-01T00:00:05+00:00",
        ),
        # Tier 3: same-page non-overlapping written note
        HighlightItem(
            highlight_id="hl-t3",
            page_num=5,
            text="another paragraph",
            note="T3同页文字笔记 /Users/alice/secret/notes.md",
            study=StudyNote(kind="疑问", locator="B132"),
            created_at="2026-01-01T00:00:06+00:00",
        ),
        # Tier 4: overlapping written note (segment match)
        HighlightItem(
            highlight_id="hl-t4",
            page_num=5,
            text="synthetic unity",
            block_id="p5-b2",
            segment_id="seg-5-2",
            note="T4选区重叠文字笔记",
            study=StudyNote(kind="假说", locator="B131"),
            created_at="2026-01-01T00:00:07+00:00",
        ),
        # Far page note should not be included
        HighlightItem(
            highlight_id="hl-far",
            page_num=20,
            text="distant text",
            note="FAR远页笔记",
            created_at="2026-01-01T00:00:08+00:00",
        ),
        # Adjacent page plain highlight should not be included
        HighlightItem(
            highlight_id="hl-adj-hl",
            page_num=4,
            text="adjacent plain highlight",
            note="",
            created_at="2026-01-01T00:00:09+00:00",
        ),
    ]

    text, written_count, hl_count = _select_personal_notes(highlights, 5, sel, max_tokens=450)
    assert written_count == 3
    assert hl_count == 3  # 1 overlapping highlight + at most 2 same-page highlights
    assert "FAR远页笔记" not in text
    assert "adjacent plain highlight" not in text
    assert "/Users/alice" not in text
    assert "〔本地路径已省略〕" in text

    pos_t4 = text.index("T4选区重叠文字笔记")
    pos_t3 = text.index("T3同页文字笔记")
    pos_t2 = text.index("unity of apperception")
    pos_t1 = text.index("T1邻页文字笔记")
    pos_t0 = text.index("unrelated same page highlight gamma")
    assert pos_t4 < pos_t3 < pos_t2 < pos_t1 < pos_t0
    assert "unrelated same page highlight alpha" not in text  # capped at 2 same-page plain highlights

    # Tight budget: written notes must never be evicted by plain highlights
    tight_text, tight_written, tight_hl = _select_personal_notes(
        [
            HighlightItem(
                highlight_id="hl-plain-huge",
                page_num=5,
                text="very important " * 20,
                note="",
                created_at="2026-01-02T00:00:00+00:00",
            ),
            HighlightItem(
                highlight_id="hl-written",
                page_num=5,
                text="apperception",
                note="核心文字批注绝不能被挤掉",
                created_at="2026-01-01T00:00:00+00:00",
            ),
        ],
        5,
        None,
        max_tokens=40,
    )
    assert tight_written == 1
    assert tight_hl == 0
    assert "核心文字批注绝不能被挤掉" in tight_text


def test_assemble_qa_context_includes_personal_notes_in_native_and_ocr_modes():
    pages_doc = PagesDocument(
        doc_slot="primary",
        page_count=2,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=595,
                height_pt=842,
                text="Understanding judges by means of concepts.",
                blocks=[
                    PageBlock(
                        block_id="p1-b1",
                        kind="paragraph",
                        text="Understanding judges by means of concepts.",
                        bbox=[0.1, 0.1, 0.9, 0.2],
                    )
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                width_pt=595,
                height_pt=842,
                text="Concepts relate mediately to objects.",
                blocks=[],
            ),
        ],
    )
    hl = HighlightItem(
        highlight_id="hl-1",
        page_num=1,
        block_id="p1-b1",
        text="Understanding judges",
        note="这里是否预设了判断力？",
        created_at="2026-01-01T00:00:00+00:00",
    )

    native_ctx = assemble_qa_context(
        book_title="Demo",
        pages_doc=pages_doc,
        structure_map=StructureMap(book_id="b1"),
        chapter_briefs=[],
        glossary=[],
        question="怎么理解这句话？",
        page_num=1,
        highlights=[hl],
    )
    assert "[个人笔记]" in native_ctx.system_prompt
    assert "这里是否预设了判断力？" in native_ctx.messages[-1]["content"]
    assert any("L0.2 个人笔记" in s for s in native_ctx.manifest.layers_summary)

    ocr_ctx = assemble_qa_context(
        book_title="Demo",
        pages_doc=pages_doc,
        structure_map=StructureMap(book_id="b1"),
        chapter_briefs=[],
        glossary=[],
        question="怎么理解这句话？",
        page_num=1,
        ocr_revision="rev-1",
        highlights=[hl],
    )
    assert "[个人笔记]" in ocr_ctx.system_prompt
    assert "这里是否预设了判断力？" in ocr_ctx.messages[-1]["content"]
    assert any("L0.2 个人笔记" in s for s in ocr_ctx.manifest.layers_summary)


def test_api_scholia_anchor_edition_isolation_and_qa_stream(monkeypatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path / "data")
    p_pdf = _make_pdf(
        tmp_path / "primary.pdf",
        [["Chapter 1", "Knowledge begins with experience but does not arise from it."]],
        title="Primary Book",
    )
    en_pdf = _make_pdf(
        tmp_path / "edition_en.pdf",
        [["Chapter 1 EN", "Experience provides raw impressions to cognition."]],
        title="EN Edition",
    )
    imp = client.post(
        "/api/v1/books/import",
        json={"abs_path": str(p_pdf), "profile": "article"},
    )
    assert imp.status_code == 200
    bid = imp.json()["book_id"]

    # Attach secondary edition (use distinct short_label from primary EN)
    ed = client.post(
        f"/api/v1/books/{bid}/editions",
        json={"path": str(en_pdf), "label": "Alt EN", "short_label": "ALT", "language": "en"},
    )
    assert ed.status_code == 200, ed.text
    en_id = ed.json()["edition"]["edition_id"]

    # Create paragraph-level scholium on primary (text="")
    scholium = client.post(
        f"/api/v1/books/{bid}/highlights",
        json={
            "doc_slot": "primary",
            "page_num": 1,
            "block_id": "p1-b1",
            "segment_id": "seg-1-1",
            "text": "",
            "rects": [],
            "note": "主版本段下夹批：先验前提需核对。",
            "color": "gold",
            "study": {"kind": "疑问", "locator": "B1"},
        },
    )
    assert scholium.status_code == 200
    sh = scholium.json()
    assert sh["block_id"] == "p1-b1"
    assert sh["segment_id"] == "seg-1-1"

    # Empty note edit for paragraph-level scholium (text=="") must return 422
    bad_patch = client.patch(
        f"/api/v1/books/{bid}/highlights/{sh['highlight_id']}",
        json={"previous": sh["note"], "note": "   "},
    )
    assert bad_patch.status_code == 422

    # Create note on EN edition (must NOT leak into primary QA)
    en_note = client.post(
        f"/api/v1/books/{bid}/highlights",
        json={
            "doc_slot": "primary",
            "edition_id": en_id,
            "page_num": 1,
            "text": "raw impressions",
            "rects": [],
            "note": "EN_ONLY_PRIVATE_NOTE",
        },
    )
    assert en_note.status_code == 200

    # Capture context passed to mock QA stream via monkeypatch
    captured_payloads: list[dict] = []
    from app.routers import qa as qa_router

    orig_assemble = qa_router.assemble_qa_context

    def spy_assemble(*args, **kwargs):
        ctx = orig_assemble(*args, **kwargs)
        captured_payloads.append(
            {
                "edition": kwargs.get("active_edition_id"),
                "highlights": [h.note for h in (kwargs.get("highlights") or [])],
                "layers": list(ctx.manifest.layers_summary),
            }
        )
        return ctx

    monkeypatch.setattr(qa_router, "assemble_qa_context", spy_assemble)

    resp = client.post(
        f"/api/v1/books/{bid}/qa/stream",
        json={"question": "这一段在说什么？", "page_num": 1},
    )
    assert resp.status_code == 200
    manifest_event = None
    for block in resp.text.split("\n\n"):
        if block.startswith("event: context_manifest"):
            data_line = next(l for l in block.splitlines() if l.startswith("data: "))
            manifest_event = json.loads(data_line[6:])
            break
    assert manifest_event is not None
    layers = manifest_event["manifest"]["layers_summary"]
    assert any("L0.2 个人笔记" in s for s in layers)
    assert captured_payloads
    assert "主版本段下夹批：先验前提需核对。" in captured_payloads[0]["highlights"]
    assert "EN_ONLY_PRIVATE_NOTE" not in captured_payloads[0]["highlights"]
