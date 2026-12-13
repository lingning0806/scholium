from __future__ import annotations

import asyncio
import contextlib
import os
import json
from pathlib import Path
from typing import AsyncIterator

from app.llm.base import LLMProvider, LLMUsage, StreamChunk, format_chat_prompt


class ClaudeCliProvider(LLMProvider):
    """通过本地 `claude -p --output-format stream-json` 调用 Claude Code。"""

    provider_name = "claude_cli"

    def __init__(
        self,
        model: str = "sonnet",
        claude_bin: str = "claude",
        sandbox_cwd: Path | None = None,
        timeout_seconds: int = 300,
        effort: str | None = None,
    ):
        super().__init__(model=model)
        self.claude_bin = claude_bin
        self.sandbox_cwd = sandbox_cwd or Path("/tmp")
        self.timeout_seconds = timeout_seconds
        self.effort = effort

    async def stream_chat(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        _ = temperature
        self.sandbox_cwd.mkdir(parents=True, exist_ok=True)
        prompt = format_chat_prompt(system_prompt, messages)

        cmd = [
            self.claude_bin,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
        ]
        if self.model and self.model != "default":
            cmd.extend(["--model", self.model])
        if self.effort and self.effort != "none":
            cmd.extend(["--effort", self.effort])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env={k: v for k, v in os.environ.items() if k.upper() != "GEMINI_API_KEY"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.sandbox_cwd),
            limit=4 * 1024 * 1024,
        )

        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            usage = LLMUsage()
            emitted_len = 0
            while True:
                raw_line = await asyncio.wait_for(
                    proc.stdout.readline(), timeout=self.timeout_seconds
                )
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if evt.get("type") == "assistant":
                    msg = evt.get("message") or {}
                    for block in msg.get("content") or []:
                        if block.get("type") == "text":
                            txt = block.get("text") or ""
                            if len(txt) > emitted_len:
                                delta = txt[emitted_len:]
                                emitted_len = len(txt)
                                yield StreamChunk(delta=delta, done=False)
                elif evt.get("type") == "result":
                    if evt.get("is_error"):
                        raise RuntimeError(f"claude_cli 错误: {evt.get('result')}")
                    u = evt.get("usage") or {}
                    usage = LLMUsage(
                        input_tokens=int(u.get("input_tokens") or 0),
                        output_tokens=int(u.get("output_tokens") or 0),
                        total_tokens=int(
                            (u.get("input_tokens") or 0) + (u.get("output_tokens") or 0)
                        ),
                    )
                    res_txt = evt.get("result") or ""
                    if res_txt and len(res_txt) > emitted_len:
                        yield StreamChunk(delta=res_txt[emitted_len:], done=False)
                    yield StreamChunk(delta="", done=True, usage=usage)
                    return

            rc = await proc.wait()
            if rc != 0:
                err = (await proc.stderr.read()).decode("utf-8", errors="replace") if proc.stderr else ""
                raise RuntimeError(f"claude_cli 退出码 {rc}: {err.strip()}")
            yield StreamChunk(delta="", done=True, usage=usage)
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            raise
        except Exception:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            raise
