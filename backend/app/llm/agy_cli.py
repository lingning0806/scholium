"""Offline parser for archived AGY event streams. No CLI execution."""
from __future__ import annotations

import json
from typing import Any

from app.llm.base import LLMUsage, StreamChunk


def _format_tool_display_name(raw_name: str, params: dict[str, Any]) -> str:
    if raw_name == "call_mcp_tool":
        srv = str(params.get("ServerName") or "").strip()
        tool = str(params.get("ToolName") or "").strip()
        if srv and tool:
            return f"{srv}.{tool}"
        if tool:
            return tool
    return raw_name or "tool"


def _compact_tool_args(raw_name: str, params: dict[str, Any]) -> dict[str, Any]:
    if raw_name == "call_mcp_tool" and isinstance(params.get("Arguments"), dict):
        return params["Arguments"]
    return params


def parse_agy_stream_event(
    evt: dict[str, Any],
    emitted_parts: list[str],
) -> list[StreamChunk]:
    """将单条 `agy --output-format stream-json` NDJSON 事件映射为统一 StreamChunk 列表。"""
    chunks: list[StreamChunk] = []
    evt_type = evt.get("event")

    if evt_type == "init":
        cid = evt.get("conversation_id")
        if cid:
            chunks.append(StreamChunk(event_type="session", conversation_id=str(cid)))
        return chunks

    if evt_type == "step_update":
        su = evt.get("step_update") or {}
        step_type = su.get("step_type")
        state = su.get("state")
        step_idx = su.get("step_index")
        tool_id = f"step-{step_idx}" if step_idx is not None else None

        if step_type == "tool":
            tool_info = su.get("tool_info") or {}
            raw_name = str(su.get("tool_name") or tool_info.get("name") or "tool")
            params = tool_info.get("parameters") or {}
            if not isinstance(params, dict):
                params = {"value": str(params)}
            display_name = _format_tool_display_name(raw_name, params)
            compact_args = _compact_tool_args(raw_name, params)

            if state == "ACTIVE":
                chunks.append(
                    StreamChunk(
                        event_type="tool_start",
                        tool_id=tool_id,
                        tool_name=display_name,
                        tool_args=compact_args,
                    )
                )
            elif state == "DONE":
                raw_out = tool_info.get("output")
                out_str = (
                    raw_out
                    if isinstance(raw_out, str)
                    else json.dumps(raw_out, ensure_ascii=False)
                    if raw_out is not None
                    else ""
                )
                dur = su.get("duration_seconds")
                chunks.append(
                    StreamChunk(
                        event_type="tool_done",
                        tool_id=tool_id,
                        tool_name=display_name,
                        tool_args=compact_args,
                        tool_output=out_str[:600],
                        duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
                    )
                )
            return chunks

        if step_type in ("thought", "thinking"):
            thought_delta = str(su.get("text_delta") or su.get("text") or "")
            u = su.get("usage") or {}
            t_tok = int(u.get("thinking_tokens") or 0)
            dur = su.get("duration_seconds")
            if thought_delta or t_tok > 0:
                chunks.append(
                    StreamChunk(
                        event_type="thinking",
                        delta=thought_delta,
                        thinking_tokens=t_tok,
                        duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
                    )
                )
            return chunks

        if step_type == "agent_response":
            delta = su.get("text_delta") or ""
            if delta:
                emitted_parts.append(delta)
                chunks.append(StreamChunk(event_type="delta", delta=delta, done=False))
            if state == "DONE":
                u = su.get("usage") or {}
                t_tok = int(u.get("thinking_tokens") or 0)
                dur = su.get("duration_seconds")
                if t_tok > 0:
                    chunks.append(
                        StreamChunk(
                            event_type="thinking",
                            delta="",
                            thinking_tokens=t_tok,
                            duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
                        )
                    )
            return chunks

        return chunks

    if evt_type == "result":
        res = evt.get("result") or {}
        status = res.get("status", "SUCCESS")
        cid = res.get("conversation_id") or evt.get("conversation_id")
        usage_raw = res.get("usage") or {}
        final_usage = LLMUsage(
            input_tokens=int(usage_raw.get("input_tokens") or 0),
            output_tokens=int(usage_raw.get("output_tokens") or 0),
            total_tokens=int(usage_raw.get("total_tokens") or 0),
            thinking_tokens=int(usage_raw.get("thinking_tokens") or 0),
            cache_read_tokens=int(usage_raw.get("cache_read_tokens") or 0),
        )
        if status != "SUCCESS":
            err_msg = res.get("error") or "agy CLI 返回错误状态"
            raise RuntimeError(f"agy_cli 执行失败: {err_msg}")

        full_resp = res.get("response") or ""
        emitted_so_far = "".join(emitted_parts)
        if full_resp:
            if not emitted_so_far:
                emitted_parts.append(full_resp)
                chunks.append(StreamChunk(event_type="delta", delta=full_resp, done=False))
            elif full_resp.startswith(emitted_so_far) and len(full_resp) > len(emitted_so_far):
                tail = full_resp[len(emitted_so_far) :]
                if tail:
                    emitted_parts.append(tail)
                    chunks.append(StreamChunk(event_type="delta", delta=tail, done=False))

        chunks.append(
            StreamChunk(
                event_type="done",
                delta="",
                done=True,
                usage=final_usage,
                conversation_id=str(cid) if cid else None,
                thinking_tokens=final_usage.thinking_tokens,
                cache_read_tokens=final_usage.cache_read_tokens,
            )
        )
        return chunks

    return chunks
