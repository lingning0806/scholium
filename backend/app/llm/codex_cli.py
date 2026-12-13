from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
from typing import AsyncIterator

from app.llm.base import LLMProvider, LLMUsage, StreamChunk, format_chat_prompt


class CodexCliProvider(LLMProvider):
    """通过本地 `codex exec --ignore-user-config --skip-git-repo-check -` 调用 Codex CLI。"""

    provider_name = "codex_cli"

    def __init__(
        self,
        model: str = "default",
        codex_bin: str = "codex",
        sandbox_cwd: Path | None = None,
        timeout_seconds: int = 300,
        effort: str | None = None,
    ):
        super().__init__(model=model)
        self.codex_bin = codex_bin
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
            self.codex_bin,
            "exec",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "-s",
            "read-only",
        ]
        if self.model and self.model != "default":
            cmd.extend(["-m", self.model])
        if self.effort and self.effort != "none":
            cmd.extend(["-c", f"model_reasoning_effort={self.effort}"])
        cmd.append("-")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env={k: v for k, v in os.environ.items() if k.upper() != "GEMINI_API_KEY"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.sandbox_cwd),
        )

        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()

            while True:
                chunk_bytes = await asyncio.wait_for(
                    proc.stdout.read(256), timeout=self.timeout_seconds
                )
                if not chunk_bytes:
                    break
                text = chunk_bytes.decode("utf-8", errors="replace")
                if text:
                    yield StreamChunk(delta=text, done=False)

            rc = await proc.wait()
            if rc != 0:
                err = (await proc.stderr.read()).decode("utf-8", errors="replace") if proc.stderr else ""
                raise RuntimeError(f"codex_cli 退出码 {rc}: {err.strip()}")
            yield StreamChunk(delta="", done=True, usage=LLMUsage())
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            raise
        except Exception:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            raise
