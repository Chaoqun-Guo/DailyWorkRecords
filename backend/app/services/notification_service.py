"""Notification channel management, dispatchers, summary builders, and scheduler."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import logging
import re
import smtplib
import time
import urllib.parse
import uuid
from datetime import datetime
from email.message import EmailMessage
from typing import Any

import httpx

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.repositories.notification_repo import NotificationRepo
from app.repositories.record_repo import RecordRepo
from app.repositories.task_repo import TaskRepo
from app.schemas.notification import (
    ChannelType,
    EventType,
    NotificationChannelCreate,
    NotificationChannelUpdate,
    NotificationScheduleUpdate,
)
from app.utils.security_utils import decrypt_secret, encrypt_secret, mask_secret
from app.utils.time_utils import now_dt, now_iso, parse_date, today_str

logger = logging.getLogger("worklog.services.notifications")

_MASK_PLACEHOLDER = "●●●●●"
_WEBHOOK_TYPES: set[str] = {"feishu", "dingtalk", "webhook"}
_LOG_EVENTS = {"daily_summary", "overdue_reminder", "test", "plugin_event", "sync_alert", "backup_alert", "system_alert"}

_SCHEDULE_KEYS = [
    "daily_summary_enabled",
    "daily_summary_time",
    "overdue_reminder_enabled",
    "overdue_reminder_time",
    "last_daily_push_date",
    "last_overdue_push_date",
]

_SECRET_QUERY_RE = re.compile(
    r"((?:access_token|token|sign|secret|password|smtp_pass)=)([^&\s'\"]+)",
    re.IGNORECASE,
)


class NotificationService:
    """Service managing notification channels, delivery, logs, and schedules."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ------------------------------------------------------------------
    # Credential & validation helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sensitive_key_for(channel_type: str) -> str:
        return "smtp_pass" if channel_type == "email" else "secret"

    def _decrypt_stored_secret(self, encrypted_val: str) -> str:
        if not encrypted_val:
            return ""
        return decrypt_secret(encrypted_val, self.settings.worklog_secret_key)

    def _validate_and_encrypt_config(
        self,
        channel_type: str,
        raw_config: dict[str, Any],
        *,
        is_create: bool,
        existing_encrypted_secret: str = "",
    ) -> dict[str, Any]:
        if not isinstance(raw_config, dict):
            raise AppError("E-3001", "渠道配置必须为对象", status_code=400)

        secret_key = self._sensitive_key_for(channel_type)
        raw_secret = raw_config.get(secret_key)

        if channel_type in _WEBHOOK_TYPES:
            webhook_url = str(raw_config.get("webhook_url") or "").strip()
            parsed_url = urllib.parse.urlparse(webhook_url)
            if (
                parsed_url.scheme.lower() not in {"http", "https"}
                or not parsed_url.netloc
                or any(ch.isspace() for ch in webhook_url)
            ):
                raise AppError(
                    "E-3001",
                    "webhook_url 必须为有效的 http/https 链接",
                    status_code=400,
                )
            encrypted_secret = self._resolve_secret_for_save(
                raw_secret,
                is_create=is_create,
                required_on_create=False,
                existing_encrypted=existing_encrypted_secret,
                field_label="secret",
            )
            return {
                "webhook_url": webhook_url,
                "secret": encrypted_secret,
            }

        if channel_type == "email":
            smtp_host = str(raw_config.get("smtp_host") or "").strip()
            if not smtp_host:
                raise AppError("E-3001", "smtp_host 不能为空", status_code=400)

            smtp_port_raw = raw_config.get("smtp_port")
            if isinstance(smtp_port_raw, bool) or not isinstance(smtp_port_raw, int):
                raise AppError("E-3001", "smtp_port 必须为 1-65535 的整数", status_code=400)
            if not (1 <= smtp_port_raw <= 65535):
                raise AppError("E-3001", "smtp_port 必须在 1-65535 范围内", status_code=400)

            smtp_user = str(raw_config.get("smtp_user") or "").strip()
            if not smtp_user:
                raise AppError("E-3001", "smtp_user 不能为空", status_code=400)

            to_email = str(raw_config.get("to_email") or "").strip()
            if (
                not to_email
                or "@" not in to_email
                or " " in to_email
                or "\r" in to_email
                or "\n" in to_email
            ):
                raise AppError("E-3001", "to_email 格式无效", status_code=400)

            from_email = str(raw_config.get("from_email") or "").strip() or smtp_user
            if "\r" in from_email or "\n" in from_email:
                raise AppError("E-3001", "from_email 格式无效", status_code=400)
            use_ssl_raw = raw_config.get("use_ssl", True)
            if not isinstance(use_ssl_raw, bool):
                raise AppError("E-3001", "use_ssl 必须为布尔值", status_code=400)
            use_starttls = raw_config.get("use_starttls", True)
            if not isinstance(use_starttls, bool):
                raise AppError("E-3001", "use_starttls 必须为布尔值", status_code=400)

            encrypted_pass = self._resolve_secret_for_save(
                raw_secret,
                is_create=is_create,
                required_on_create=True,
                existing_encrypted=existing_encrypted_secret,
                field_label="smtp_pass",
            )
            return {
                "smtp_host": smtp_host,
                "smtp_port": smtp_port_raw,
                "smtp_user": smtp_user,
                "smtp_pass": encrypted_pass,
                "from_email": from_email,
                "to_email": to_email,
                "use_ssl": use_ssl_raw,
                "use_starttls": use_starttls,
            }

        raise AppError("E-3001", f"不支持的渠道类型: {channel_type}", status_code=400)

    def _resolve_secret_for_save(
        self,
        raw_secret: Any,
        *,
        is_create: bool,
        required_on_create: bool,
        existing_encrypted: str,
        field_label: str,
    ) -> str:
        val = "" if raw_secret is None else str(raw_secret)
        if is_create:
            if val == _MASK_PLACEHOLDER:
                raise AppError("E-3001", f"{field_label} 无效", status_code=400)
            if required_on_create and not val.strip():
                raise AppError("E-3001", f"{field_label} 不能为空", status_code=400)
            return encrypt_secret(val, self.settings.worklog_secret_key) if val else ""

        # On update: omitted, empty string, or mask placeholder preserves existing encrypted secret
        if val in ("", _MASK_PLACEHOLDER):
            return existing_encrypted
        return encrypt_secret(val, self.settings.worklog_secret_key)

    def _serialize_channel(self, row: dict[str, Any]) -> dict[str, Any]:
        cfg = json.loads(row["config_json"])
        ctype = row["channel_type"]
        if ctype == "email":
            plain_pass = self._decrypt_stored_secret(cfg.get("smtp_pass", ""))
            safe_cfg = {
                "smtp_host": cfg.get("smtp_host", ""),
                "smtp_port": cfg.get("smtp_port", 465),
                "smtp_user": cfg.get("smtp_user", ""),
                "from_email": cfg.get("from_email") or cfg.get("smtp_user", ""),
                "to_email": cfg.get("to_email", ""),
                "use_ssl": bool(cfg.get("use_ssl", True)),
                "use_starttls": cfg.get("use_starttls", True) is not False,
                "smtp_pass_masked": mask_secret(plain_pass),
                "smtp_pass_configured": bool(plain_pass),
            }
        else:
            plain_secret = self._decrypt_stored_secret(cfg.get("secret", ""))
            safe_cfg = {
                "webhook_url": cfg.get("webhook_url", ""),
                "secret_masked": mask_secret(plain_secret),
                "secret_configured": bool(plain_secret),
            }

        return {
            "id": row["id"],
            "name": row["name"],
            "channel_type": ctype,
            "config": safe_cfg,
            "is_enabled": bool(row["is_enabled"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _load_runtime_config(self, row: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        cfg = json.loads(row["config_json"])
        secrets_to_redact: list[str] = []
        if row["channel_type"] == "email":
            plain_pass = self._decrypt_stored_secret(cfg.get("smtp_pass", ""))
            cfg["smtp_pass"] = plain_pass
            if plain_pass:
                secrets_to_redact.append(plain_pass)
        else:
            plain_secret = self._decrypt_stored_secret(cfg.get("secret", ""))
            cfg["secret"] = plain_secret
            if plain_secret:
                secrets_to_redact.append(plain_secret)
        return cfg, secrets_to_redact

    @staticmethod
    def _redact_error(exc_text: str, secrets_list: list[str]) -> str:
        cleaned = exc_text or ""
        for secret in secrets_list:
            if not secret:
                continue
            for variant in (secret, urllib.parse.quote_plus(secret), urllib.parse.quote(secret)):
                if variant:
                    cleaned = cleaned.replace(variant, "***")
        cleaned = _SECRET_QUERY_RE.sub(r"\1***", cleaned)
        return cleaned[:1000]

    # ------------------------------------------------------------------
    # Channel CRUD
    # ------------------------------------------------------------------

    def list_channels(self) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            rows = NotificationRepo.list_channels(conn)
        return [self._serialize_channel(r) for r in rows]

    def create_channel(self, body: NotificationChannelCreate) -> dict[str, Any]:
        name = body.name.strip()
        if not name:
            raise AppError("E-3001", "渠道名称不能为空", status_code=400)

        validated_cfg = self._validate_and_encrypt_config(
            body.channel_type,
            body.config,
            is_create=True,
        )
        ts = now_iso(self.settings.tz)
        channel_id = f"ch_{uuid.uuid4().hex[:12]}"
        row = {
            "id": channel_id,
            "name": name,
            "channel_type": body.channel_type,
            "config_json": json.dumps(validated_cfg, ensure_ascii=False),
            "is_enabled": body.is_enabled,
            "created_at": ts,
            "updated_at": ts,
        }
        with self.db.transaction() as conn:
            NotificationRepo.insert_channel(conn, row)
            saved = NotificationRepo.get_channel(conn, channel_id)
        assert saved is not None
        return self._serialize_channel(saved)

    def update_channel(self, channel_id: str, body: NotificationChannelUpdate) -> dict[str, Any]:
        ts = now_iso(self.settings.tz)
        with self.db.transaction() as conn:
            existing = NotificationRepo.get_channel(conn, channel_id)
            if not existing:
                raise AppError("E-2001", "通知渠道不存在", status_code=404, detail=channel_id)

            if body.channel_type is not None and body.channel_type != existing["channel_type"]:
                raise AppError("E-3001", "不允许修改渠道类型", status_code=400)

            name = existing["name"]
            if body.name is not None:
                name = body.name.strip()
                if not name:
                    raise AppError("E-3001", "渠道名称不能为空", status_code=400)

            config_json = existing["config_json"]
            if body.config is not None:
                existing_cfg = json.loads(existing["config_json"])
                skey = self._sensitive_key_for(existing["channel_type"])
                validated_cfg = self._validate_and_encrypt_config(
                    existing["channel_type"],
                    body.config,
                    is_create=False,
                    existing_encrypted_secret=existing_cfg.get(skey, ""),
                )
                config_json = json.dumps(validated_cfg, ensure_ascii=False)

            is_enabled = bool(existing["is_enabled"]) if body.is_enabled is None else body.is_enabled
            NotificationRepo.update_channel(
                conn,
                channel_id,
                {
                    "name": name,
                    "config_json": config_json,
                    "is_enabled": is_enabled,
                    "updated_at": ts,
                },
            )
            updated = NotificationRepo.get_channel(conn, channel_id)
        if not updated:
            raise AppError("E-2001", "通知渠道不存在", status_code=404, detail=channel_id)
        return self._serialize_channel(updated)

    def delete_channel(self, channel_id: str) -> dict[str, Any]:
        with self.db.transaction() as conn:
            existing = NotificationRepo.get_channel(conn, channel_id)
            if not existing:
                raise AppError("E-2001", "通知渠道不存在", status_code=404, detail=channel_id)
            NotificationRepo.delete_channel(conn, channel_id)
        return {"deleted": True, "id": channel_id}

    # ------------------------------------------------------------------
    # Dispatchers
    # ------------------------------------------------------------------

    def _send_feishu(self, cfg: dict[str, Any], title: str, markdown_text: str) -> None:
        payload: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": f"{title}\n\n{markdown_text}"},
        }
        secret = cfg.get("secret", "")
        if secret:
            timestamp = str(int(time.time()))
            key = f"{timestamp}\n{secret}".encode("utf-8")
            sign = base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode("utf-8")
            payload["timestamp"] = timestamp
            payload["sign"] = sign

        resp = httpx.post(cfg["webhook_url"], json=payload, timeout=15.0)
        if not (200 <= resp.status_code < 300):
            raise RuntimeError(f"Feishu HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except Exception:
            data = {}
        if isinstance(data, dict):
            code = data.get("code")
            status_code = data.get("StatusCode")
            if (code is not None and code != 0) or (status_code is not None and status_code != 0):
                msg = data.get("msg") or data.get("StatusMessage") or str(data)
                raise RuntimeError(f"Feishu error ({code or status_code}): {msg}")

    def _send_dingtalk(self, cfg: dict[str, Any], title: str, markdown_text: str) -> None:
        url = cfg["webhook_url"]
        secret = cfg.get("secret", "")
        if secret:
            timestamp = str(int(time.time() * 1000))
            string_to_sign = f"{timestamp}\n{secret}"
            sign = urllib.parse.quote_plus(
                base64.b64encode(
                    hmac.new(
                        secret.encode("utf-8"),
                        string_to_sign.encode("utf-8"),
                        hashlib.sha256,
                    ).digest()
                )
            )
            parts = urllib.parse.urlsplit(url)
            existing_params = [
                (k, v)
                for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                if k not in ("timestamp", "sign")
            ]
            base_query = urllib.parse.urlencode(existing_params)
            auth_query = f"timestamp={timestamp}&sign={sign}"
            final_query = f"{base_query}&{auth_query}" if base_query else auth_query
            url = urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, parts.path, final_query, parts.fragment)
            )

        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": title,
                "text": f"### {title}\n\n{markdown_text}",
            },
        }
        resp = httpx.post(url, json=payload, timeout=15.0)
        if not (200 <= resp.status_code < 300):
            raise RuntimeError(f"DingTalk HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except Exception:
            data = {}
        if isinstance(data, dict):
            errcode = data.get("errcode")
            if errcode is not None and errcode != 0:
                raise RuntimeError(f"DingTalk error ({errcode}): {data.get('errmsg', '')}")

    def _send_webhook(
        self, cfg: dict[str, Any], event_type: str, title: str, markdown_text: str
    ) -> None:
        payload = {
            "event": event_type,
            "title": title,
            "markdown": markdown_text,
            "generated_at": now_iso(self.settings.tz),
        }
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        secret = cfg.get("secret", "")
        if secret:
            sig = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
            headers["X-Worklog-Signature"] = f"sha256={sig}"

        resp = httpx.post(cfg["webhook_url"], content=body_bytes, headers=headers, timeout=15.0)
        if not (200 <= resp.status_code < 300):
            raise RuntimeError(f"Webhook HTTP {resp.status_code}: {resp.text[:300]}")

    def _send_email(self, cfg: dict[str, Any], title: str, markdown_text: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = cfg.get("from_email") or cfg["smtp_user"]
        msg["To"] = cfg["to_email"]
        msg.set_content(markdown_text)

        host = cfg["smtp_host"]
        port = int(cfg["smtp_port"])
        user = cfg["smtp_user"]
        password = cfg.get("smtp_pass", "")

        if cfg.get("use_ssl", True):
            with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                if password:
                    server.login(user, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                if cfg.get("use_starttls", True) is not False:
                    server.starttls()
                if password:
                    server.login(user, password)
                server.send_message(msg)

    def _deliver_to_channel(
        self,
        row: dict[str, Any],
        event_type: str,
        title: str,
        markdown_text: str,
    ) -> tuple[bool, str]:
        runtime_cfg: dict[str, Any] = {}
        secrets_to_redact: list[str] = []
        ctype = row["channel_type"]
        status = "success"
        err_msg = ""

        try:
            runtime_cfg, secrets_to_redact = self._load_runtime_config(row)
            if ctype == "feishu":
                self._send_feishu(runtime_cfg, title, markdown_text)
            elif ctype == "dingtalk":
                self._send_dingtalk(runtime_cfg, title, markdown_text)
            elif ctype == "webhook":
                self._send_webhook(runtime_cfg, event_type, title, markdown_text)
            elif ctype == "email":
                self._send_email(runtime_cfg, title, markdown_text)
            else:
                raise RuntimeError(f"Unsupported channel type: {ctype}")
        except Exception as exc:
            status = "failed"
            err_msg = self._redact_error(str(exc), secrets_to_redact)
            logger.warning(
                "Notification delivery failed",
                extra={"data": {"channel_id": row["id"], "event_type": event_type, "error": err_msg}},
            )

        log_row = {
            "id": f"nlog_{uuid.uuid4().hex[:12]}",
            "channel_id": row["id"],
            "channel_name": row["name"],
            # Plugin-specific topics stay in webhook payloads, while SQLite uses
            # the constrained category (e.g. workflow-pipelines sends pipeline:*).
            "event_type": event_type if event_type in _LOG_EVENTS else "plugin_event",
            "status": status,
            "summary": title,
            "error_message": err_msg,
            "created_at": now_iso(self.settings.tz),
        }
        try:
            with self.db.transaction() as conn:
                NotificationRepo.insert_log(conn, log_row)
        except Exception as exc:
            logger.error("Notification log unavailable", extra={"data": {
                "channel_id": row["id"], "event_type": event_type,
                "delivery_status": status, "error_type": type(exc).__name__,
            }})

        return status == "success", err_msg

    # ------------------------------------------------------------------
    # Summary builders
    # ------------------------------------------------------------------

    def build_daily_summary(self, target_date: str | None = None) -> tuple[str, str]:
        target_date = target_date or today_str(self.settings.tz)
        with self.db.read_conn() as conn:
            conn.execute("BEGIN")  # one snapshot for counts and all sections
            records, records_total = RecordRepo.list_records(
                conn,
                start_date=target_date,
                end_date=target_date,
                page=1,
                page_size=-1,  # SQLite LIMIT -1 means all matching records.
            )
            done_tasks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.*, p.name AS project_name
                    FROM tasks t
                    LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
                    WHERE t.is_deleted = 0
                      AND t.status = 'done'
                      AND substr(t.completed_at, 1, 10) = ?
                    ORDER BY t.priority ASC, t.updated_at DESC
                    """,
                    (target_date,),
                ).fetchall()
            ]
            doing_tasks, doing_total = TaskRepo.list_tasks(conn, status="doing", page=1, page_size=-1)
            resolved_problems = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT pr.*, p.name AS project_name
                    FROM problems pr
                    LEFT JOIN projects p ON p.id = pr.project_id AND p.is_deleted = 0
                    WHERE pr.is_deleted = 0
                      AND pr.status = 'resolved'
                      AND substr(pr.resolved_at, 1, 10) = ?
                    ORDER BY pr.updated_at DESC
                    """,
                    (target_date,),
                ).fetchall()
            ]

        title = f"工作日报摘要 ({target_date})"
        sections: list[str] = [
            f"今日统计：完成任务 {len(done_tasks)} 项 | 解决问题 {len(resolved_problems)} 个 | 新增记录 {records_total} 条 | 进行中任务 {doing_total} 项",
        ]

        done_lines = [
            f"- [{t['priority']}] {t['title']}" + (f" ({t['project_name']})" if t.get("project_name") else "")
            for t in done_tasks
        ] or ["- 暂无已完成任务"]
        sections.append("**今日完成任务**\n" + "\n".join(done_lines))

        prob_lines = [f"- {pr['title']}" for pr in resolved_problems] or ["- 暂无已解决问题"]
        sections.append("**今日解决问题**\n" + "\n".join(prob_lines))

        rec_lines = [
            f"- [{r['type']}] {r.get('title') or r['id'][:8]}" for r in records
        ] or ["- 暂无工作记录"]
        sections.append("**今日工作记录**\n" + "\n".join(rec_lines))

        doing_lines = [
            f"- [{t['priority']}] {t['title']}"
            + (f" (截止: {t['due_date']})" if t.get("due_date") else "")
            for t in doing_tasks
        ] or ["- 暂无进行中任务"]
        sections.append("**进行中任务**\n" + "\n".join(doing_lines))

        return title, "\n\n".join(sections)

    def build_overdue_reminder(self, today: str | None = None) -> tuple[str, str, bool]:
        today = today or today_str(self.settings.tz)
        today_date = parse_date(today)

        with self.db.read_conn() as conn:
            overdue_tasks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.*, p.name AS project_name
                    FROM tasks t
                    LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
                    WHERE t.is_deleted = 0
                      AND t.status IN ('todo', 'doing')
                      AND t.due_date IS NOT NULL
                      AND t.due_date < ?
                    ORDER BY t.priority ASC, t.due_date ASC
                    """,
                    (today,),
                ).fetchall()
            ]
            due_today_tasks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.*, p.name AS project_name
                    FROM tasks t
                    LEFT JOIN projects p ON p.id = t.project_id AND p.is_deleted = 0
                    WHERE t.is_deleted = 0
                      AND t.status IN ('todo', 'doing')
                      AND t.due_date = ?
                    ORDER BY t.priority ASC, t.created_at ASC
                    """,
                    (today,),
                ).fetchall()
            ]

        title = f"任务到期提醒 ({today})"
        has_items = bool(overdue_tasks or due_today_tasks)
        if not has_items:
            return title, "暂无逾期或今日到期任务。", False

        sections: list[str] = []
        if overdue_tasks:
            overdue_lines = []
            for t in overdue_tasks:
                overdue_days = (today_date - parse_date(t["due_date"])).days
                overdue_lines.append(
                    f"- [{t['priority']}] {t['title']}（截止 {t['due_date']}，已逾期 {overdue_days} 天）"
                )
            sections.append(f"**已逾期任务 ({len(overdue_tasks)})**\n" + "\n".join(overdue_lines))

        if due_today_tasks:
            today_lines = [
                f"- [{t['priority']}] {t['title']}（今日 {t['due_date']} 到期）"
                for t in due_today_tasks
            ]
            sections.append(f"**今日到期任务 ({len(due_today_tasks)})**\n" + "\n".join(today_lines))

        return title, "\n\n".join(sections), True

    # ------------------------------------------------------------------
    # Trigger, Test, Logs & Schedule
    # ------------------------------------------------------------------

    def _dispatch_to_enabled_channels(
        self, event_type: str, title: str, markdown_text: str
    ) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            channels = NotificationRepo.list_enabled_channels(conn)

        results: list[dict[str, Any]] = []
        sent_count = 0
        failed_count = 0
        for ch in channels:
            ok, err_msg = self._deliver_to_channel(ch, event_type, title, markdown_text)
            if ok:
                sent_count += 1
            else:
                failed_count += 1
            results.append(
                {
                    "channel_id": ch["id"],
                    "channel_name": ch["name"],
                    "channel_type": ch["channel_type"],
                    "status": "success" if ok else "failed",
                    "error_message": err_msg,
                }
            )

        return {
            "event_type": event_type,
            "total_channels": len(channels),
            "sent_count": sent_count,
            "failed_count": failed_count,
            "results": results,
        }

    def trigger(self, event_type: EventType, target_date: str | None = None) -> dict[str, Any]:
        if event_type == "daily_summary":
            title, markdown_text = self.build_daily_summary(target_date)
        else:
            title, markdown_text, _ = self.build_overdue_reminder(target_date)
        return self._dispatch_to_enabled_channels(event_type, title, markdown_text)

    def send_custom(self, title: str, markdown_text: str, event_type: str = "plugin_event") -> dict[str, Any]:
        """Deliver a custom markdown notification across all enabled notification channels."""
        clean_title = str(title or "").strip() or "Worklog 通知"
        clean_body = str(markdown_text or "").strip() or clean_title
        return self._dispatch_to_enabled_channels(str(event_type or "plugin_event"), clean_title, clean_body)

    def test_channel(self, channel_id: str) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            ch = NotificationRepo.get_channel(conn, channel_id)
        if not ch:
            raise AppError("E-2001", "通知渠道不存在", status_code=404, detail=channel_id)

        title = "Worklog 通知测试"
        markdown_text = (
            f"这是一条来自 Worklog 的测试通知。\n"
            f"- 渠道：{ch['name']} ({ch['channel_type']})\n"
            f"- 时间：{now_iso(self.settings.tz)}"
        )
        ok, err_msg = self._deliver_to_channel(ch, "test", title, markdown_text)
        return {
            "ok": ok,
            "channel_id": channel_id,
            "message": "测试通知发送成功" if ok else f"测试通知发送失败: {err_msg}",
        }

    def list_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.read_conn() as conn:
            return NotificationRepo.list_logs(conn, limit=limit)

    def clear_logs(self) -> dict[str, int]:
        """Clear all notification delivery logs from SQLite."""
        with self.db.transaction() as conn:
            removed = NotificationRepo.clear_logs(conn)
        return {"removed": removed}

    def get_schedule(self) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            cfg = NotificationRepo.get_config_map(conn, _SCHEDULE_KEYS)
        return {
            "daily_summary_enabled": cfg.get("daily_summary_enabled", "false").lower() == "true",
            "daily_summary_time": cfg.get("daily_summary_time", "21:00"),
            "overdue_reminder_enabled": cfg.get("overdue_reminder_enabled", "false").lower() == "true",
            "overdue_reminder_time": cfg.get("overdue_reminder_time", "09:30"),
            "last_daily_push_date": cfg.get("last_daily_push_date", ""),
            "last_overdue_push_date": cfg.get("last_overdue_push_date", ""),
        }

    def update_schedule(self, body: NotificationScheduleUpdate) -> dict[str, Any]:
        ts = now_iso(self.settings.tz)
        pairs = {
            "daily_summary_enabled": "true" if body.daily_summary_enabled else "false",
            "daily_summary_time": body.daily_summary_time,
            "overdue_reminder_enabled": "true" if body.overdue_reminder_enabled else "false",
            "overdue_reminder_time": body.overdue_reminder_time,
        }
        with self.db.transaction() as conn:
            NotificationRepo.set_config_values(conn, pairs, ts)
        return self.get_schedule()

    def _alert_fingerprint(self, event):
        """Do not copy raw paths, remote errors or secrets into outgoing messages."""
        path = (self.settings.logs_path / "sync-state.json" if event == "sync_alert"
                else self.settings.data_path / "backups/system/.last_backup_status.json")
        if not path.is_file() or path.is_symlink():
            return None
        try:
            with path.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            logger.warning("Invalid status file", extra={"data": {"event_type": event}})
            return None
        if data.get("status") == "success":
            return ""
        if data.get("status") not in ("failed", "error", "blocked"):
            return None
        reason = data.get("error_code") or data.get("error_message") or data.get("detail") or "unknown"
        return hashlib.sha256(str(reason).encode("utf-8", "replace")).hexdigest()

    def _run_scheduled_event(self, event: str, dt: datetime, date_key: str | None):
        today, now = dt.date().isoformat(), dt.timestamp()
        fingerprint = today if date_key else self._alert_fingerprint(event)
        if fingerprint is None:
            return "skipped"
        key = f"notification_state_{event}"
        ts = dt.isoformat()
        with self.db.transaction() as conn:
            cfg = NotificationRepo.get_config_map(conn, [key, *_SCHEDULE_KEYS])
            if date_key:
                target = cfg.get(event + "_time", "21:00" if event == "daily_summary" else "09:30")
                if (cfg.get(event + "_enabled", "false").lower() != "true"
                        or dt.strftime("%H:%M") < target or cfg.get(date_key, "") >= today):
                    return "skipped"
            elif not fingerprint:
                # A new failure after a confirmed recovery is a new incident.
                if key in cfg:
                    conn.execute("DELETE FROM app_config WHERE key=?", (key,))
                return "skipped"
            previous = cfg.get(key)
            state = json.loads(previous) if previous else {}
            if state.get("fingerprint") != fingerprint:
                state = {"fingerprint": fingerprint, "failures": 0}
            if now < state.get("next", 0):
                return "deferred"
            # Compare-and-swap inside BEGIN IMMEDIATE. A stale claim from a
            # terminated worker is reclaimable once its kernel lock is gone.
            claim = json.dumps({**state, "owner": uuid.uuid4().hex})
            changed = conn.execute("""
                INSERT INTO app_config(key,value,updated_at) VALUES (?,?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
                WHERE app_config.value=?
            """, (key, claim, ts, previous))
            if changed.rowcount != 1:
                return "skipped"

        # No database lock during delivery. Failures, including builder failures,
        # never consume the date. No due tasks is an intentional completed check.
        completed = False
        try:
            if event == "daily_summary":
                title, body = self.build_daily_summary(today)
            elif event == "overdue_reminder":
                title, body, has_items = self.build_overdue_reminder(today)
                if not has_items:
                    completed = True
                    return "skipped_no_items"
            else:
                title = "同步失败告警" if event == "sync_alert" else "系统备份失败告警"
                body = f"请在 Worklog 设置中检查运行状态。错误指纹 {fingerprint[:12]}"
            result = self._dispatch_to_enabled_channels(event, title, body)
            completed = result["sent_count"] > 0 or (date_key is not None and result["total_channels"] == 0)
            return result
        finally:
            if completed:
                state.update(failures=0, next=0 if date_key else now + 3600)
            else:
                failures = min(state["failures"] + 1, 7)
                state.update(failures=failures, next=now + min(1800, 30 * 2 ** (failures - 1)))
            with self.db.transaction() as conn:
                updated = conn.execute("UPDATE app_config SET value=?, updated_at=? WHERE key=? AND value=?",
                                       (json.dumps(state), ts, key, claim))
                if updated.rowcount != 1:
                    raise RuntimeError("Notification schedule claim lost")
                if completed and date_key:
                    NotificationRepo.set_config_values(conn, {date_key: today}, ts)

    def run_pending_schedules(self, now_override: datetime | None = None) -> dict[str, Any]:
        dt = now_override or now_dt(self.settings.tz)
        events = {
            "daily_summary": "last_daily_push_date", "overdue_reminder": "last_overdue_push_date",
            "sync_alert": None, "backup_alert": None,
        }
        summary = dict.fromkeys(events, "skipped")
        summary.update(date=dt.date().isoformat(), time=dt.strftime("%H:%M"))
        # A bounded, nonblocking process lock prevents concurrent long deliveries
        # without retaining a SQLite writer or depending on an expiring lease.
        with self.db.maintenance_gate.writer_guard("notification.run_pending_schedules"), (
            self.settings.data_path / ".notifications.lock"
        ).open("a+b") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return summary
            for event, date_key in events.items():
                try:
                    summary[event] = self._run_scheduled_event(event, dt, date_key)
                except Exception as exc:
                    summary[event] = "failed"
                    logger.error("Notification schedule failed", extra={"data": {
                        "event_type": event, "error_type": type(exc).__name__,
                    }})
        return summary
