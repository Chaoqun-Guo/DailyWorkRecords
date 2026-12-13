"""Application configuration and structured JSON logging setup."""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

_REPO_ROOT = Path(__file__).resolve().parents[2]

_DANGEROUS_EXACT_PATHS = {
    Path("/").resolve(),
    Path("/etc").resolve(),
    Path("/usr").resolve(),
    Path("/bin").resolve(),
    Path("/sbin").resolve(),
    Path("/var").resolve(),
    Path("/tmp").resolve(),
    Path("/System").resolve(),
    Path("/Library").resolve(),
    Path("/Users").resolve(),
    Path("/root").resolve(),
    Path("/app").resolve(),
}

_DANGEROUS_SYSTEM_PREFIXES = (
    Path("/etc").resolve(),
    Path("/usr").resolve(),
    Path("/bin").resolve(),
    Path("/sbin").resolve(),
    Path("/System").resolve(),
    Path("/Library").resolve(),
)

_ALLOWED_WORKLOG_ENVS = {"", "production", "development", "test"}


def paths_overlap(a: Path, b: Path) -> bool:
    """Return True if two paths resolve to the same directory or one nests inside the other."""
    ra = a.resolve()
    rb = b.resolve()
    return ra == rb or ra in rb.parents or rb in ra.parents


def validate_safe_directory_path(raw: Any, field_name: str) -> str:
    """Validate that a directory setting is non-empty, null-free, and not a system root."""
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} 必须是有效的路径字符串")
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空或未配置，拒绝回落到默认生产路径")
    if "\x00" in cleaned:
        raise ValueError(f"{field_name} 包含非法空字节字符")

    resolved = Path(cleaned).resolve()
    if resolved in _DANGEROUS_EXACT_PATHS:
        raise ValueError(f"{field_name} 不能指向危险系统目录: {resolved}")
    for sys_prefix in _DANGEROUS_SYSTEM_PREFIXES:
        if resolved == sys_prefix or sys_prefix in resolved.parents:
            raise ValueError(f"{field_name} 不能位于受保护系统目录内: {resolved}")
    return cleaned


def get_protected_production_paths() -> set[Path]:
    """Return canonical production data/worklog directory paths that tests must never target."""
    return {
        (_REPO_ROOT / "worklog").resolve(),
        (_REPO_ROOT / "data").resolve(),
        Path("/app/worklog").resolve(),
        Path("/app/data").resolve(),
    }


def is_test_runtime(settings: Settings | None = None) -> tuple[bool, list[str]]:
    """Detect test execution using multiple independent signals rather than one env string."""
    signals: list[str] = []
    if "pytest" in sys.modules:
        signals.append("pytest_module")
    if os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        signals.append("pytest_current_test")
    argv0 = (sys.argv[0] if sys.argv else "").lower()
    if "pytest" in argv0:
        signals.append("pytest_argv")

    env_val = ""
    if settings is not None and getattr(settings, "worklog_env", ""):
        env_val = str(settings.worklog_env).strip().lower()
    else:
        env_val = os.environ.get("WORKLOG_ENV", "").strip().lower()
    if env_val == "test":
        signals.append("worklog_env=test")

    if settings is not None:
        if getattr(settings, "worklog_admin_password", "") == "test-pass-123":
            signals.append("test_admin_password")
        if str(getattr(settings, "worklog_secret_key", "")).startswith("test-secret-key"):
            signals.append("test_secret_key")

    return bool(signals), signals


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables with strict validation."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
    )

    worklog_root: str = Field(default="", alias="WORKLOG_ROOT")
    worklog_data_dir: str = Field(default="", alias="WORKLOG_DATA_DIR")
    worklog_plugins_dir: str = Field(default="./plugins", alias="WORKLOG_PLUGINS_DIR")
    worklog_env: str = Field(default="", alias="WORKLOG_ENV")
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
    worklog_backup_key_file: str = Field(
        default="/run/secrets/system_backup_key",
        alias="WORKLOG_BACKUP_KEY_FILE",
    )

    @field_validator("worklog_root", "worklog_data_dir", "worklog_plugins_dir", mode="before")
    @classmethod
    def _validate_paths_non_empty_and_safe(cls, v: Any, info: Any) -> str:
        field_name = (info.field_name or "path").upper()
        return validate_safe_directory_path(v, field_name)

    @field_validator("worklog_env", mode="before")
    @classmethod
    def _validate_worklog_env(cls, v: Any) -> str:
        if v is None:
            return ""
        val = str(v).strip().lower()
        if val not in _ALLOWED_WORKLOG_ENVS:
            raise ValueError(f"WORKLOG_ENV 非法: {val!r}，允许值为 {sorted(_ALLOWED_WORKLOG_ENVS - {''})}")
        return val

    @field_validator("worklog_backup_key_file", mode="before")
    @classmethod
    def _validate_backup_key_file_setting(cls, v: Any) -> str:
        if v is None:
            return "/run/secrets/system_backup_key"
        val = str(v).strip()
        if "\x00" in val:
            raise ValueError("WORKLOG_BACKUP_KEY_FILE 包含非法空字节字符")
        return val or "/run/secrets/system_backup_key"

    @model_validator(mode="after")
    def _validate_workspace_relationships_and_isolation(self) -> Settings:
        root = self.root_path
        data = self.data_path
        plugins = self.plugins_path

        if paths_overlap(root, data):
            raise ValueError(
                f"WORKLOG_ROOT ({root}) 与 WORKLOG_DATA_DIR ({data}) 不能指向同一目录或互相嵌套"
            )
        if paths_overlap(plugins, root) or paths_overlap(plugins, data):
            raise ValueError(
                f"WORKLOG_PLUGINS_DIR ({plugins}) 不能与 WORKLOG_ROOT 或 WORKLOG_DATA_DIR 重叠或嵌套"
            )
        if self.worklog_backup_key_file.strip():
            key_p = Path(self.worklog_backup_key_file.strip()).resolve()
            if paths_overlap(key_p, root) or paths_overlap(key_p, data):
                raise ValueError(
                    f"WORKLOG_BACKUP_KEY_FILE ({key_p}) 禁止存放于 WORKLOG_ROOT 或 WORKLOG_DATA_DIR 内"
                )

        in_test, signals = is_test_runtime(self)
        if in_test:
            protected = get_protected_production_paths()
            for label, target in (("WORKLOG_ROOT", root), ("WORKLOG_DATA_DIR", data)):
                for prot in protected:
                    if paths_overlap(target, prot):
                        raise ValueError(
                            f"测试环境 ({', '.join(signals)}) 禁止将 {label} 指向受保护生产路径: {target}"
                        )
        return self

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

    @property
    def backup_key_file_path(self) -> Path:
        return Path(self.worklog_backup_key_file.strip())


