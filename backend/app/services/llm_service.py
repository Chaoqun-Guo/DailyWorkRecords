"""Optional P2 LLM assistant service (Constraint B-9: zero core dependency)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.config import Settings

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
