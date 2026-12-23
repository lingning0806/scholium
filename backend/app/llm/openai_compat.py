from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from app.llm.base import LLMProvider, LLMUsage, StreamChunk
from app.llm.protocol_filter import ProtocolTagStreamFilter


class OpenAICompatProvider(LLMProvider):
    """兼容 DeepSeek API 与标准 OpenAI Chat Completions SSE 端点。"""

    def __init__(
        self,
        provider_name: str,
        model: str,
        api_key: str,
        base_url: str,
        timeout_seconds: int = 180,
    ):
        super().__init__(model=model)
        self.provider_name = provider_name
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def stream_chat(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[StreamChunk]:
        if not self.api_key:
            raise RuntimeError(
                f"{self.provider_name} 缺少 API Key，请在 .env 中配置后重试。"
            )

        effective_max_tokens = max_tokens
        if effective_max_tokens is None and (
            self.provider_name == "deepseek" or "deepseek" in self.model.lower()
        ):
            effective_max_tokens = 8192

        payload: dict[str, object] = {
            "model": self.model,
            "temperature": temperature,
            "stream": True,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
        }
        if effective_max_tokens is not None:
            payload["max_tokens"] = effective_max_tokens
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        usage = LLMUsage()
        finish_reason: str | None = None
        received = False
        protocol_filter = ProtocolTagStreamFilter()
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=False) as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                ) as resp:
                    if self.provider_name == "gemini" and not resp.is_success:
                        # Upstream error bodies may echo credentials.
                        raise RuntimeError(f"Gemini API HTTP {resp.status_code}，请检查密钥、模型权限或配额。")
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        hint = ""
                        if resp.status_code == 404 and (
                            "model_not_found" in body or "Model not exist" in body
                        ):
                            hint = "（提示：模型名称请填写服务商的英文 Model ID，如 qwen-plus / deepseek-v4.1-flash-1214，不要填带空格的页面展示名）"
                        raise RuntimeError(
                            f"{self.provider_name} HTTP {resp.status_code}: {body[:400]}{hint}"
                        )
                    async for line in resp.aiter_lines():
                        line = line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            evt = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if self.provider_name == "gemini" and evt.get("error"):
                            raise RuntimeError("Gemini API 流式请求失败。")
                        if u := evt.get("usage"):
                            usage = LLMUsage(
                                input_tokens=int(u.get("prompt_tokens") or 0),
                                output_tokens=int(u.get("completion_tokens") or 0),
                                total_tokens=int(u.get("total_tokens") or 0),
                                finish_reason=finish_reason,
                            )
                        choices = evt.get("choices") or []
                        if choices:
                            reason = choices[0].get("finish_reason")
                            if reason:
                                finish_reason = str(reason)
                            delta_obj = choices[0].get("delta") or {}
                            content = delta_obj.get("content") or ""
                            if content:
                                clean = protocol_filter.feed(content)
                                if clean:
                                    received = True
                                    yield StreamChunk(delta=clean, done=False)
        except httpx.TimeoutException as exc:
            raise RuntimeError(
                f"{self.provider_name}（{self.model}）请求超时（>{self.timeout_seconds}s），请稍后重试或切换更快的模型。"
            ) from exc
        except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError) as exc:
            raise RuntimeError(
                f"{self.provider_name}（{self.model}）网络连接中断，请检查网络与服务地址后重试。"
            ) from exc

        tail = protocol_filter.flush()
        if tail:
            received = True
            yield StreamChunk(delta=tail, done=False)

        usage.finish_reason = finish_reason
        if self.provider_name == "gemini" and not received:
            raise RuntimeError("Gemini API 未返回可用文本。")
        yield StreamChunk(delta="", done=True, usage=usage)
