from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.config import Settings
from app.schemas.qa import ReadingMode, ReadingModel
from app.storage.pack_store import atomic_write_json

ProviderKind = Literal[
    "gemini",
    "disabled",
    "claude_cli",
    "codex_cli",
    "deepseek",
    "openai_compat",
    "ollama",
    "mock",
]
QaModeKind = Literal["fast", "agent"]
EffortLevel = Literal["none", "low", "medium", "high", "xhigh", "max"]

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
MASK_TOKEN = "••••"


def mask_secret(value: str) -> str:
    s = (value or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return MASK_TOKEN
    return f"{s[:4]}{MASK_TOKEN}{s[-4:]}"


class CloudApiPreset(BaseModel):
    id: str
    label: str
    provider: Literal["gemini", "deepseek", "openai_compat", "ollama"]
    base_url: str
    default_model: str
    requires_key: bool = True


CLOUD_API_PRESETS: list[CloudApiPreset] = [
    CloudApiPreset(
        id="deepseek",
        label="DeepSeek 官方",
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        requires_key=True,
    ),
    CloudApiPreset(
        id="gemini",
        label="Gemini 官方 API",
        provider="gemini",
        base_url=GEMINI_URL,
        default_model="gemini-2.5-flash",
        requires_key=True,
    ),
    CloudApiPreset(
        id="siliconflow",
        label="硅基流动 SiliconFlow",
        provider="openai_compat",
        base_url="https://api.siliconflow.cn/v1",
        default_model="Qwen/Qwen2.5-72B-Instruct",
        requires_key=True,
    ),
    CloudApiPreset(
        id="bailian",
        label="阿里云百炼",
        provider="openai_compat",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        requires_key=True,
    ),
    CloudApiPreset(
        id="openrouter",
        label="OpenRouter",
        provider="openai_compat",
        base_url="https://openrouter.ai/api/v1",
        default_model="google/gemini-2.5-flash",
        requires_key=True,
    ),
    CloudApiPreset(
        id="openai",
        label="OpenAI 官方",
        provider="openai_compat",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        requires_key=True,
    ),
    CloudApiPreset(
        id="lmstudio",
        label="LM Studio 本地",
        provider="openai_compat",
        base_url="http://127.0.0.1:1234/v1",
        default_model="local-model",
        requires_key=False,
    ),
    CloudApiPreset(
        id="ollama",
        label="Ollama 本地",
        provider="ollama",
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5:14b",
        requires_key=False,
    ),
]


class HarnessModelFamily(BaseModel):
    id: str
    label: str
    efforts: list[str]
    default_effort: str = "medium"
    supports_suffix_slug: bool = False


HARNESS_MODEL_CATALOG: dict[str, list[HarnessModelFamily]] = {
    "claude_cli": [
        HarnessModelFamily(
            id="sonnet",
            label="Claude Sonnet",
            efforts=["low", "medium", "high", "max"],
            default_effort="medium",
        ),
        HarnessModelFamily(
            id="opus",
            label="Claude Opus",
            efforts=["low", "medium", "high", "max"],
            default_effort="medium",
        ),
        HarnessModelFamily(
            id="haiku",
            label="Claude Haiku",
            efforts=["low", "medium", "high", "max"],
            default_effort="medium",
        ),
    ],
    "codex_cli": [
        HarnessModelFamily(
            id="default",
            label="Codex 默认模型",
            efforts=["low", "medium", "high", "xhigh"],
            default_effort="medium",
        ),
        HarnessModelFamily(
            id="gpt-5",
            label="GPT-5",
            efforts=["low", "medium", "high", "xhigh"],
            default_effort="medium",
        ),
        HarnessModelFamily(
            id="o3",
            label="OpenAI o3",
            efforts=["low", "medium", "high", "xhigh"],
            default_effort="medium",
        ),
    ],
}


def get_harness_catalog_dict() -> dict[str, list[dict]]:
    return {
        prov: [item.model_dump() for item in items]
        for prov, items in HARNESS_MODEL_CATALOG.items()
    }


def _clamp_effort(requested: str | None, supported: list[str], default: str) -> str | None:
    if not supported:
        return None
    req = (requested or "").strip().lower()
    if req in supported:
        return req
    if req == "max":
        if "xhigh" in supported:
            return "xhigh"
        if "high" in supported:
            return "high"
    if req == "xhigh" and "high" in supported:
        return "high"
    if req == "none":
        return None
    return default if default in supported else supported[0]


def resolve_cli_model_and_effort(
    provider: str, model: str, effort: str | None = None
) -> tuple[str, str | None]:
    """将原生 Harness 的模型家族名与推理强度映射到各 CLI 实际接受的 model / --effort 参数。"""
    raw_model = (model or "").strip()
    raw_effort = (effort or "").strip().lower() or None

    if provider == "claude_cli":
        eff = _clamp_effort(raw_effort, ["low", "medium", "high", "max"], "medium") if raw_effort else None
        return raw_model or "sonnet", eff

    if provider == "codex_cli":
        eff = _clamp_effort(raw_effort, ["low", "medium", "high", "xhigh"], "medium") if raw_effort else None
        return raw_model or "default", eff

    return raw_model, None


class AiRuntimeConfig(BaseModel):
    reading_models: dict[ReadingMode, ReadingModel] = Field(default_factory=dict)
    qa_provider: ProviderKind = "gemini"
    qa_model: str = "gemini-2.5-flash"
    qa_effort: EffortLevel = "medium"
    qa_mode: QaModeKind = "fast"
    prelude_provider: ProviderKind = "gemini"
    prelude_model: str = "gemini-2.5-pro"
    prelude_effort: EffortLevel = "medium"
    allow_bookpack_tools: bool = True
    allow_library_mcp: bool = True
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    openai_api_key: str = ""
    openai_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    openai_model: str = "gemini-2.5-flash"
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    ollama_model: str = "qwen2.5:14b"

    @field_validator("qa_provider", "prelude_provider", mode="before")
    @classmethod
    def retired_provider(cls, value):
        # An old saved route must never silently start a paid API call.
        return "disabled" if value in ("agy_cli", "agy") else value

    def masked(self) -> AiRuntimeConfig:
        return self.model_copy(
            update={
                "deepseek_api_key": mask_secret(self.deepseek_api_key),
                "openai_api_key": mask_secret(self.openai_api_key),
            }
        )


class AiRuntimeConfigUpdate(BaseModel):
    reading_models: dict[ReadingMode, ReadingModel] | None = None
    qa_provider: ProviderKind | None = None
    qa_model: str | None = None
    qa_effort: EffortLevel | None = None
    qa_mode: QaModeKind | None = None
    prelude_provider: ProviderKind | None = None
    prelude_model: str | None = None
    prelude_effort: EffortLevel | None = None
    allow_bookpack_tools: bool | None = None
    allow_library_mcp: bool | None = None
    deepseek_api_key: str | None = None
    deepseek_base_url: str | None = None
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str | None = None
    ollama_base_url: str | None = None
    ollama_model: str | None = None


def detect_cli_availability(settings: Settings) -> dict[str, bool]:
    return {
        "claude_cli": bool(shutil.which(settings.claude_bin)),
        "codex_cli": bool(shutil.which(settings.codex_bin)),
    }


class RuntimeConfigStore:
    """持久化读写用户连接配置 ~/.local/share/scholium/ai_config.json（绝不修改 .env）。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.path: Path = settings.resolved_data_dir() / "ai_config.json"

    def default_config(self) -> AiRuntimeConfig:
        valid_providers = {
            "gemini",
            "claude_cli",
            "codex_cli",
            "deepseek",
            "openai_compat",
            "ollama",
            "mock",
        }
        qa_p = self.settings.qa_provider if self.settings.qa_provider in valid_providers else "disabled"
        pre_p = (
            self.settings.prelude_provider
            if self.settings.prelude_provider in valid_providers
            else "disabled"
        )
        return AiRuntimeConfig(
            qa_provider=qa_p,  # type: ignore[arg-type]
            qa_model=self.settings.qa_model,
            qa_mode="fast",
            prelude_provider=pre_p,  # type: ignore[arg-type]
            prelude_model=self.settings.prelude_model,
            deepseek_api_key=self.settings.deepseek_api_key,
            deepseek_base_url=self.settings.deepseek_base_url,
            openai_api_key=self.settings.openai_api_key,
            openai_base_url=self.settings.openai_base_url,
        )

    def _stored(self) -> AiRuntimeConfig:
        base = self.default_config().model_copy(update={"deepseek_api_key": "", "openai_api_key": ""})
        if not self.path.is_file():
            return base
        try:
            return AiRuntimeConfig.model_validate_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Do not charge a different provider if the user's saved route is unreadable.
            return base.model_copy(update={"qa_provider": "disabled", "prelude_provider": "disabled"})

    def load(self) -> AiRuntimeConfig:
        saved = self._stored()
        for service in ("deepseek", "openai"):
            url, key = f"{service}_base_url", f"{service}_api_key"
            if (not getattr(saved, key)
                    and getattr(saved, url).rstrip("/") == getattr(self.settings, url).rstrip("/")):
                setattr(saved, key, getattr(self.settings, key))
        return saved

    def save_update(self, update: AiRuntimeConfigUpdate) -> AiRuntimeConfig:
        current = self._stored()
        data = current.model_dump()
        patch = update.model_dump(exclude_none=True)

        for key, val in patch.items():
            if key in ("deepseek_api_key", "openai_api_key"):
                text = str(val).strip()
                if MASK_TOKEN in text:
                    continue
                data[key] = text
            elif isinstance(val, str):
                data[key] = val.strip()
            else:
                data[key] = val

        for service in ("deepseek", "openai"):
            url, key = f"{service}_base_url", f"{service}_api_key"
            if (data[url].rstrip("/") != getattr(current, url).rstrip("/")
                    and data[key] == getattr(current, key)):
                data[key] = ""

        updated = AiRuntimeConfig.model_validate(data)
        atomic_write_json(self.path, updated)
        return self.load()