def assert_safe_workspace_target(
    settings: Settings,
    *,
    operation: str,
    target_worklog_dir: Path | None = None,
    target_data_dir: Path | None = None,
    require_explicit_target: bool = False,
    require_same_workspace: bool = True,
    allow_production_overwrite: bool = False,
    forbidden_paths: tuple[Path, ...] = (),
) -> tuple[Path, Path]:
    """Verify workspace paths, non-overlap, explicit target rules, and test/prod isolation."""
    from app.exceptions import AppError

    if require_explicit_target and target_worklog_dir is None:
        raise AppError(
            "E-4003",
            f"高危操作 {operation} 必须明确指定目标工作区路径",
            status_code=400,
        )

    validate_safe_directory_path(settings.worklog_root, "WORKLOG_ROOT")
    validate_safe_directory_path(settings.worklog_data_dir, "WORKLOG_DATA_DIR")

    cfg_root = settings.root_path
    cfg_data = settings.data_path
    if paths_overlap(cfg_root, cfg_data):
        raise AppError(
            "E-4003",
            "工作区配置 WORKLOG_ROOT 与 WORKLOG_DATA_DIR 发生冲突或嵌套",
            status_code=400,
        )

    eff_wl = Path(target_worklog_dir).resolve() if target_worklog_dir is not None else cfg_root
    eff_data = Path(target_data_dir).resolve() if target_data_dir is not None else cfg_data

    validate_safe_directory_path(str(eff_wl), "TARGET_WORKLOG_DIR")
    validate_safe_directory_path(str(eff_data), "TARGET_DATA_DIR")

    if paths_overlap(eff_wl, eff_data):
        raise AppError(
            "E-4003",
            f"操作 {operation} 的目标 worklog 目录与 data 目录不能相同或互相嵌套",
            status_code=400,
        )

    if require_same_workspace and target_worklog_dir is not None and eff_wl != cfg_root:
        raise AppError(
            "E-4003",
            f"操作 {operation} 指定的工作区路径与当前配置不一致",
            status_code=403,
            detail=f"target={eff_wl}, configured={cfg_root}",
        )
    if require_same_workspace and target_data_dir is not None and eff_data != cfg_data:
        raise AppError(
            "E-4003",
            f"操作 {operation} 指定的数据目录与当前配置不一致",
            status_code=403,
            detail=f"target={eff_data}, configured={cfg_data}",
        )

    in_test, signals = is_test_runtime(settings)
    canonical_prod = get_protected_production_paths()

    if in_test:
        for dst in (eff_wl, eff_data):
            for prot in canonical_prod:
                if paths_overlap(dst, prot):
                    raise AppError(
                        "E-4003",
                        f"安全护栏拦截：测试环境 ({', '.join(signals)}) 禁止对生产路径执行 {operation}",
                        status_code=403,
                        detail=str(dst),
                    )

    if not allow_production_overwrite:
        protected = set(canonical_prod)
        if not require_same_workspace:
            protected.add(cfg_root)
            protected.add(cfg_data)
        for fp in forbidden_paths:
            protected.add(Path(fp).resolve())

        for dst in (eff_wl, eff_data):
            for prot in protected:
                if paths_overlap(dst, prot):
                    if require_same_workspace and not in_test and dst in (cfg_root, cfg_data):
                        continue
                    raise AppError(
                        "E-4003",
                        f"安全护栏拦截：拒绝在未获生产覆盖授权下对受保护路径执行 {operation}",
                        status_code=403,
                        detail=str(dst),
                    )

    return eff_wl, eff_data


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
