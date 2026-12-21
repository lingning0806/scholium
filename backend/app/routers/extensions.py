from __future__ import annotations

import asyncio
import json
import time
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.update_check import APP_VERSION, check_for_updates
from app.llm.router import MODEL_PRESETS, ModelPreset, resolve_provider
from app.storage.assets_readonly import AssetMountStatus, ReadonlyAssetsGateway
from app.storage.term_packs import (
    MAX_PACK_BYTES,
    TermPackStore,
    build_pack_from_local_bank,
)
from app.storage.runtime_config import (
    CLOUD_API_PRESETS,
    MASK_TOKEN,
    AiRuntimeConfigUpdate,
    RuntimeConfigStore,
    detect_cli_availability,
    get_harness_catalog_dict,
)

router = APIRouter(prefix="/api/v1", tags=["system-and-extensions"])


class AiTestRequest(BaseModel):
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    base_url: str | None = None
    api_key: str | None = None


def _effective(settings: Settings, configured: str) -> str:
    provider = settings.llm_provider_override or configured
    return "disabled" if provider in ("agy", "agy_cli") else provider


@router.get("/system/health")
def health(settings: Settings = Depends(get_settings)) -> dict:
    cfg = RuntimeConfigStore(settings).load()
    return {
        "status": "ok",
        "service": "scholium-backend",
        "version": APP_VERSION,
        "data_dir": str(settings.resolved_data_dir()),
        "defaults": {
            "prelude": {
                "provider": _effective(settings, cfg.prelude_provider),
                "model": cfg.prelude_model,
            },
            "qa": {
                "provider": _effective(settings, cfg.qa_provider),
                "model": cfg.qa_model,
            },
        },
    }


@router.get("/system/update-check")
async def update_check(
    force: bool = Query(default=False),
    settings: Settings = Depends(get_settings),
) -> dict:
    result = await check_for_updates(settings, force=force)
    return result.model_dump()


@router.get("/system/models")
def list_models(settings: Settings = Depends(get_settings)) -> dict:
    cfg = RuntimeConfigStore(settings).load()
    return {
        "defaults": {
            "prelude": {
                "provider": _effective(settings, cfg.prelude_provider),
                "model": cfg.prelude_model,
            },
            "qa": {
                "provider": _effective(settings, cfg.qa_provider),
                "model": cfg.qa_model,
            },
        },
        "presets": [ModelPreset.model_validate(p).model_dump() for p in MODEL_PRESETS],
    }


@router.get("/ai/config")
def get_ai_config(settings: Settings = Depends(get_settings)) -> dict:
    cfg = RuntimeConfigStore(settings).load()
    return {
        "config": cfg.masked().model_dump(),
        "gemini_configured": bool(settings.gemini_api_key.get_secret_value().strip()),
        "provider_override": _effective(settings, cfg.qa_provider) if settings.llm_provider_override else None,
        "cloud_presets": [p.model_dump() for p in CLOUD_API_PRESETS],
        "cli_status": detect_cli_availability(settings),
        "model_presets": [ModelPreset.model_validate(p).model_dump() for p in MODEL_PRESETS],
        "harness_catalog": get_harness_catalog_dict(),
    }


@router.post("/ai/config")
def save_ai_config(
    req: AiRuntimeConfigUpdate,
    settings: Settings = Depends(get_settings),
) -> dict:
    saved = RuntimeConfigStore(settings).save_update(req)
    return {
        "saved": True,
        "config": saved.masked().model_dump(),
        "cli_status": detect_cli_availability(settings),
    }


