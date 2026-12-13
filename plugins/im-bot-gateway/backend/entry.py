"""IM Bot Gateway plugin backend: bidirectional Feishu/Telegram/Slack/Webhook command router."""

from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.sdk import PluginContext
from app.schemas.common import ok_response
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate, TaskPriority
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso, today_str

_LOCK = threading.RLock()
_TAG_RE = re.compile(r"#([A-Za-z0-9_\-\u4e00-\u9fa5]{1,30})")
_PRIO_RE = re.compile(r"\b(P[0-3])\b", re.IGNORECASE)
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


class SimulateRequest(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


class BotLogBatchReq(BaseModel):
    action: Literal["delete"]
    log_ids: list[str] = Field(default_factory=list)


def _logs_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "bot_logs.json"


def _load_logs(ctx: PluginContext) -> list[dict[str, Any]]:
    p = _logs_path(ctx)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _append_log(ctx: PluginContext, item: dict[str, Any]) -> None:
    with _LOCK:
        items = _load_logs(ctx)
        items.insert(0, item)
        atomic_write_text(_logs_path(ctx), json.dumps(items[:60], ensure_ascii=False, indent=2))


def _extract_message_text(payload: dict[str, Any]) -> tuple[str, str]:
    """Detect platform (feishu/telegram/slack/generic) and extract command text."""
    # Feishu v2 / v1 event
    event = payload.get("event")
    if isinstance(event, dict):
        msg = event.get("message")
        if isinstance(msg, dict) and msg.get("content"):
            raw_content = msg.get("content")
            if isinstance(raw_content, str):
                try:
                    parsed = json.loads(raw_content)
                    txt = str(parsed.get("text") or "").strip()
                except Exception:
                    txt = raw_content.strip()
            else:
                txt = str(raw_content).strip()
            return "feishu", txt

    # Telegram update
    tg_msg = payload.get("message")
    if isinstance(tg_msg, dict) and tg_msg.get("text"):
        return "telegram", str(tg_msg["text"]).strip()

    # Generic / Slack
    for key in ("text", "content", "command"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return "webhook", val.strip()

    return "webhook", ""


def handle_bot_payload(ctx: PluginContext, payload: dict[str, Any]) -> dict[str, Any]:
    # Feishu URL verification handshake
    if payload.get("type") == "url_verification" and payload.get("challenge"):
        return {"_raw_response": {"challenge": str(payload["challenge"])}}

    platform, raw_text = _extract_message_text(payload)
    # Strip @BotMention prefix if present
    clean_text = re.sub(r"^@\S+\s+", "", raw_text).strip()
    ts = now_iso(ctx.settings.tz)

    if not clean_text or clean_text.lower().startswith("/help"):
        reply = (
            "🤖 Worklog 机器人可用指令：\n"
            "• `/note 内容 #标签` — 写入一条工作记录\n"
            "• `/inbox 内容` — 快速投递碎片到收件箱\n"
            "• `/todo 标题 [P0-P3] [YYYY-MM-DD]` — 新建待办任务\n"
            "• `/ask 问题` — 提问个人知识库 (RAG)\n"
            "• `/today` — 查看未完成与今日任务"
        )
        res = {"platform": platform, "command": "/help", "reply": reply, "entity_id": None}
        _append_log(ctx, {"id": str(uuid.uuid4())[:10], **res, "input": clean_text, "created_at": ts})
        return res

    lower = clean_text.lower()
    if lower.startswith(("/note ", "/inbox ")):
        is_inbox = lower.startswith("/inbox ")
        body = clean_text.split(" ", 1)[1].strip() if " " in clean_text else ""
        tags = _TAG_RE.findall(body)
        title = body.splitlines()[0][:60] if not is_inbox else ""
        created = ctx.records.create_record(
            RecordCreate(
                type="inbox" if is_inbox else "note",
                title=title,
                content=body,
                tags=tags or ["IM机器人"],
                status="inbox" if is_inbox else "active",
                source="inbox",
            )
        )
        res = {
            "platform": platform,
            "command": "/inbox" if is_inbox else "/note",
            "entity_type": "record",
            "entity_id": created["id"],
            "reply": f"✅ 已存入{'收件箱' if is_inbox else '工作记录'}：《{created.get('title') or created['id'][:8]}》",
        }
        _append_log(ctx, {"id": str(uuid.uuid4())[:10], **res, "input": clean_text, "created_at": ts})
        return res

    if lower.startswith("/todo "):
        rest = clean_text.split(" ", 1)[1].strip() if " " in clean_text else ""
        prio_m = _PRIO_RE.search(rest)
        priority: TaskPriority = prio_m.group(1).upper() if prio_m else "P2"  # type: ignore[assignment]
        date_m = _DATE_RE.search(rest)
        due_date = date_m.group(1) if date_m else None
        title = _PRIO_RE.sub("", _DATE_RE.sub("", rest)).strip() or "IM 待办任务"
        created = ctx.tasks.create_task(TaskCreate(title=title, priority=priority, due_date=due_date))
        res = {
            "platform": platform,
            "command": "/todo",
            "entity_type": "task",
            "entity_id": created["id"],
            "reply": f"✅ 已创建任务 [{priority}]：《{created['title']}》" + (f" (截止 {due_date})" if due_date else ""),
        }
        _append_log(ctx, {"id": str(uuid.uuid4())[:10], **res, "input": clean_text, "created_at": ts})
        return res

    if lower.startswith("/ask "):
        question = clean_text.split(" ", 1)[1].strip()
        if not bool(ctx.config.get("allow_rag_ask", True)):
            res = {"platform": platform, "command": "/ask", "entity_id": None, "reply": "⚠️ 当前配置已禁用机器人 RAG 问答"}
        else:
            rag = ctx.rag.ask(question)
            ans = str(rag.get("answer") or "未找到相关内容").strip()
            cits = rag.get("citations") or []
            cit_lines = "\n".join(f"- [{c.get('type')}] {c.get('title')}" for c in cits[:3])
            reply = f"💡 {ans}" + (f"\n\n📚 引用：\n{cit_lines}" if cit_lines else "")
            res = {"platform": platform, "command": "/ask", "entity_id": None, "reply": reply}
        _append_log(ctx, {"id": str(uuid.uuid4())[:10], **res, "input": clean_text, "created_at": ts})
        return res

    if lower.startswith("/today"):
        tasks, _ = ctx.tasks.list_tasks(scope="active", page=1, page_size=10)
        today_s = today_str(ctx.settings.tz)
        lines = [f"📅 今日 ({today_s}) 待办概览（共 {len(tasks)} 项活跃）："]
        for t in tasks[:6]:
            lines.append(f"- [{t['priority']}] {t['title']}" + (f" (截止 {t['due_date']})" if t.get("due_date") else ""))
        res = {"platform": platform, "command": "/today", "entity_id": None, "reply": "\n".join(lines)}
        _append_log(ctx, {"id": str(uuid.uuid4())[:10], **res, "input": clean_text, "created_at": ts})
        return res

    # Plain message fallback -> store as inbox
    created = ctx.records.create_record(
        RecordCreate(type="inbox", title="", content=clean_text, tags=["IM快讯"], status="inbox", source="inbox")
    )
    res = {
        "platform": platform,
        "command": "fallback_inbox",
        "entity_type": "record",
        "entity_id": created["id"],
        "reply": f"📥 已自动收录至收件箱：{clean_text[:50]}",
    }
    _append_log(ctx, {"id": str(uuid.uuid4())[:10], **res, "input": clean_text, "created_at": ts})
    return res


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()
    ctx.register_im_bot_handler(lambda payload: handle_bot_payload(ctx, payload))

    @router.get("/logs")
    def get_logs(q: str = "", platform: str = ""):
        items = _load_logs(ctx)
        kw = q.strip().lower()
        plat = platform.strip().lower()
        if kw:
            items = [
                x for x in items
                if kw in str(x.get("input", "")).lower()
                or kw in str(x.get("command", "")).lower()
                or kw in str(x.get("reply", "")).lower()
            ]
        if plat:
            items = [x for x in items if str(x.get("platform", "")).lower() == plat]
        return ok_response(
            {
                "items": items,
                "total": len(items),
                "webhook_endpoint": "/api/v1/ingest/bot-webhook",
            }
        )

    @router.post("/logs/batch")
    def batch_logs(payload: BotLogBatchReq):
        ids = {str(x).strip() for x in payload.log_ids if str(x).strip()}
        if not ids:
            raise AppError("E-1001", "请选择至少一条日志", status_code=400)
        with _LOCK:
            items = _load_logs(ctx)
            kept = [x for x in items if str(x.get("id", "")) not in ids]
            removed = len(items) - len(kept)
            atomic_write_text(_logs_path(ctx), json.dumps(kept, ensure_ascii=False, indent=2))
        return ok_response({"deleted": removed})

    @router.delete("/logs")
    def clear_logs():
        with _LOCK:
            _save_empty = []
            atomic_write_text(_logs_path(ctx), json.dumps(_save_empty))
        return ok_response({"cleared": True})

    @router.post("/simulate")
    def simulate(body: SimulateRequest):
        return ok_response(handle_bot_payload(ctx, body.payload))

    ctx.include_router(router)
