from __future__ import annotations

import json
from typing import AsyncIterator

import httpx
import pytest
from pydantic import BaseModel

from app.ingest.chunker import ChapterBatch
from app.llm.base import JsonOutputTruncatedError, LLMProvider, LLMUsage, StreamChunk
from app.llm.openai_compat import OpenAICompatProvider
from app.pipelines.prelude_pipeline import (
    ArticleFullOutput,
    ChapterBatchBriefOutput,
    ChapterBriefDraft,
    ReduceGlobalOutput,
    ReduceIndexOutput,
    ReduceNarrativeOutput,
    _reduce_global,
    _run_article_pipeline,
    _run_map_batch,
)
from app.schemas.bookpack import PageData, PagesDocument, TocDocument, TocNode


class _SampleOutput(BaseModel):
    title: str
    items: list[str]


class _ScriptedProvider(LLMProvider):
    provider_name = "scripted"

    def __init__(self, responses: list[tuple[str, LLMUsage]]):
        super().__init__(model="scripted-model")
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def stream_chat(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        _ = (system_prompt, temperature)
        self.prompts.append(messages[-1]["content"])
        text, usage = self.responses.pop(0)
        yield StreamChunk(delta=text, done=False)
        yield StreamChunk(delta="", done=True, usage=usage)


async def test_openai_compat_sets_deepseek_max_tokens_and_finish_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_payload: dict[str, object] = {}

    class _FakeStreamResponse:
        status_code = 200
        is_success = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            events = [
                {"choices": [{"delta": {"content": '{"title":"x",'}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": '"items":["a"]}'}, "finish_reason": "length"}]},
                {"usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}},
            ]
            for evt in events:
                yield "data: " + json.dumps(evt)
            yield "data: [DONE]"

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str, headers: dict, json: dict):
            captured_payload.update(json)
            return _FakeStreamResponse()

    import app.llm.openai_compat as oc

    monkeypatch.setattr(oc.httpx, "AsyncClient", _FakeAsyncClient)

    provider = OpenAICompatProvider(
        provider_name="deepseek",
        model="deepseek-chat",
        api_key="sk-test",
        base_url="https://api.deepseek.com/v1",
    )
    chunks: list[StreamChunk] = []
    async for ch in provider.stream_chat("sys", [{"role": "user", "content": "hi"}]):
        chunks.append(ch)

    assert captured_payload["max_tokens"] == 8192
    assert chunks[-1].done is True
    assert chunks[-1].usage.finish_reason == "length"
    assert chunks[-1].usage.output_tokens == 20


async def test_complete_json_retries_once_on_truncation() -> None:
    truncated = '{"title": "Hegel", "items": ["first"'
    valid = '{"title": "Hegel", "items": ["first", "second"]}'
    provider = _ScriptedProvider(
        [
            (truncated, LLMUsage(input_tokens=100, output_tokens=4096, total_tokens=4196, finish_reason="length")),
            (valid, LLMUsage(input_tokens=120, output_tokens=500, total_tokens=620, finish_reason="stop")),
        ]
    )

    result, usage = await provider.complete_json("sys", "generate json", _SampleOutput)
    assert result.title == "Hegel"
    assert result.items == ["first", "second"]
    assert len(provider.prompts) == 2
    assert "长度纠偏重试" in provider.prompts[1]
    assert usage.input_tokens == 220
    assert usage.output_tokens == 4596
    assert usage.total_tokens == 4816
    assert usage.finish_reason == "stop"


async def test_complete_json_raises_friendly_error_after_double_truncation() -> None:
    truncated = '{\n  "book_summary": "test",\n  "citations": [\n    {"source": "x"'
    provider = _ScriptedProvider(
        [
            (truncated, LLMUsage(input_tokens=50, output_tokens=4096, total_tokens=4146, finish_reason="length")),
            (truncated, LLMUsage(input_tokens=60, output_tokens=4096, total_tokens=4156, finish_reason="length")),
        ]
    )

    with pytest.raises(JsonOutputTruncatedError) as exc_info:
        await provider.complete_json("sys", "generate json", _SampleOutput)
    assert "超出单次长度上限" in str(exc_info.value)
    assert "pydantic.dev" not in str(exc_info.value)


async def test_reduce_global_falls_back_to_split_calls_on_truncation() -> None:
    class _SplitFallbackProvider(LLMProvider):
        provider_name = "split-mock"

        def __init__(self):
            super().__init__(model="deepseek-chat")
            self.calls: list[str] = []

        async def stream_chat(self, system_prompt, messages, temperature=0.2):
            _ = (system_prompt, messages, temperature)
            raise AssertionError("not used")
            yield  # pragma: no cover

        async def complete_json(self, system_prompt, user_prompt, schema_cls, temperature=0.1, max_tokens=None, retry_on_truncation=True):
            _ = (system_prompt, user_prompt, temperature, max_tokens, retry_on_truncation)
            self.calls.append(schema_cls.__name__)
            if schema_cls is ReduceGlobalOutput:
                raise JsonOutputTruncatedError("truncated")
            if schema_cls is ReduceNarrativeOutput:
                return (
                    ReduceNarrativeOutput(
                        book_summary="总纲",
                        reading_map_md="## 通读脉络\n内容 [[p:1]]",
                        context_memo_md="## 语境\n内容 [[p:2]]",
                    ),
                    LLMUsage(input_tokens=100, output_tokens=600, total_tokens=700),
                )
            if schema_cls is ReduceIndexOutput:
                return (
                    ReduceIndexOutput(glossary=[], citations=[]),
                    LLMUsage(input_tokens=100, output_tokens=300, total_tokens=400),
                )
            raise AssertionError(f"unexpected schema {schema_cls}")

    events: list[str] = []

    async def emit(stage: str, message: str, progress: float, completed: int, total: int) -> None:
        _ = (stage, progress, completed, total)
        events.append(message)

    provider = _SplitFallbackProvider()
    reduced, usage = await _reduce_global(provider, "sys", "user", "ctx", False, emit, 3)

    assert provider.calls == ["ReduceGlobalOutput", "ReduceNarrativeOutput", "ReduceIndexOutput"]
    assert reduced.book_summary == "总纲"
    assert "[[p:1]]" in reduced.reading_map_md
    assert "[[p:2]]" in reduced.context_memo_md
    assert usage.output_tokens == 900
    assert any("分步生成" in msg for msg in events)


async def test_complete_json_recognizes_max_tokens_finish_reason() -> None:
    from app.llm.base import _is_json_truncation_error

    assert _is_json_truncation_error(ValueError("unexpected"), "max_tokens") is True
    assert _is_json_truncation_error(ValueError("unexpected"), "MAX_TOKENS") is True
    provider = _ScriptedProvider(
        [
            ('{"title": "Cut", "items": ["a"', LLMUsage(input_tokens=10, output_tokens=4096, total_tokens=4106, finish_reason="max_tokens")),
            ('{"title": "Full", "items": ["ok"]}', LLMUsage(input_tokens=12, output_tokens=200, total_tokens=212, finish_reason="stop")),
        ]
    )
    result, usage = await provider.complete_json("sys", "generate", _SampleOutput)
    assert result.title == "Full"
    assert len(provider.prompts) == 2
    assert usage.finish_reason == "stop"


async def test_openai_compat_timeout_raises_friendly_chinese_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _TimeoutStreamResponse:
        async def __aenter__(self):
            raise httpx.ReadTimeout("timed out")

        async def __aexit__(self, *args):
            return False

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return _TimeoutStreamResponse()

    import app.llm.openai_compat as oc

    monkeypatch.setattr(oc.httpx, "AsyncClient", _FakeAsyncClient)
    provider = OpenAICompatProvider(
        provider_name="openai_compat",
        model="gpt-4o-mini",
        api_key="sk-secret-must-not-leak",
        base_url="https://example.com/v1",
        timeout_seconds=12,
    )
    with pytest.raises(RuntimeError) as exc_info:
        async for _ in provider.stream_chat("sys", [{"role": "user", "content": "hi"}]):
            pass
    msg = str(exc_info.value)
    assert "请求超时" in msg
    assert ">12s" in msg
    assert "sk-secret-must-not-leak" not in msg


async def test_monograph_map_batch_splits_into_single_chapters_on_truncation_or_mismatch() -> None:
    nodes = [
        TocNode(node_id="ch-01", title="第一章", level=1, start_page=1, end_page=2),
        TocNode(node_id="ch-02", title="第二章", level=1, start_page=3, end_page=4),
    ]
    pages_doc = PagesDocument(
        book_id="bk-test",
        page_count=4,
        pages=[
            PageData(page_num=1, page_label="1", width_pt=400, height_pt=600, text="第一章内容甲", blocks=[]),
            PageData(page_num=2, page_label="2", width_pt=400, height_pt=600, text="第一章内容乙", blocks=[]),
            PageData(page_num=3, page_label="3", width_pt=400, height_pt=600, text="第二章内容甲", blocks=[]),
            PageData(page_num=4, page_label="4", width_pt=400, height_pt=600, text="第二章内容乙", blocks=[]),
        ],
    )
    batch = ChapterBatch(
        batch_id="batch-001",
        chapter_nodes=nodes,
        start_page=1,
        end_page=4,
        text_with_markers="all chapters text",
        est_tokens=500,
    )

    class _BatchSplitProvider(LLMProvider):
        provider_name = "batch-split"

        def __init__(self, fail_mode: str):
            super().__init__(model="mock-model")
            self.fail_mode = fail_mode
            self.calls = 0

        async def stream_chat(self, system_prompt, messages, temperature=0.2):
            raise AssertionError("not used")
            yield  # pragma: no cover

        async def complete_json(self, system_prompt, user_prompt, schema_cls, temperature=0.1, max_tokens=None, retry_on_truncation=True):
            _ = (system_prompt, schema_cls, temperature, max_tokens, retry_on_truncation)
            self.calls += 1
            if self.calls == 1:
                if self.fail_mode == "truncate":
                    raise JsonOutputTruncatedError("truncated")
                # Return only ch-01 to trigger node_id mismatch
                return (
                    ChapterBatchBriefOutput(
                        briefs=[ChapterBriefDraft(node_id="ch-01", title="第一章", start_page=1, end_page=2, core_thesis="缺章")]
                    ),
                    LLMUsage(input_tokens=10, output_tokens=20, total_tokens=30),
                )
            nid = "ch-01" if "[ch-01]" in user_prompt else "ch-02"
            return (
                ChapterBatchBriefOutput(
                    briefs=[ChapterBriefDraft(node_id=nid, title=nid, start_page=1, end_page=2, core_thesis=f"{nid} thesis")]
                ),
                LLMUsage(input_tokens=20, output_tokens=40, total_tokens=60),
            )

    events: list[str] = []

    async def emit(stage: str, message: str, progress: float, completed: int, total: int) -> None:
        _ = (stage, progress, completed, total)
        events.append(message)

    for mode in ("truncate", "mismatch"):
        events.clear()
        provider = _BatchSplitProvider(mode)
        out, usage = await _run_map_batch(provider, "测试书", batch, pages_doc, False, emit, 1, 2)
        assert provider.calls == 3
        assert [b.node_id for b in out.briefs] == ["ch-01", "ch-02"]
        assert usage.output_tokens >= 80
        assert any("拆分为单章" in msg for msg in events)


async def test_article_pipeline_splits_on_truncation(tmp_path) -> None:
    from app.config import Settings
    from app.storage.assets_readonly import ReadonlyAssetsGateway

    class _ArticleSplitProvider(LLMProvider):
        provider_name = "article-split"

        def __init__(self):
            super().__init__(model="deepseek-chat")
            self.calls: list[str] = []

        async def stream_chat(self, system_prompt, messages, temperature=0.2):
            raise AssertionError("not used")
            yield  # pragma: no cover

        async def complete_json(self, system_prompt, user_prompt, schema_cls, temperature=0.1, max_tokens=None, retry_on_truncation=True):
            _ = (system_prompt, user_prompt, temperature, max_tokens, retry_on_truncation)
            self.calls.append(schema_cls.__name__)
            if schema_cls is ArticleFullOutput:
                raise JsonOutputTruncatedError("truncated")
            if schema_cls is ChapterBatchBriefOutput:
                return (
                    ChapterBatchBriefOutput(
                        briefs=[ChapterBriefDraft(node_id="ch-01", title="引论", start_page=1, end_page=2, core_thesis="核心论证")]
                    ),
                    LLMUsage(input_tokens=100, output_tokens=200, total_tokens=300),
                )
            if schema_cls is ReduceGlobalOutput:
                return (
                    ReduceGlobalOutput(
                        book_summary="论文总纲",
                        reading_map_md="## 通读脉络\n正文 [[p:1]]",
                        context_memo_md="## 语境备忘\n正文 [[p:2]]",
                        glossary=[],
                        citations=[],
                    ),
                    LLMUsage(input_tokens=150, output_tokens=300, total_tokens=450),
                )
            raise AssertionError(f"unexpected schema {schema_cls}")

    assets = ReadonlyAssetsGateway(
        Settings(
            SCHOLIUM_LIBRARY_DATA_DIR=tmp_path / "lib",
            SCHOLIUM_TERM_BANK_DIR=tmp_path / "terms",
            SCHOLIUM_OBSIDIAN_VAULT_DIR=tmp_path / "vault",
            SCHOLIUM_FTS_DB_PATH=tmp_path / "fts.sqlite",
        )
    )
    pages_doc = PagesDocument(
        book_id="art-test",
        page_count=2,
        pages=[
            PageData(page_num=1, page_label="1", width_pt=400, height_pt=600, text="引论第一页", blocks=[]),
            PageData(page_num=2, page_label="2", width_pt=400, height_pt=600, text="引论第二页", blocks=[]),
        ],
    )
    toc = TocDocument(
        doc_slot="primary",
        nodes=[TocNode(node_id="ch-01", title="引论", level=1, start_page=1, end_page=2)],
    )
    events: list[str] = []

    async def emit(stage: str, message: str, progress: float, completed: int = 0, total: int = 0) -> None:
        _ = (stage, progress, completed, total)
        events.append(message)

    provider = _ArticleSplitProvider()
    briefs, glossary, citations, rmap, cmemo, summary, usage = await _run_article_pipeline(
        "art-test", "测试论文", toc, pages_doc, provider, assets, emit
    )
    assert provider.calls == ["ArticleFullOutput", "ChapterBatchBriefOutput", "ReduceGlobalOutput"]
    assert len(briefs) == 1
    assert summary == "论文总纲"
    assert "[[p:1]]" in rmap
    assert "[[p:2]]" in cmemo
    assert glossary == []
    assert citations == []
    assert usage.total_tokens == 750
    assert any("分步生成" in msg for msg in events)
