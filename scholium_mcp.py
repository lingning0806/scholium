#!/usr/bin/env python3
"""Scholium（星注）零依赖官方 MCP Server（JSON-RPC 2.0 over stdio）。

纯 Python 标准库实现，兼容 Antigravity / Claude Desktop / Cursor / Codex CLI。
通过 REST API 代理访问本地 Scholium 后端（默认 http://127.0.0.1:8420），
原始 PDF 保持严格只读不动。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "scholium", "version": "1.1.0"}
BASE_URL = os.environ.get("SCHOLIUM_API_URL", "http://127.0.0.1:8420").rstrip("/")

# 绕过系统 HTTP_PROXY，确保环回请求直连本地 8420 端口
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _api_request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> Any:
    url = f"{BASE_URL}{path}"
    if query:
        filtered = {k: v for k, v in query.items() if v is not None and v != ""}
        if filtered:
            url = f"{url}?{urllib.parse.urlencode(filtered)}"

    data: bytes | None = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} ({path}): {err_body[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"无法连接 Scholium 后端 {BASE_URL}（请先启动 ./start.sh）：{exc.reason}"
        ) from exc


TOOLS: list[dict[str, Any]] = [
    {
        "name": "scholium_health",
        "description": "检查 Scholium 本地后端服务状态、默认模型路由、AI 连接配置与本地哲学库挂载健康度。",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "scholium_list_books",
        "description": "列出 Scholium 书架中全部已导入学术文献（含 book_id、标题、页数、导读状态、上次阅读页码）。",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "scholium_get_book",
        "description": "读取指定文献的完整 BookManifest（含 primary_doc / companion_doc 与 prelude_state）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
            },
            "required": ["book_id"],
        },
    },
    {
        "name": "scholium_get_toc",
        "description": "读取指定文献的结构化章节目录树（toc.json）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
                "slot": {
                    "type": "string",
                    "enum": ["primary", "companion"],
                    "default": "primary",
                },
            },
            "required": ["book_id"],
        },
    },
    {
        "name": "scholium_reparse_toc",
        "description": "不修改原始 PDF，使用最新启发式规则重新识别指定文献的章节目录与页块归属。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
            },
            "required": ["book_id"],
        },
    },
    {
        "name": "scholium_get_page",
        "description": "读取指定文献某一物理页的纯文本与分块坐标（heading / paragraph / footnote）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
                "page_num": {"type": "integer", "minimum": 1, "description": "物理页码（从 1 开始）"},
                "slot": {
                    "type": "string",
                    "enum": ["primary", "companion"],
                    "default": "primary",
                },
            },
            "required": ["book_id", "page_num"],
        },
    },
    {
        "name": "scholium_search_book",
        "description": "在指定文献全文文本层中检索关键词，返回命中页码、章节、上下文摘录与 bbox 坐标。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
                "query": {"type": "string", "description": "检索关键词或短语"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
            "required": ["book_id", "query"],
        },
    },
    {
        "name": "scholium_get_prelude",
        "description": "读取指定文献的前置学术导读全量产物（通读脉络、语境备忘、逐章微导读卡、术语表与原典引文索引）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
            },
            "required": ["book_id"],
        },
    },
    {
        "name": "scholium_list_highlights",
        "description": "列出指定文献伴生包内保存的用户划词高亮与笔记。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
            },
            "required": ["book_id"],
        },
    },
    {
        "name": "scholium_add_highlight",
        "description": "向指定文献的伴生包 workspace/highlights.json 添加一条高亮批注（绝不修改原 PDF）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
                "page_num": {"type": "integer", "minimum": 1, "description": "页码"},
                "text": {"type": "string", "description": "划选原文"},
                "note": {"type": "string", "description": "批注说明（可选）", "default": ""},
                "color": {
                    "type": "string",
                    "enum": ["gold", "vermilion", "slate"],
                    "default": "gold",
                },
            },
            "required": ["book_id", "page_num", "text"],
        },
    },
    {
        "name": "scholium_list_threads",
        "description": "列出指定文献的伴读问答线程与消息记录（含 native_session_id 与工具调用轨迹）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book_id": {"type": "string", "description": "文献唯一 book_id"},
            },
            "required": ["book_id"],
        },
    },
    {
        "name": "scholium_query_local_assets",
        "description": "查询本机只读挂载的哲学权威资产：多语术语记忆主库(terms)、专业词典(lexicon)、德古批判版原典(critical_edition)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["terms", "lexicon", "critical_edition"],
                    "description": "查询资产类型",
                },
                "query": {
                    "type": "string",
                    "description": "术语关键词、词条或批判版编号（如 KrV B139、AA 5, 237、GW 9）",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
            },
            "required": ["kind", "query"],
        },
    },
]


def _handle_tool_call(name: str, args: dict[str, Any]) -> Any:
    if name == "scholium_health":
        health = _api_request("GET", "/api/v1/system/health")
        assets = _api_request("GET", "/api/v1/system/assets-status")
        return {"health": health, "assets": assets}

    if name == "scholium_list_books":
        return _api_request("GET", "/api/v1/books")

    if name == "scholium_get_book":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request("GET", f"/api/v1/books/{bid}")

    if name == "scholium_get_toc":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        slot = str(args.get("slot") or "primary")
        return _api_request("GET", f"/api/v1/books/{bid}/toc", query={"slot": slot})

    if name == "scholium_reparse_toc":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request("POST", f"/api/v1/books/{bid}/reparse-toc", body={})

    if name == "scholium_get_page":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        pg = int(args["page_num"])
        slot = str(args.get("slot") or "primary")
        return _api_request(
            "GET", f"/api/v1/books/{bid}/pages/{pg}", query={"slot": slot}
        )

    if name == "scholium_search_book":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request(
            "GET",
            f"/api/v1/books/{bid}/search",
            query={"q": str(args["query"]), "limit": int(args.get("limit") or 20)},
        )

    if name == "scholium_get_prelude":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request("GET", f"/api/v1/books/{bid}/prelude")

    if name == "scholium_list_highlights":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request("GET", f"/api/v1/books/{bid}/highlights")

    if name == "scholium_add_highlight":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request(
            "POST",
            f"/api/v1/books/{bid}/highlights",
            body={
                "doc_slot": "primary",
                "page_num": int(args["page_num"]),
                "text": str(args["text"]),
                "rects": [],
                "note": str(args.get("note") or ""),
                "color": str(args.get("color") or "gold"),
            },
        )

    if name == "scholium_list_threads":
        bid = urllib.parse.quote(str(args["book_id"]), safe="")
        return _api_request("GET", f"/api/v1/books/{bid}/threads")

    if name == "scholium_query_local_assets":
        kind = str(args["kind"])
        q = str(args["query"])
        limit = int(args.get("limit") or 8)
        if kind == "terms":
            return _api_request(
                "GET", "/api/v1/assets/terms", query={"q": q, "limit": limit}
            )
        if kind == "lexicon":
            return _api_request(
                "GET", "/api/v1/assets/lexicon", query={"q": q, "limit": min(limit, 10)}
            )
        if kind == "critical_edition":
            return _api_request(
                "GET", "/api/v1/assets/critical-edition", query={"ref": q}
            )
        raise ValueError(f"不支持的资产查询类型: {kind}")

    raise ValueError(f"未知 MCP 工具: {name}")


def _write_message(msg: dict[str, Any], use_content_length: bool = False) -> None:
    raw = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    out = sys.stdout.buffer
    if use_content_length:
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        out.write(header + raw)
    else:
        out.write(raw + b"\n")
    out.flush()


def _read_message() -> tuple[dict[str, Any] | None, bool]:
    inp = sys.stdin.buffer
    line = inp.readline()
    if not line:
        return None, False
    stripped = line.strip()
    if not stripped:
        return {}, False
    if stripped.lower().startswith(b"content-length:"):
        length = int(stripped.split(b":", 1)[1].strip())
        while True:
            h = inp.readline()
            if not h or h in (b"\r\n", b"\n"):
                break
        body = inp.read(length)
        return json.loads(body.decode("utf-8")), True
    return json.loads(stripped.decode("utf-8")), False


def main() -> None:
    while True:
        try:
            req, framed = _read_message()
        except Exception as exc:
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": str(exc)},
                }
            )
            continue

        if req is None:
            break
        if not req:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "notifications/initialized" or req_id is None:
            continue

        try:
            if method == "initialize":
                result: dict[str, Any] = {
                    "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") or {}
                try:
                    data = _handle_tool_call(tname, targs)
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(data, ensure_ascii=False, indent=2),
                            }
                        ],
                        "isError": False,
                    }
                except Exception as te:
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"ok": False, "error": str(te)},
                                    ensure_ascii=False,
                                ),
                            }
                        ],
                        "isError": True,
                    }
            else:
                _write_message(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    },
                    use_content_length=framed,
                )
                continue

            _write_message(
                {"jsonrpc": "2.0", "id": req_id, "result": result},
                use_content_length=framed,
            )
        except Exception as exc:
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": str(exc)},
                },
                use_content_length=framed,
            )


if __name__ == "__main__":
    main()
