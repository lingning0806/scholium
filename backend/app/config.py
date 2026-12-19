from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Scholium 后端全局配置（支持环境变量与项目根目录 .env 覆写）。"""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(
        default=Path("~/.local/share/scholium/bookpacks"),
        validation_alias="SCHOLIUM_DATA_DIR",
    )
    cli_sandbox_dir: Path = Field(
        default=Path("~/.cache/scholium/cli_sandbox"),
        validation_alias="SCHOLIUM_CLI_SANDBOX_DIR",
    )
    host: str = Field(default="127.0.0.1", validation_alias="SCHOLIUM_HOST")
    port: int = Field(default=8420, validation_alias="SCHOLIUM_PORT")
    update_check_enabled: bool = Field(
        default=True, validation_alias="SCHOLIUM_UPDATE_CHECK_ENABLED"
    )
    update_repo: str = Field(
        default="lingning0806/scholium", validation_alias="SCHOLIUM_UPDATE_REPO"
    )

    # LLM 默认路由（支持全局 SCHOLIUM_LLM_PROVIDER 强制覆盖，便于测试/离线模式）
    llm_provider_override: str | None = Field(
        default=None, validation_alias="SCHOLIUM_LLM_PROVIDER"
    )
    prelude_provider: str = Field(
        default="gemini", validation_alias="SCHOLIUM_PRELUDE_PROVIDER"
    )
    prelude_model: str = Field(
        default="gemini-2.5-pro", validation_alias="SCHOLIUM_PRELUDE_MODEL"
    )
    qa_provider: str = Field(
        default="gemini", validation_alias="SCHOLIUM_QA_PROVIDER"
    )
    qa_model: str = Field(
        default="gemini-2.5-flash", validation_alias="SCHOLIUM_QA_MODEL"
    )
    marginalia_provider: str = Field(
        default="gemini", validation_alias="SCHOLIUM_MARGINALIA_PROVIDER"
    )
    marginalia_model: str = Field(
        default="gemini-2.5-flash", validation_alias="SCHOLIUM_MARGINALIA_MODEL"
    )

    tesseract_bin: str = Field(default="", validation_alias="SCHOLIUM_TESSERACT_BIN")
    ocr_refiner_url: str = Field(default="", validation_alias="SCHOLIUM_OCR_REFINER_URL")
    ocr_refiner_cmd: str = Field(default="", validation_alias="SCHOLIUM_OCR_REFINER_CMD")
    ocr_refiner_idle_seconds: int = Field(
        default=180, validation_alias="SCHOLIUM_OCR_REFINER_IDLE_SECONDS"
    )
    ocr_refiner_mock: bool = Field(default=False, validation_alias="SCHOLIUM_OCR_REFINER_MOCK")
    gemini_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="GEMINI_API_KEY", exclude=True)
    claude_bin: str = Field(default="claude", validation_alias="SCHOLIUM_CLAUDE_BIN")
    codex_bin: str = Field(default="codex", validation_alias="SCHOLIUM_CODEX_BIN")

    deepseek_api_key: str = Field(default="", validation_alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com/v1", validation_alias="DEEPSEEK_BASE_URL"
    )
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY")
    openai_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai",
        validation_alias="OPENAI_BASE_URL",
    )

    # 只读外部资产路径（Phase 1 仅做只读健康检查，Phase 2/3 挂载消费）
    library_data_dir: Path = Field(
        default=Path.home() / ".local" / "share" / "scholium" / "unconfigured" / "reference",
        validation_alias="SCHOLIUM_LIBRARY_DATA_DIR",
    )
    term_bank_dir: Path = Field(
        default=Path.home() / ".local" / "share" / "scholium" / "unconfigured" / "terms",
        validation_alias="SCHOLIUM_TERM_BANK_DIR",
    )
    obsidian_vault_dir: Path = Field(
        default=Path.home() / ".local" / "share" / "scholium" / "unconfigured" / "vault",
        validation_alias="SCHOLIUM_OBSIDIAN_VAULT_DIR",
    )
    fts_db_path: Path = Field(
        default=Path("~/.cache/philosophy_library_mcp/fulltext_fts5.sqlite3"),
        validation_alias="SCHOLIUM_FTS_DB_PATH",
    )

    def resolved_data_dir(self) -> Path:
        path = self.data_dir.expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolved_cli_sandbox_dir(self) -> Path:
        path = self.cli_sandbox_dir.expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
