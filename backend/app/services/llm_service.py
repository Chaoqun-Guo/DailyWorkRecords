"""Optional P2 LLM assistant service (Constraint B-9: zero core dependency)."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from app.config import Settings
from app.database import Database
from app.utils.security_utils import decrypt_secret, encrypt_secret, mask_secret
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.llm")

DEFAULT_LLM_URL = "https://api.deepseek.com"
DEFAULT_LLM_MODEL = "deepseek-chat"


def _extract_outer_json_object(text: str) -> str | None:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    return text[start : end + 1]


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Parse a JSON object from plain, markdown-fenced, or prose-wrapped LLM output."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        cleaned = cleaned.strip()

    for candidate in (cleaned, _extract_outer_json_object(cleaned)):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class LLMService:
    """OpenAI/DeepSeek-compatible optional assistant with automatic graceful fallback."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def api_key(self) -> str:
        return (self.settings.llm_api_key or "").strip()

    @property
    def api_url(self) -> str:
        raw = (self.settings.llm_api_url or "").strip()
        return raw or DEFAULT_LLM_URL

    @property
    def model_name(self) -> str:
        explicit = (self.settings.llm_model or "").strip()
        if explicit:
            return explicit
        if "deepseek" in self.api_url.lower():
            return DEFAULT_LLM_MODEL
        return "gpt-4o-mini"

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.3,
        timeout: float = 25.0,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Send chat completion messages with graceful offline and error fallback."""
        if not self.is_configured():
            return {
                "available": False,
                "content": None,
                "message": "未配置 LLM_API_KEY，已自动降级为本地规则处理。",
            }

        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        try:
            url = self.api_url.rstrip("/") + "/chat/completions"
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
                timeout=timeout,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()
            return {"available": True, "content": text, "message": "ok"}
        except Exception as exc:
            logger.warning("LLM chat fallback triggered: %s", type(exc).__name__)
            return {
                "available": False,
                "content": None,
                "message": "LLM 服务暂不可用，已自动降级。",
            }

    def assist(self, action: str, content: str) -> dict[str, Any]:
        prompt = (
            "请为以下工作内容建议 3-5 个简短中文或英文标签，仅以逗号分隔返回，不要多余解释："
            if action == "suggest_tags"
            else "请用 3 句话以内简洁总结以下技术资料的核心要点："
        )
        res = self.chat(
            [
                {"role": "system", "content": "你是个人工作记录与知识管理助手。"},
                {"role": "user", "content": f"{prompt}\n\n{content[:4000]}"},
            ],
            temperature=0.3,
            timeout=15.0,
        )
        if not res["available"] or res["content"] is None:
            message = (
                "未配置 LLM_API_KEY，已自动降级为手动处理。"
                if not self.is_configured()
                else res["message"]
            )
            return {
                "available": False,
                "action": action,
                "result": None,
                "message": message,
            }

        text = res["content"]
        if action == "suggest_tags":
            tags = [t.strip().lstrip("#") for t in text.replace("，", ",").split(",") if t.strip()]
            return {"available": True, "action": action, "result": tags, "message": "ok"}
        return {"available": True, "action": action, "result": text, "message": "ok"}


LLM_CONFIG_KEY = "system:llm_config"


def _read_llm_config_row(db: Database) -> dict[str, Any]:
    with db.read_conn() as conn:
        row = conn.execute("SELECT value FROM app_config WHERE key = ?", (LLM_CONFIG_KEY,)).fetchone()
    if not row or not row["value"]:
        return {}
    try:
        parsed = json.loads(row["value"])
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def hydrate_llm_settings(db: Database, settings: Settings) -> None:
    """Apply persisted encrypted runtime LLM overrides from app_config onto Settings."""
    stored = _read_llm_config_row(db)
    if not stored:
        return
    if "api_url" in stored and isinstance(stored["api_url"], str):
        url_val = stored["api_url"].strip()
        if url_val:
            settings.llm_api_url = url_val
    if "model" in stored and isinstance(stored["model"], str):
        model_val = stored["model"].strip()
        if model_val:
            settings.llm_model = model_val
    enc_key = stored.get("api_key_enc")
    if isinstance(enc_key, str) and enc_key.strip():
        try:
            settings.llm_api_key = decrypt_secret(enc_key, settings.worklog_secret_key)
        except Exception as exc:
            logger.warning("Failed to decrypt stored LLM API key: %s", type(exc).__name__)


def get_llm_runtime_config(db: Database, settings: Settings) -> dict[str, Any]:
    """Return non-secret view of effective runtime LLM settings."""
    stored = _read_llm_config_row(db)
    svc = LLMService(settings)
    has_db_key = bool(isinstance(stored.get("api_key_enc"), str) and stored.get("api_key_enc", "").strip())
    effective_key = (settings.llm_api_key or "").strip()
    if has_db_key and effective_key:
        key_source = "database"
    elif effective_key:
        key_source = "env"
    else:
        key_source = "none"

    return {
        "api_url": svc.api_url,
        "raw_api_url": (settings.llm_api_url or "").strip(),
        "model": svc.model_name,
        "raw_model": (settings.llm_model or "").strip(),
        "configured": bool(effective_key),
        "api_key_masked": mask_secret(effective_key) if effective_key else "",
        "key_source": key_source,
        "has_db_key": has_db_key,
    }


def update_llm_runtime_config(
    db: Database,
    settings: Settings,
    *,
    api_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    """Persist runtime LLM settings (with encrypted API key) and apply live."""
    stored = _read_llm_config_row(db)

    if api_url is not None:
        cleaned_url = api_url.strip().rstrip("/")
        stored["api_url"] = cleaned_url
        settings.llm_api_url = cleaned_url

    if model is not None:
        cleaned_model = model.strip()
        stored["model"] = cleaned_model
        settings.llm_model = cleaned_model

    if clear_api_key:
        stored.pop("api_key_enc", None)
        settings.llm_api_key = ""
    elif api_key is not None and api_key.strip():
        cleaned_key = api_key.strip()
        stored["api_key_enc"] = encrypt_secret(cleaned_key, settings.worklog_secret_key)
        settings.llm_api_key = cleaned_key

    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO app_config (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (LLM_CONFIG_KEY, json.dumps(stored, ensure_ascii=False), now_iso(settings.tz)),
        )
    return get_llm_runtime_config(db, settings)


def test_llm_connection(settings: Settings) -> dict[str, Any]:
    """Send a minimal probe request to verify configured LLM endpoint and credentials."""
    svc = LLMService(settings)
    if not svc.is_configured():
        return {
            "ok": False,
            "api_url": svc.api_url,
            "model": svc.model_name,
            "latency_ms": 0,
            "reply": "",
            "message": "尚未配置 LLM API Key，请先填写并保存或输入后测试。",
        }

    started = time.monotonic()
    url = svc.api_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": svc.model_name,
        "messages": [{"role": "user", "content": "Reply with OK only."}],
        "temperature": 0.0,
        "max_tokens": 16,
    }
    try:
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {svc.api_key}"},
            json=payload,
            timeout=15.0,
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        resp.raise_for_status()
        data = resp.json()
        content = str(data.get("choices", [{}])[0].get("message", {}).get("content", "")).strip()
        return {
            "ok": True,
            "api_url": svc.api_url,
            "model": svc.model_name,
            "latency_ms": latency_ms,
            "reply": content[:80],
            "message": f"连接成功 ({latency_ms}ms)",
        }
    except httpx.HTTPStatusError as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "api_url": svc.api_url,
            "model": svc.model_name,
            "latency_ms": latency_ms,
            "reply": "",
            "message": f"模型接口返回 HTTP {exc.response.status_code}，请检查 API URL / Model / Key 是否匹配。",
        }
    except Exception as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "api_url": svc.api_url,
            "model": svc.model_name,
            "latency_ms": latency_ms,
            "reply": "",
            "message": f"连接失败: {type(exc).__name__}",
        }
