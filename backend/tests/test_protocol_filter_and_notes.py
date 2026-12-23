from __future__ import annotations

import asyncio
import json
import random

import httpx
import pytest

from app.ingest.notes_resolver import resolve_page_notes
from app.llm.openai_compat import OpenAICompatProvider
from app.llm.protocol_filter import ProtocolTagStreamFilter, strip_protocol_tags
from app.schemas.bookpack import PageData, PagesDocument, ReflowBlock, TocDocument
from app.storage.runtime_config import CLOUD_API_PRESETS


def _feed_chunks(text: str, sizes: list[int]) -> tuple[str, bool]:
    flt = ProtocolTagStreamFilter()
    out: list[str] = []
    pos = 0
    idx = 0
    while pos < len(text):
        sz = sizes[idx % len(sizes)]
        idx += 1
        out.append(flt.feed(text[pos : pos + sz]))
        pos += sz
    out.append(flt.flush())
    return "".join(out), flt.had_leak


def test_strip_dsml_and_tool_call_blocks_across_chunks():
    sample = (
        "第一段正文结论。\n"
        '<｜DSML｜function_calls><｜DSML｜invoke name="read_file">'
        '{"path":"/tmp/x"}</｜DSML｜invoke></｜DSML｜function_calls>\n'
        "第二段保留内容。\n"
        "<|DSML|invoke name=\"search\">abc</|DSML|invoke>\n"
        "<｜tool\u2581calls\u2581begin｜><｜tool\u2581call\u2581begin｜>fn\n"
        "payload<｜tool\u2581call\u2581end｜><｜tool\u2581calls\u2581end｜>\n"
        "<function_calls>raw xml</function_calls>\n"
        "<tool_call>{\"name\":\"x\"}</tool_call>\n"
        "第三段结束。"
    )
    expected = "第一段正文结论。\n\n第二段保留内容。\n\n第三段结束。"
    assert strip_protocol_tags(sample) == expected

    # Byte-by-byte (char-by-char) streaming must match full-text strip.
    char_out, char_leak = _feed_chunks(sample, [1])
    assert char_leak is True
    assert char_out.strip() == expected

    # Random chunk sizes must match full-text strip.
    rng = random.Random(42)
    for _ in range(10):
        sizes = [rng.randint(1, 13) for _ in range(25)]
        chunk_out, chunk_leak = _feed_chunks(sample, sizes)
        assert chunk_leak is True
        assert chunk_out.strip() == expected


def test_truncated_protocol_tail_dropped_on_flush():
    sample = '正文回答。[[p:12]]\n<｜DSML｜function_calls><｜DSML｜invoke name="read'
    out, had_leak = _feed_chunks(sample, [1, 3, 2, 5])
    assert had_leak is True
    assert out.strip() == "正文回答。[[p:12]]"

    only_marker = "<｜DSML｜function_calls"
    out2, had_leak2 = _feed_chunks(only_marker, [2])
    assert had_leak2 is True
    assert out2 == ""


def test_ordinary_angle_brackets_and_academic_text_preserved():
    prose = "若 x < y 且 y > z，则参见 <Sein und Zeit> 与 [[p:12]]，以及 <b>强调</b>。"
    assert strip_protocol_tags(prose) == prose
    out, had_leak = _feed_chunks(prose, [1, 2, 4])
    assert had_leak is False
    assert out == prose


def test_openai_compat_stream_filters_protocol_and_adds_404_hint(monkeypatch: pytest.MonkeyPatch):
    orig_async_client = httpx.AsyncClient

    def _make_mock_client(handler):
        class _PatchedClient(orig_async_client):
            def __init__(self, *args, **kwargs):
                kwargs["transport"] = httpx.MockTransport(handler)
                super().__init__(*args, **kwargs)

        return _PatchedClient

    async def _run_sse():
        sse_lines = [
            'data: {"choices":[{"delta":{"content":"答案开头。"}}]}',
            'data: {"choices":[{"delta":{"content":"<｜DSML｜func"}}]}',
            'data: {"choices":[{"delta":{"content":"tion_calls><｜DSML｜invoke name=\\"x\\"></｜DSML｜invoke></｜DSML｜function_calls>"}}]}',
            'data: {"choices":[{"delta":{"content":"结论结束。"},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ]
        body = ("\n".join(sse_lines) + "\n").encode("utf-8")

        def sse_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        monkeypatch.setattr(httpx, "AsyncClient", _make_mock_client(sse_handler))
        provider = OpenAICompatProvider(
            provider_name="deepseek",
            model="deepseek-chat",
            api_key="sk-test",
            base_url="https://api.example.com/v1",
        )
        chunks = [c async for c in provider.stream_chat("sys", [{"role": "user", "content": "hi"}])]
        combined = "".join(c.delta for c in chunks)
        assert "DSML" not in combined
        assert "invoke" not in combined
        assert combined == "答案开头。结论结束。"
        assert chunks[-1].done is True
        assert chunks[-1].usage.finish_reason == "stop"

    asyncio.run(_run_sse())

    async def _run_404():
        err_body = json.dumps(
            {
                "error": {
                    "message": "Model not exist.",
                    "code": "model_not_found",
                }
            }
        )

        def err_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text=err_body)

        monkeypatch.setattr(httpx, "AsyncClient", _make_mock_client(err_handler))
        provider = OpenAICompatProvider(
            provider_name="openai_compat",
            model="Deepseek V4.1 Flash",
            api_key="sk-test",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
        with pytest.raises(RuntimeError) as exc_info:
            _ = [c async for c in provider.stream_chat("sys", [{"role": "user", "content": "hi"}])]
        msg = str(exc_info.value)
        assert "HTTP 404" in msg
        assert "Model ID" in msg

    asyncio.run(_run_404())


def test_notes_resolver_extended_markers_and_unicode_sup():
    blocks = [
        ReflowBlock(
            block_id="b1",
            kind="paragraph",
            text="正文提到〔注1〕与〔译注2〕，还有㉑和上标¹，以及面积 x² 不应误判。",
            bbox=[0.1, 0.1, 0.9, 0.2],
        ),
        ReflowBlock(
            block_id="fn1",
            kind="footnote",
            text="〔注1〕第一条注释内容。\n〔译注2〕第二条译注内容。\n1. 对应上标¹的脚注。\n㉑ 第二十一条内容。",
            bbox=[0.1, 0.75, 0.9, 0.92],
        ),
    ]
    pages_doc = PagesDocument(
        page_count=1,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=595.0,
                height_pt=842.0,
                text="",
                blocks=[],
            )
        ],
    )
    toc = TocDocument(nodes=[])
    notes = resolve_page_notes(
        book_id="b-test",
        source_sha256="sha-test",
        page_num=1,
        reflow_blocks=blocks,
        pages_doc=pages_doc,
        toc=toc,
    )
    by_label = {n.label: n for n in notes}
    assert "注1" in by_label
    assert "译注2" in by_label
    assert "21" in by_label
    assert "1" in by_label
    # x² has no matching footnote "2" definition, so it must NOT become a note link.
    assert "2" not in by_label
    assert by_label["1"].char_start is not None
    assert blocks[0].text[by_label["1"].char_start : by_label["1"].char_end] == "¹"


def test_bailian_preset_exists():
    by_id = {p.id: p for p in CLOUD_API_PRESETS}
    assert "bailian" in by_id
    bailian = by_id["bailian"]
    assert bailian.provider == "openai_compat"
    assert bailian.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert bailian.default_model == "qwen-plus"
