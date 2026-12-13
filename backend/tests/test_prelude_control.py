import asyncio
import threading

import pymupdf
import pytest
from test_page_ocr import local
from test_file_import import send

from app.config import get_settings
from app.llm.mock_provider import MockLLMProvider
from app.storage.pack_store import PackStore


def book(client, count=8):
    with pymupdf.open() as pdf:
        for i in range(count):
            pdf.new_page().insert_text((50, 110), f"Evidence chapter {i} and reasoning.")
        pdf.set_toc([[1, f"Chapter {i}", i+1] for i in range(count)])
        bid = send(client, pdf.tobytes()).raise_for_status().json()["book_id"]
    store = PackStore(get_settings())
    return store, bid, "/api/v1/books/" + bid + "/prelude", [n.node_id for n in store.get_toc(bid).nodes]


@pytest.mark.parametrize("immediate", [True, False])
def test_pause_resume(local, monkeypatch, immediate):
    store, bid, base, ids = book(local, 14)
    original = MockLLMProvider.complete_json
    waiting, release = threading.Event(), threading.Event()
    calls = []

    async def slow(self, system, user, schema):
        if schema.__name__ == "ChapterBatchBriefOutput":
            calls.append(user)
            if len(calls) == 2:
                waiting.set()
                while not release.is_set():
                    await asyncio.sleep(.01)
        return await original(self, system, user, schema)

    monkeypatch.setattr(MockLLMProvider, "complete_json", slow)
    local.post(base+"/generate", json={"chapter_node_ids": ids[:-1]}).raise_for_status()
    try:
        assert waiting.wait(4)
        local.post(base+"/pause", json={"immediate": immediate}).raise_for_status()
    finally:
        release.set()
    events = local.get(base+"/stream").text
    assert '"paused"' in events and '"error"' not in events
    assert immediate or '"pausing"' in events
    state = store.get_manifest(bid).prelude_state
    assert state.status == "paused" and state.total_batches == 3
    assert state.completed_batches == (1 if immediate else 2)
    assert state.covered_node_ids == ids[:state.completed_batches*6]
    assert len(store.get_chapter_briefs(bid)) == len(state.covered_node_ids)
    local.post(base+"/generate", json={"chapter_node_ids": state.selected_node_ids}).raise_for_status()
    assert '"done"' in local.get(base+"/stream").text
    assert len(calls) == (4 if immediate else 3)
    assert local.get(base).json()["covered_node_ids"] == ids[:-1]


def test_selection_and_restart(local, monkeypatch):
    store, bid, base, ids = book(local)
    manifest = store.get_manifest(bid)
    manifest.prelude_state.status = "running"
    store.save_manifest(manifest)
    assert local.get(base).json()["status"] == "paused"
    assert local.get("/api/v1/books").json()[0]["prelude_status"] == "paused"
    assert '"paused"' in local.get(base+"/stream").text
    assert local.post(base+"/generate", json={"chapter_node_ids":["missing"]}).status_code == 422
    original = MockLLMProvider.complete_json
    prompts = []

    async def capture(self, system, user, schema):
        if schema.__name__ == "ReduceGlobalOutput":
            prompts.append(system + user)
        return await original(self, system, user, schema)

    monkeypatch.setattr(MockLLMProvider, "complete_json", capture)
    for selected in ([ids[3], ids[1]], [ids[2]]):
        local.post(base+"/generate", json={"chapter_node_ids":selected, "force":True}).raise_for_status()
        assert '"done"' in local.get(base+"/stream").text
        result = local.get(base).json()
        assert result["scope"] == "partial"
        assert "严禁推测" in prompts[-1] and "Evidence chapter 0" not in prompts[-1]
    assert result["covered_node_ids"] == ids[1:4]
    assert [b["node_id"] for b in result["chapter_briefs"]] == ids[1:4]


def test_split_resume_uses_part_checkpoint(local, monkeypatch):
    from app.pipelines import prelude_pipeline as pipeline
    from app.schemas.bookpack import TocDocument, TocNode
    store, bid, base, _ = book(local, 3)
    store.save_toc(bid, TocDocument(nodes=[
        TocNode(node_id="long", title="Long", start_page=1, end_page=3)
    ]))
    original_batches = pipeline.build_monograph_batches
    monkeypatch.setattr(pipeline, "build_monograph_batches",
                        lambda *a, **kw: original_batches(*a, max_batch_tokens=2, **kw))
    original = MockLLMProvider.complete_json
    calls = []
    waiting = threading.Event()

    async def partial(self, system, user, schema):
        if schema.__name__ == "ChapterBatchBriefOutput":
            calls.append(user)
            if len(calls) == 2:
                waiting.set()
                await asyncio.sleep(10)
        return await original(self, system, user, schema)

    monkeypatch.setattr(MockLLMProvider, "complete_json", partial)
    local.post(base+"/generate", json={"profile":"monograph"}).raise_for_status()
    assert waiting.wait(3)
    local.post(base+"/pause", json={"immediate":True}).raise_for_status()
    assert store.get_manifest(bid).prelude_state.covered_node_ids == []
    local.post(base+"/generate", json={}).raise_for_status()
    assert '"done"' in local.get(base+"/stream").text
    assert len(calls) == 4
    card, = store.get_chapter_briefs(bid)
    assert (card.start_page, card.end_page) == (1, 3)


def test_guide_prompt_uses_readable_markdown():
    from app.pipelines.reading_modes import guide_instruction, qa_instruction

    qa = qa_instruction("close", None)
    assert "去掉标题、清单" in qa
    for stage in ("article", "chapter", "reduce"):
        prompt = guide_instruction(stage)
        assert "去掉标题、清单" not in prompt
        assert "分段" in prompt
        assert "120-" in prompt


def test_merge_chunk_drafts_preserves_paragraph_breaks():
    from app.pipelines.prelude_pipeline import ChapterBriefDraft, _merge_chunk_drafts
    from app.schemas.bookpack import TocDocument, TocNode

    toc = TocDocument(nodes=[TocNode(node_id="ch-01", title="第一章", start_page=1, end_page=20)])
    briefs = _merge_chunk_drafts(
        {
            "ch-01": [
                ChapterBriefDraft(node_id="ch-01", title="第一章", start_page=1, end_page=10, core_thesis="前半核心转折。"),
                ChapterBriefDraft(node_id="ch-01", title="第一章", start_page=11, end_page=20, core_thesis="后半回应论证。"),
            ]
        },
        toc,
    )
    assert briefs[0].core_thesis == "前半核心转折。\n\n后半回应论证。"