@router.post("/ai/test")
async def test_ai_connection(
    req: AiTestRequest,
    settings: Settings = Depends(get_settings),
) -> dict:
    cfg = RuntimeConfigStore(settings).load()
    raw_key = (req.api_key or "").strip()
    effective_key = None if (not raw_key or MASK_TOKEN in raw_key) else raw_key

    try:
        llm = resolve_provider(
            settings,
            role="qa",
            provider_override=req.provider,
            model_override=req.model,
            effort_override=req.effort,
            runtime_config=cfg,
            base_url_override=req.base_url,
            api_key_override=effective_key,
        )
    except Exception as exc:
        return {
            "ok": False,
            "provider": req.provider or cfg.qa_provider,
            "model": req.model or cfg.qa_model,
            "latency_ms": 0,
            "reply": "",
            "native_harness_supported": False,
            "error": str(exc),
        }

    started = time.perf_counter()
    try:
        if req.provider and llm.provider_name != req.provider:
            requested = "Gemini API" if req.provider == "gemini" else req.provider
            raise ValueError(f"当前环境强制使用其他模型，未连接 {requested}。")
        reply, _usage = await asyncio.wait_for(
            llm.complete_text(
                "你正在进行连通性自检，禁止调用任何工具。",
                "只回复 OK 两个字母。",
                temperature=0.0,
            ),
            timeout=25.0,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": True,
            "provider": llm.provider_name,
            "model": llm.model,
            "latency_ms": latency_ms,
            "reply": reply.strip()[:120],
            "native_harness_supported": bool(getattr(llm, "supports_native_harness", False)),
            "error": None,
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": False,
            "provider": llm.provider_name,
            "model": llm.model,
            "latency_ms": latency_ms,
            "reply": "",
            "native_harness_supported": bool(getattr(llm, "supports_native_harness", False)),
            "error": str(exc),
        }


@router.get("/schema")
def api_schema() -> dict:
    """仿星映自描述 REST契约，便于外部原生 Harness（Antigravity/Claude/Codex）探索调用。"""
    return {
        "service": "scholium",
        "version": "1.1.0",
        "api_prefix": "/api/v1",
        "readonly_guarantee": "原始 PDF 文件严格只读，一切提取、导读、问答、高亮均落盘至 ~/.local/share/scholium/bookpacks/",
        "endpoints": [
            {"method": "GET", "path": "/api/v1/system/health", "desc": "健康检查与默认模型路由"},
            {"method": "GET", "path": "/api/v1/system/update-check", "desc": "检查 GitHub Releases 新版本（支持 force 强制刷新）"},
            {"method": "GET", "path": "/api/v1/system/assets-status", "desc": "本地只读哲学库/术语库/FTS5 状态"},
            {"method": "GET", "path": "/api/v1/books", "desc": "列出书架中全部已导入伴生包"},
            {"method": "POST", "path": "/api/v1/books/import-file", "desc": "选择或拖入 PDF，在本机保存独立副本并建书包"},
            {"method": "POST", "path": "/api/v1/books/import", "desc": "导入本地文本或扫描 PDF 生成伴生包"},
            {"method": "GET", "path": "/api/v1/books/{book_id}", "desc": "获取书目清单 manifest.json"},
            {"method": "GET", "path": "/api/v1/books/{book_id}/toc", "desc": "获取目录树 toc.json"},
            {"method": "POST", "path": "/api/v1/books/{book_id}/reparse-toc", "desc": "不改原 PDF 重解析目录"},
            {"method": "GET", "path": "/api/v1/books/{book_id}/pages/{page_num}", "desc": "获取单页文本层与坐标块"},
            {"method": "GET", "path": "/api/v1/books/{book_id}/search", "desc": "全文检索并返回页码及 bbox"},
            {"method": "GET", "path": "/api/v1/books/{book_id}/prelude", "desc": "获取通读脉络、备忘、章节卡、术语与引文"},
            {"method": "GET", "path": "/api/v1/books/{book_id}/threads", "desc": "列出伴读问答历史线程"},
            {"method": "POST", "path": "/api/v1/books/{book_id}/qa/stream", "desc": "流式伴读问答（支持 fast 与 agent 原生 Harness 双模）"},
            {"method": "POST", "path": "/api/v1/books/{book_id}/threads/{thread_id}/reset-session", "desc": "重置指定对话绑定的原生 CLI 会话 ID"},
            {"method": "GET", "path": "/api/v1/books/{book_id}/highlights", "desc": "获取高亮批注列表"},
            {"method": "POST", "path": "/api/v1/books/{book_id}/highlights", "desc": "添加页码与 bbox 高亮批注"},
            {"method": "GET", "path": "/api/v1/assets/terms", "desc": "检索多语哲学术语与人名记忆主库"},
            {"method": "GET", "path": "/api/v1/assets/lexicon", "desc": "检索哲学专业词典（FTS5 实查）"},
            {"method": "GET", "path": "/api/v1/assets/critical-edition", "desc": "按 KrV/AA/GA/SW/GW 卷页检索德古原典批判版"},
            {"method": "GET", "path": "/api/v1/ai/config", "desc": "获取脱敏 AI 运行时连接配置"},
            {"method": "POST", "path": "/api/v1/ai/config", "desc": "热更新持久化 AI 连接配置"},
            {"method": "POST", "path": "/api/v1/ai/test", "desc": "测试指定引擎与模型的连通性"},
        ],
    }


