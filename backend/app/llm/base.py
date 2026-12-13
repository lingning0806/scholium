from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)

StreamEventType = Literal[
    "delta",
    "thinking",
    "tool_start",
    "tool_done",
    "session",
    "status",
    "done",
]


@dataclass
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass
class StreamChunk:
    delta: str = ""
    done: bool = False
    usage: LLMUsage = field(default_factory=LLMUsage)
    event_type: StreamEventType = "delta"
    conversation_id: str | None = None
    tool_id: str | None = None
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    tool_output: str | None = None
    duration_seconds: float | None = None
    thinking_tokens: int = 0
    cache_read_tokens: int = 0


def extract_json_payload(raw_text: str) -> str:
    """从可能包裹 Markdown 代码块或前后说明/尾部重复的文本中精准提取首个完整 JSON。"""
    text = raw_text.strip()
    m = _CODE_FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()

    obj_start = text.find("{")
    arr_start = text.find("[")
    candidates = [i for i in (obj_start, arr_start) if i != -1]
    if not candidates:
        return text

    start = min(candidates)
    decoder = json.JSONDecoder()
    try:
        _, end_idx = decoder.raw_decode(text, start)
        return text[start:end_idx]
    except json.JSONDecodeError:
        open_ch = text[start]
        close_ch = "}" if open_ch == "{" else "]"
        end = text.rfind(close_ch)
        if end > start:
            return text[start : end + 1]
    return text


def format_chat_prompt(
    system_prompt: str,
    messages: list[dict[str, str]],
) -> str:
    """将 system_prompt 与多轮对话序列化为 CLI 友好的纯文本上下文。"""
    parts = [
        "【系统指令（严格遵守：仅作纯文本推理，禁止调用任何本地工具、禁止读写任何文件）】",
        system_prompt.strip(),
        "",
    ]
    for msg in messages:
        role = msg.get("role", "user").upper()
        content = msg.get("content", "").strip()
        parts.append(f"### {role}\n{content}\n")
    return "\n".join(parts).strip()


class LLMProvider(ABC):
    """统一 LLM 提供者协议：同时支持 HTTP API 与本地 CLI 原生 Harness。"""

    provider_name: str
    supports_native_harness: bool = False

    def __init__(self, model: str):
        self.model = model

    @abstractmethod
    async def stream_chat(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        raise NotImplementedError

    async def stream_harness(
        self,
        initial_prompt: str,
        turn_prompt: str,
        fallback_system_prompt: str,
        fallback_messages: list[dict[str, str]],
        resume_conversation_id: str | None = None,
        add_dirs: list[Any] | None = None,
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        """默认回退到无状态对话流；原生 CLI Harness 子类可覆盖实现 --resume 与工具事件流。"""
        _ = (initial_prompt, turn_prompt, resume_conversation_id, add_dirs)
        async for chunk in self.stream_chat(
            fallback_system_prompt, fallback_messages, temperature=temperature
        ):
            yield chunk

    async def complete_text(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> tuple[str, LLMUsage]:
        chunks: list[str] = []
        usage = LLMUsage()
        async for chunk in self.stream_chat(
            system_prompt,
            [{"role": "user", "content": user_prompt}],
            temperature=temperature,
        ):
            if chunk.delta:
                chunks.append(chunk.delta)
            if chunk.done:
                usage = chunk.usage
        return "".join(chunks), usage

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_cls: type[T],
        temperature: float = 0.1,
    ) -> tuple[T, LLMUsage]:
        schema_json = json.dumps(schema_cls.model_json_schema(), ensure_ascii=False)
        guarded_system = (
            f"{system_prompt}\n\n"
            "【输出格式要求】必须且仅输出严格合法的 JSON，不要输出任何额外说明或 Markdown 围栏，"
            f"JSON Schema：\n{schema_json}"
        )
        raw, usage = await self.complete_text(
            guarded_system, user_prompt, temperature=temperature
        )
        cleaned = extract_json_payload(raw)
        return schema_cls.model_validate_json(cleaned), usage
