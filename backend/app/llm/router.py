from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.claude_cli import ClaudeCliProvider
from app.llm.codex_cli import CodexCliProvider
from app.llm.mock_provider import MockLLMProvider
from app.llm.openai_compat import OpenAICompatProvider
from app.storage.runtime_config import (
    GEMINI_URL,
    AiRuntimeConfig,
    RuntimeConfigStore,
    resolve_cli_model_and_effort,
)

TaskRole = Literal["prelude", "qa", "marginalia"]


class ModelPreset(BaseModel):
    id: str
    provider: str
    model: str
    label: str
    recommended_for: list[str]


MODEL_PRESETS: list[ModelPreset] = [
    ModelPreset(
        id="gemini:gemini-4-hydrogen",
        provider="gemini",
        model="gemini-4-hydrogen",
        label="Gemini 官方 API · Gemini 4 Hydrogen",
        recommended_for=["qa", "marginalia"],
    ),
    ModelPreset(
        id="gemini:gemini-4-neon",
        provider="gemini",
        model="gemini-4-neon",
        label="Gemini 官方 API · Gemini 4 Neon",
        recommended_for=["prelude", "qa"],
    ),
    ModelPreset(
        id="claude:sonnet",
        provider="claude_cli",
        model="sonnet",
        label="Claude Code · Sonnet",
        recommended_for=["prelude", "qa"],
    ),
    ModelPreset(
        id="codex:default",
        provider="codex_cli",
        model="default",
        label="Codex CLI",
        recommended_for=["prelude", "qa"],
    ),
    ModelPreset(
        id="deepseek:deepseek-chat",
        provider="deepseek",
        model="deepseek-chat",
        label="DeepSeek API · deepseek-chat",
        recommended_for=["qa", "marginalia"],
    ),
    ModelPreset(
        id="ollama:qwen2.5:14b",
        provider="ollama",
        model="qwen2.5:14b",
        label="Ollama 本地 · qwen2.5:14b",
        recommended_for=["qa", "marginalia"],
    ),
    ModelPreset(
        id="mock:mock-scholar",
        provider="mock",
        model="mock-scholar",
        label="离线 Mock（无需额度）",
        recommended_for=["qa", "prelude"],
    ),
]


def resolve_provider(
    settings: Settings,
    role: TaskRole,
    provider_override: str | None = None,
    model_override: str | None = None,
    effort_override: str | None = None,
    runtime_config: AiRuntimeConfig | None = None,
    base_url_override: str | None = None,
    api_key_override: str | None = None,
) -> LLMProvider:
    cfg = runtime_config or RuntimeConfigStore(settings).load()

    if role == "prelude":
        default_provider, default_model, default_effort = (
            cfg.prelude_provider,
            cfg.prelude_model,
            cfg.prelude_effort,
        )
    elif role == "marginalia":
        default_provider, default_model, default_effort = (
            settings.marginalia_provider,
            settings.marginalia_model,
            "low",
        )
    else:
        default_provider, default_model, default_effort = (
            cfg.qa_provider,
            cfg.qa_model,
            cfg.qa_effort,
        )

    # 环境变量强制覆盖（例如测试模式 SCHOLIUM_LLM_PROVIDER=mock）优先级最高
    provider = settings.llm_provider_override or provider_override or default_provider
    if {provider, provider_override} & {"agy", "agy_cli", "disabled"}:
        raise ValueError("旧推理入口已停用，请在连接设置或导读中重新选择模型，并检查 SCHOLIUM_LLM_PROVIDER。")
    if provider == "gemini":
        if provider_override and provider_override != "gemini":
            raise ValueError("全局 Gemini 路由与请求不符，已阻止发送。请检查 SCHOLIUM_LLM_PROVIDER。")
        if base_url_override or api_key_override:
            raise ValueError("Gemini 仅支持 Google 官方地址和后端 GEMINI_API_KEY。")
        key = settings.gemini_api_key.get_secret_value().strip()
        if not key:
            raise ValueError("尚未配置 GEMINI_API_KEY，请用 ./start.sh --gemini 在本机输入密钥。")
        if not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("GEMINI_API_KEY 格式无效。")
        fallback = "gemini-4-neon" if role == "prelude" else "gemini-4-hydrogen"
        selected = (model_override or "").strip() or (default_model if default_provider == "gemini" else fallback)
        if not selected.startswith("gemini-"):
            raise ValueError("请使用 Gemini API 模型 ID。")
        return OpenAICompatProvider(provider_name="gemini", model=selected, api_key=key, base_url=GEMINI_URL)
    model = (model_override or "").strip() or default_model
    if provider == "mock" and (
        (provider_override or default_provider) != "mock" or
        (not model_override and default_provider != "mock")
    ):
        model = "mock-scholar"
    elif provider == "ollama" and not model_override and default_provider != "ollama":
        model = cfg.ollama_model or "qwen2.5:14b"
    elif provider == "openai_compat" and not model_override and default_provider != "openai_compat":
        model = cfg.openai_model or "gpt-4o-mini"

    explicit_effort = (effort_override or "").strip() or None
    if explicit_effort:
        req_effort: str | None = explicit_effort
    elif model_override and model.endswith(("-low", "-medium", "-high", "-xhigh")):
        req_effort = None
    else:
        req_effort = default_effort

    if provider == "claude_cli":
        cli_model, cli_effort = resolve_cli_model_and_effort("claude_cli", model, req_effort)
        return ClaudeCliProvider(
            model=cli_model,
            claude_bin=settings.claude_bin,
            sandbox_cwd=settings.resolved_cli_sandbox_dir(),
            effort=cli_effort,
        )
    if provider == "codex_cli":
        cli_model, cli_effort = resolve_cli_model_and_effort("codex_cli", model, req_effort)
        return CodexCliProvider(
            model=cli_model,
            codex_bin=settings.codex_bin,
            sandbox_cwd=settings.resolved_cli_sandbox_dir(),
            effort=cli_effort,
        )
    if provider in ("deepseek", "openai_compat") and base_url_override and not api_key_override:
        configured = cfg.deepseek_base_url if provider == "deepseek" else cfg.openai_base_url
        if base_url_override.strip().rstrip("/") != configured.rstrip("/"):
            raise ValueError("已更改服务地址，请重新提供相应的 API Key。")
    if provider == "deepseek":
        return OpenAICompatProvider(
            provider_name="deepseek",
            model=model or "deepseek-chat",
            api_key=(api_key_override or "").strip() or cfg.deepseek_api_key,
            base_url=(base_url_override or "").strip() or cfg.deepseek_base_url or settings.deepseek_base_url,
        )
    if provider == "openai_compat":
        return OpenAICompatProvider(
            provider_name="openai_compat",
            model=model or cfg.openai_model,
            api_key=(api_key_override or "").strip() or cfg.openai_api_key,
            base_url=(base_url_override or "").strip() or cfg.openai_base_url or settings.openai_base_url,
        )
    if provider == "ollama":
        return OpenAICompatProvider(
            provider_name="ollama",
            model=model or cfg.ollama_model or "qwen2.5:14b",
            api_key=(api_key_override or "").strip() or "ollama",
            base_url=(base_url_override or "").strip() or cfg.ollama_base_url or "http://127.0.0.1:11434/v1",
        )
    if provider == "mock":
        return MockLLMProvider(model=model or "mock-scholar")

    raise ValueError(f"不支持的 LLM provider: {provider}")