@router.get("/system/assets-status", response_model=list[AssetMountStatus])
def assets_status(settings: Settings = Depends(get_settings)) -> list[AssetMountStatus]:
    return ReadonlyAssetsGateway(settings).status_report()


class DictionaryQuery(BaseModel):
    query: str = Field(min_length=1, max_length=100)


class TermPackUrlRequest(BaseModel):
    url: str = Field(min_length=1, max_length=500)


class TermPackUpdateRequest(BaseModel):
    enabled: bool | None = None
    source_url: str | None = Field(default=None, max_length=500)


class LocalTermPackExportRequest(BaseModel):
    name: str = Field(default="哲学翻译词典", min_length=1, max_length=200)
    version: str = Field(default="", max_length=48)
    description: str = Field(default="", max_length=1000)
    author: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=500)
    include_names: bool = False


def _require_local(request: Request) -> None:
    local = {"127.0.0.1", "localhost", "::1"}
    origin = request.headers.get("origin")
    if request.url.hostname not in local or (origin and urlsplit(origin).hostname not in local):
        raise HTTPException(403, "外部词库仅限本机查询")


@router.post("/assets/dictionary")
def dictionary_sources(payload: DictionaryQuery, request: Request,
                       settings: Settings = Depends(get_settings)) -> dict:
    """Explicit lookups only. Keep selected text out of access-log URLs."""
    _require_local(request)
    query = payload.query.strip()
    if not query:
        raise HTTPException(422, "请先输入术语")
    assets = ReadonlyAssetsGateway(settings)
    return {"bank": assets.lookup_term_bank(query, limit=12),
            "lexicons": assets.lookup_lexicon([query], max_hits=4)}


