"""Application configuration and structured JSON logging setup."""

from __future__ import annotations

import contextvars
import json
import logging
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    worklog_root: str = Field(default="./worklog", alias="WORKLOG_ROOT")
    worklog_data_dir: str = Field(default="./data", alias="WORKLOG_DATA_DIR")
    worklog_plugins_dir: str = Field(default="./plugins", alias="WORKLOG_PLUGINS_DIR")
    worklog_secret_key: str = Field(
        default="dev-secret-key-please-change-in-production-32chars",
        alias="WORKLOG_SECRET_KEY",
    )
    worklog_admin_password: str = Field(default="admin123456", alias="WORKLOG_ADMIN_PASSWORD")
    worklog_port: int = Field(default=8080, alias="WORKLOG_PORT")

    tz: str = Field(default="Asia/Shanghai", alias="TZ")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    max_upload_size: int = Field(default=20 * 1024 * 1024, alias="MAX_UPLOAD_SIZE")

    sync_enabled: bool = Field(default=False, alias="SYNC_ENABLED")
    webdav_url: str = Field(default="", alias="WEBDAV_URL")
    webdav_user: str = Field(default="", alias="WEBDAV_USER")
    webdav_pass: str = Field(default="", alias="WEBDAV_PASS")
    sync_interval: int = Field(default=300, alias="SYNC_INTERVAL")

    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_api_url: str = Field(default="", alias="LLM_API_URL")
    llm_model: str = Field(default="", alias="LLM_MODEL")

    @property
    def root_path(self) -> Path:
        return Path(self.worklog_root).resolve()

    @property
    def data_path(self) -> Path:
        return Path(self.worklog_data_dir).resolve()

    @property
    def db_path(self) -> Path:
        return self.data_path / "worklog.db"

    @property
    def logs_path(self) -> Path:
        return self.data_path / "logs"

    @property
    def plugins_path(self) -> Path:
        return Path(self.worklog_plugins_dir).resolve()

    @property
    def custom_plugins_path(self) -> Path:
        return self.data_path / "custom_plugins"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear settings cache (useful in tests when env vars change)."""
    get_settings.cache_clear()


class JsonFormatter(logging.Formatter):
    """Structured single-line JSON log formatter with credential redaction."""

    SENSITIVE_KEYS = {"password", "pass", "token", "secret", "webdav_pass", "llm_api_key", "authorization"}

    def _sanitize(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                k: ("***" if k.lower() in self.SENSITIVE_KEYS else self._sanitize(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [self._sanitize(i) for i in obj]
        return obj

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": self.formatTime(record, datefmt="%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_ctx.get(),
        }
        extra_data = getattr(record, "data", None)
        if extra_data is not None:
            payload["data"] = self._sanitize(extra_data)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(settings: Settings) -> None:
    """Configure root logger with rotating JSON file handler and console handler."""
    settings.logs_path.mkdir(parents=True, exist_ok=True)
    log_file = settings.logs_path / "worklog.log"

    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    formatter = JsonFormatter()

    root_logger = logging.getLogger("worklog")
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.propagate = False

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)
