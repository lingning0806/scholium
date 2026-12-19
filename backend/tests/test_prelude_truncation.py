from __future__ import annotations

import json
from typing import AsyncIterator

import httpx
import pytest
from pydantic import BaseModel

from app.llm.base import JsonOutputTruncatedError, LLMProvider, LLMUsage, StreamChunk
from app.llm.openai_compat import OpenAICompatProvider
from app.pipelines.prelude_pipeline import (
    ReduceGlobalOutput,
    ReduceIndexOutput,
    ReduceNarrativeOutput,
    _reduce_global,
)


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