@router.get("/assets/term-packs")
def list_term_packs(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> dict:
    _require_local(request)
    assets = ReadonlyAssetsGateway(settings)
    store = TermPackStore(settings)
    return {
        "local_bank": assets.term_bank_summary(),
        "packs": store.list_packs(),
    }


@router.post("/assets/term-packs/import")
async def import_term_pack(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(default=""),
    version: str = Form(default=""),
    description: str = Form(default=""),
    author: str = Form(default=""),
    source_url: str = Form(default=""),
    settings: Settings = Depends(get_settings),
) -> dict:
    _require_local(request)
    data = await file.read(MAX_PACK_BYTES + 1)
    if len(data) > MAX_PACK_BYTES:
        raise HTTPException(413, "词典包超过 8 MB 大小上限。")
    try:
        return TermPackStore(settings).import_bytes(
            file.filename or "term-pack.json",
            data,
            name=name,
            version=version,
            description=description,
            author=author,
            source_url=source_url,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/assets/term-packs/install-url")
def install_term_pack_url(
    payload: TermPackUrlRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> dict:
    _require_local(request)
    try:
        return TermPackStore(settings).install_or_sync_from_url(payload.url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/assets/term-packs/export-local")
def export_local_term_pack(
    payload: LocalTermPackExportRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Response:
    _require_local(request)
    try:
        pack = build_pack_from_local_bank(
            settings,
            name=payload.name,
            version=payload.version,
            description=payload.description,
            author=payload.author,
            source_url=payload.source_url,
            include_names=payload.include_names,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    body = json.dumps(pack, ensure_ascii=False, indent=2)
    fname = f"{pack['id']}-{pack['version']}.termpack.json"
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"termpack.json\"; filename*=UTF-8''{quote(fname)}"
        },
    )


@router.post("/assets/term-packs/{pack_id}/sync")
def sync_term_pack(
    pack_id: str,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> dict:
    _require_local(request)
    try:
        return TermPackStore(settings).sync_pack(pack_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("/assets/term-packs/{pack_id}")
def update_term_pack(
    pack_id: str,
    payload: TermPackUpdateRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> dict:
    _require_local(request)
    try:
        return TermPackStore(settings).update_pack(
            pack_id,
            enabled=payload.enabled,
            source_url=payload.source_url,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.delete("/assets/term-packs/{pack_id}")
def delete_term_pack(
    pack_id: str,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> dict:
    _require_local(request)
    try:
        TermPackStore(settings).delete_pack(pack_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"deleted": True, "id": pack_id}


@router.get("/assets/term-packs/{pack_id}/export")
def export_term_pack(
    pack_id: str,
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Response:
    _require_local(request)
    try:
        pack = TermPackStore(settings).get_export_payload(pack_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    body = json.dumps(pack, ensure_ascii=False, indent=2)
    ver = pack.get("version") or "latest"
    fname = f"{pack['id']}-{ver}.termpack.json"
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"termpack.json\"; filename*=UTF-8''{quote(fname)}"
        },
    )


@router.get("/assets/terms")
def query_term_bank(
    q: str = Query(..., min_length=1),
    limit: int = Query(default=10, ge=1, le=30),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    return ReadonlyAssetsGateway(settings).lookup_term_bank(q, limit=limit)


@router.get("/assets/lexicon")
def query_lexicon(
    q: str = Query(..., min_length=1),
    limit: int = Query(default=3, ge=1, le=10),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    return ReadonlyAssetsGateway(settings).lookup_lexicon([q], max_hits=limit)


@router.get("/assets/critical-edition")
def query_critical_edition(
    ref: str = Query(..., min_length=2),
    settings: Settings = Depends(get_settings),
) -> dict:
    hit = ReadonlyAssetsGateway(settings).lookup_critical_edition(ref)
    if hit is None:
        return {"matched": False, "ref": ref}
    return {"matched": True, "ref": ref, **hit}


# === Phase 2 / Phase 3 扩展接口占位（保持 Schema 与路由契约稳定） ===


@router.get("/books/{book_id}/marginalia/{page_num}")
def get_marginalia_stub(book_id: str, page_num: int) -> dict:
    return {
        "book_id": book_id,
        "page_num": page_num,
        "phase": 2,
        "status": "planned",
        "categories": ["术语辨析", "论证骨架", "隐性论战对象", "原典引文"],
        "items": [],
    }


@router.post("/books/{book_id}/companion")
def attach_companion_stub(book_id: str) -> None:
    raise HTTPException(
        status_code=501,
        detail=f"双栏伴随对照文档挂载（companion_doc）将于 Phase 3 启用（book_id={book_id}）。",
    )


@router.post("/books/{book_id}/export/obsidian")
def export_obsidian_stub(book_id: str) -> None:
    raise HTTPException(
        status_code=501,
        detail=f"Obsidian 知识卡片一键导出将于 Phase 3 启用（book_id={book_id}）。",
    )
