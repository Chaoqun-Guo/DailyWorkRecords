"""Automation Rules plugin: safe declarative If-Then rule engine with idempotency, dry-run, and scheduler."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, Query
from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate, KnowledgeUpdate
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import get_tz, now_dt, now_iso, today_str

_LOCK = threading.RLock()

TriggerType = Literal[
    "record_with_tag",
    "knowledge_with_tag",
    "task_overdue",
    "problem_open_stale",
]
ActionType = Literal[
    "create_task",
    "create_record",
    "create_knowledge",
    "mark_knowledge_status",
]

VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}
VALID_RECORD_TYPES = {"note", "log", "snippet", "meeting", "idea", "inbox"}
VALID_READING_STATUSES = {"unread", "reading", "read"}
VALID_KNOWLEDGE_TYPES = {"article", "memory"}


def _build_preset_templates() -> list[dict[str, Any]]:
    """Return the 3 built-in disabled preset templates."""
    return [
        {
            "id": "preset-todo-record-to-task",
            "name": "包含 #待办 标签的记录自动生成任务",
            "description": "当工作记录标题或标签包含「待办」时，自动创建 P1 任务并设定次日截止。",
            "enabled": False,
            "is_preset": True,
            "trigger_type": "record_with_tag",
            "trigger_param": {"tag_or_keyword": "待办"},
            "action_type": "create_task",
            "action_param": {
                "priority": "P1",
                "due_offset_days": 1,
                "title_prefix": "[待办记录] ",
            },
        },
        {
            "id": "preset-overdue-tasks-reminder",
            "name": "逾期任务自动生成当日提醒记录",
            "description": "巡检逾期未完成任务，每日最多生成一条汇总提醒日志，避免重复打扰。",
            "enabled": False,
            "is_preset": True,
            "trigger_type": "task_overdue",
            "trigger_param": {"max_items": 10},
            "action_type": "create_record",
            "action_param": {
                "record_type": "log",
                "tags": ["自动化提醒"],
                "title_template": "逾期任务提醒 ({date})",
            },
        },
        {
            "id": "preset-archive-record-to-knowledge",
            "name": "包含 #归档 标签的记录同步沉淀至知识库",
            "description": "当工作记录标题或标签包含「归档」时，自动同步其正文内容为知识库文章。",
            "enabled": False,
            "is_preset": True,
            "trigger_type": "record_with_tag",
            "trigger_param": {"tag_or_keyword": "归档"},
            "action_type": "create_knowledge",
            "action_param": {
                "reading_status": "unread",
                "tags": ["自动化归档"],
                "art_type": "article",
            },
        },
    ]


class RuleCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=400)
    enabled: bool = True
    trigger_type: TriggerType
    trigger_param: dict[str, Any] = Field(default_factory=dict)
    action_type: ActionType
    action_param: dict[str, Any] = Field(default_factory=dict)


class RulePatchRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=400)
    enabled: bool | None = None
    trigger_type: TriggerType | None = None
    trigger_param: dict[str, Any] | None = None
    action_type: ActionType | None = None
    action_param: dict[str, Any] | None = None


class RunRuleRequest(BaseModel):
    dry_run: bool = False


class RuleBatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1)
    action: Literal["enable", "disable", "run", "dry_run", "delete"]


def _clean_tags(raw: Any, default: list[str] | None = None) -> list[str]:
    if raw is None:
        return list(default or [])
    if isinstance(raw, str):
        parts = [p.strip().lstrip("#") for p in raw.replace("，", ",").split(",")]
        return [p for p in parts if p][:20]
    if isinstance(raw, list):
        out: list[str] = []
        seen: set[str] = set()
        for item in raw:
            val = str(item or "").strip().lstrip("#")
            if val and val not in seen:
                seen.add(val)
                out.append(val)
        return out[:20]
    return list(default or [])


def _normalize_trigger_param(trigger_type: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    param = dict(raw or {})
    if trigger_type in ("record_with_tag", "knowledge_with_tag"):
        kw = str(param.get("tag_or_keyword") or "").strip()
        if not kw:
            raise AppError("E-3001", "触发参数「标签或关键词」不能为空", status_code=400)
        if len(kw) > 100:
            raise AppError("E-3001", "触发关键词长度不能超过 100 字符", status_code=400)
        return {"tag_or_keyword": kw}
    if trigger_type == "task_overdue":
        try:
            max_items = int(param.get("max_items", 10))
        except (TypeError, ValueError) as exc:
            raise AppError("E-3001", "max_items 必须为整数", status_code=400) from exc
        if max_items < 0:
            raise AppError("E-3001", "max_items 不能小于 0", status_code=400)
        return {"max_items": max_items}
    if trigger_type == "problem_open_stale":
        try:
            stale_days = int(param.get("stale_days", 3))
        except (TypeError, ValueError) as exc:
            raise AppError("E-3001", "stale_days 必须为整数", status_code=400) from exc
        if stale_days < 1:
            raise AppError("E-3001", "stale_days 不能小于 1 天", status_code=400)
        return {"stale_days": stale_days}
    raise AppError("E-3001", f"不支持的触发器类型: {trigger_type}", status_code=400)


def _normalize_action_param(action_type: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    param = dict(raw or {})
    if action_type == "create_task":
        priority = str(param.get("priority") or "P1").upper()
        if priority not in VALID_PRIORITIES:
            raise AppError("E-3001", f"任务优先级不合法: {priority}", status_code=400)
        raw_offset = param.get("due_offset_days", 1)
        if raw_offset is None or raw_offset == "":
            due_offset: int | None = None
        else:
            try:
                due_offset = int(raw_offset)
            except (TypeError, ValueError) as exc:
                raise AppError("E-3001", "due_offset_days 必须为整数", status_code=400) from exc
            if due_offset < 0 or due_offset > 3650:
                raise AppError("E-3001", "due_offset_days 必须在 0~3650 之间", status_code=400)
        title_prefix = str(param.get("title_prefix") or "").strip()[:60]
        if title_prefix and not title_prefix.endswith(" "):
            title_prefix = title_prefix + " "
        return {
            "priority": priority,
            "due_offset_days": due_offset,
            "title_prefix": title_prefix,
        }
    if action_type == "create_record":
        rec_type = str(param.get("record_type") or "log").strip().lower()
        if rec_type not in VALID_RECORD_TYPES:
            raise AppError("E-3001", f"记录类型不合法: {rec_type}", status_code=400)
        tags = _clean_tags(param.get("tags"), default=["自动化提醒"])
        title_template = str(param.get("title_template") or "").strip()[:120]
        out: dict[str, Any] = {"record_type": rec_type, "tags": tags}
        if title_template:
            out["title_template"] = title_template
        return out
    if action_type == "create_knowledge":
        reading_status = str(param.get("reading_status") or "unread").strip().lower()
        if reading_status not in VALID_READING_STATUSES:
            raise AppError("E-3001", f"阅读状态不合法: {reading_status}", status_code=400)
        art_type = str(param.get("art_type") or "article").strip().lower()
        if art_type not in VALID_KNOWLEDGE_TYPES:
            art_type = "article"
        tags = _clean_tags(param.get("tags"), default=[])
        return {
            "reading_status": reading_status,
            "tags": tags,
            "art_type": art_type,
        }
    if action_type == "mark_knowledge_status":
        reading_status = str(param.get("reading_status") or "read").strip().lower()
        if reading_status not in VALID_READING_STATUSES:
            raise AppError("E-3001", f"阅读状态不合法: {reading_status}", status_code=400)
        return {"reading_status": reading_status}
    raise AppError("E-3001", f"不支持的动作类型: {action_type}", status_code=400)


def _validate_rule_combination(trigger_type: str, action_type: str) -> None:
    if action_type == "mark_knowledge_status" and trigger_type != "knowledge_with_tag":
        raise AppError(
            "E-3001",
            "动作「更新知识阅读状态」仅支持与「知识文档标签/关键词触发」配合使用",
            status_code=400,
        )


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def _ensure_rules_seeded(ctx: PluginContext) -> list[dict[str, Any]]:
    rules_path = ctx.data_dir / "rules.json"
    with _LOCK:
        if not rules_path.is_file():
            ts = now_iso(ctx.settings.tz)
            seeded = []
            for tpl in _build_preset_templates():
                seeded.append(
                    {
                        **tpl,
                        "created_at": ts,
                        "updated_at": ts,
                        "last_run_at": None,
                        "run_count": 0,
                        "last_matched_count": 0,
                    }
                )
            _write_json(rules_path, seeded)
            return seeded
        data = _read_json(rules_path, [])
        return data if isinstance(data, list) else []


def _load_fired(ctx: PluginContext) -> dict[str, Any]:
    data = _read_json(ctx.data_dir / "fired.json", {})
    return data if isinstance(data, dict) else {}


def _save_fired(ctx: PluginContext, fired: dict[str, Any]) -> None:
    _write_json(ctx.data_dir / "fired.json", fired)


def _load_logs(ctx: PluginContext) -> list[dict[str, Any]]:
    data = _read_json(ctx.data_dir / "logs.json", [])
    return data if isinstance(data, list) else []


def _append_log(ctx: PluginContext, entry: dict[str, Any]) -> None:
    with _LOCK:
        logs = _load_logs(ctx)
        logs.insert(0, entry)
        _write_json(ctx.data_dir / "logs.json", logs)


def _matches_tag_or_keyword(tags: list[str], title: str, keyword: str) -> bool:
    needle = keyword.strip().lstrip("#").lower()
    if not needle:
        return False
    for t in tags or []:
        t_norm = str(t or "").strip().lstrip("#").lower()
        if t_norm == needle or needle in t_norm:
            return True
    title_low = str(title or "").lower()
    return needle in title_low or f"#{needle}" in title_low


def _list_all_records(ctx: PluginContext) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    page = 1
    while True:
        items, total = ctx.records.list_records(page=page, page_size=100)
        if not items:
            break
        collected.extend(items)
        if len(collected) >= total:
            break
        page += 1
    return collected


def _list_all_articles(ctx: PluginContext) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    page = 1
    while True:
        items, total = ctx.knowledge.list_articles(page=page, page_size=100)
        if not items:
            break
        collected.extend(items)
        if len(collected) >= total:
            break
        page += 1
    return collected


def _list_open_problems(ctx: PluginContext) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for st in ("open", "investigating"):
        page = 1
        while True:
            items, total = ctx.problems.list_problems(status=st, page=page, page_size=100)
            if not items:
                break
            collected.extend(items)
            if len(items) < 100 or page * 100 >= total:
                break
            page += 1
    return collected


def _parse_dt_safe(raw: str | None, tz_name: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    tz = get_tz(tz_name)
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt
    except ValueError:
        pass
    try:
        d = datetime.strptime(text[:10], "%Y-%m-%d").date()
        return datetime(d.year, d.month, d.day, tzinfo=tz)
    except ValueError:
        return None


def _evaluate_trigger(
    ctx: PluginContext,
    rule: dict[str, Any],
    fired_map: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """Evaluate a rule's trigger condition without mutating anything.

    Returns (pending_matches, already_fired_count).
    """
    rule_id = rule["id"]
    ttype = rule["trigger_type"]
    tparam = rule.get("trigger_param") or {}
    pending: list[dict[str, Any]] = []
    already_fired = 0

    if ttype == "record_with_tag":
        kw = str(tparam.get("tag_or_keyword") or "").strip()
        if not kw:
            return [], 0
        for rec in _list_all_records(ctx):
            if _matches_tag_or_keyword(rec.get("tags") or [], rec.get("title") or "", kw):
                fkey = f"record_with_tag:{rule_id}:{rec['id']}"
                if fkey in fired_map:
                    already_fired += 1
                    continue
                pending.append(
                    {
                        "fired_key": fkey,
                        "entity_type": "record",
                        "entity_id": rec["id"],
                        "title": (rec.get("title") or "").strip() or f"工作记录 ({rec.get('record_date') or ''})",
                        "subtitle": f"记录 · {', '.join(rec.get('tags') or []) or '无标签'}",
                        "href": f"#/notes/{rec['id']}",
                        "raw": rec,
                    }
                )
        return pending, already_fired

    if ttype == "knowledge_with_tag":
        kw = str(tparam.get("tag_or_keyword") or "").strip()
        if not kw:
            return [], 0
        for art in _list_all_articles(ctx):
            if _matches_tag_or_keyword(art.get("tags") or [], art.get("title") or "", kw):
                fkey = f"knowledge_with_tag:{rule_id}:{art['id']}"
                if fkey in fired_map:
                    already_fired += 1
                    continue
                pending.append(
                    {
                        "fired_key": fkey,
                        "entity_type": "knowledge",
                        "entity_id": art["id"],
                        "title": art.get("title") or "未命名知识文档",
                        "subtitle": f"知识库 ({art.get('reading_status', 'unread')}) · {', '.join(art.get('tags') or []) or '无标签'}",
                        "href": f"#/knowledge/{art['id']}",
                        "raw": art,
                    }
                )
        return pending, already_fired

    if ttype == "task_overdue":
        max_items = int(tparam.get("max_items", 10))
        overdue = ctx.tasks.list_overdue()
        if not overdue:
            return [], 0
        today = today_str(ctx.settings.tz)
        fkey = f"task_overdue:{rule_id}:{today}"
        if fkey in fired_map:
            return [], 1
        sliced = overdue[:max_items] if max_items > 0 else overdue
        pending.append(
            {
                "fired_key": fkey,
                "entity_type": "task_batch",
                "entity_id": today,
                "title": f"今日逾期任务汇总（共 {len(overdue)} 项，纳入 {len(sliced)} 项）",
                "subtitle": " · ".join(t.get("title", "") for t in sliced[:3]),
                "href": "#/tasks",
                "raw": {"date": today, "total_overdue": len(overdue), "tasks": sliced},
            }
        )
        return pending, 0

    if ttype == "problem_open_stale":
        stale_days = max(1, int(tparam.get("stale_days", 3)))
        now = now_dt(ctx.settings.tz)
        cutoff = now - timedelta(days=stale_days)
        for prob in _list_open_problems(ctx):
            created_dt = _parse_dt_safe(prob.get("created_at"), ctx.settings.tz)
            if created_dt is None or created_dt > cutoff:
                continue
            fkey = f"problem_open_stale:{rule_id}:{prob['id']}"
            if fkey in fired_map:
                already_fired += 1
                continue
            age_days = max(stale_days, int((now - created_dt).total_seconds() // 86400))
            pending.append(
                {
                    "fired_key": fkey,
                    "entity_type": "problem",
                    "entity_id": prob["id"],
                    "title": prob.get("title") or "未命名问题",
                    "subtitle": f"问题 ({prob.get('status')}/{prob.get('severity')}) · 已滞留 {age_days} 天",
                    "href": f"#/problems/{prob['id']}",
                    "raw": {**prob, "age_days": age_days},
                }
            )
        return pending, already_fired

    return [], 0


def _build_action_payload_text(ctx: PluginContext, match: dict[str, Any]) -> tuple[str, str, str | None, list[str]]:
    """Return (title, markdown_content, project_id, source_tags) for a matched trigger item."""
    etype = match["entity_type"]
    raw = match["raw"]

    if etype == "record":
        rec_id = match["entity_id"]
        try:
            full = ctx.records.get_record(rec_id)
        except AppError:
            full = raw
        title = (full.get("title") or "").strip() or f"工作记录 ({full.get('record_date') or ''})"
        body = (full.get("content") or full.get("excerpt") or "").strip()
        content = f"{body}\n\n---\n来源工作记录：`{title}` (`{rec_id}`)" if body else f"来源工作记录：`{title}` (`{rec_id}`)"
        return title, content, full.get("project_id"), list(full.get("tags") or [])

    if etype == "knowledge":
        art_id = match["entity_id"]
        try:
            full = ctx.knowledge.get_article(art_id)
        except AppError:
            full = raw
        title = full.get("title") or "未命名知识文档"
        body = (full.get("content") or "").strip()
        content = f"{body}\n\n---\n来源知识文档：[[{title}]] (`{art_id}`)" if body else f"来源知识文档：[[{title}]] (`{art_id}`)"
        return title, content, full.get("project_id"), list(full.get("tags") or [])

    if etype == "problem":
        prob_id = match["entity_id"]
        try:
            full = ctx.problems.get_problem(prob_id)
        except AppError:
            full = raw
        title = full.get("title") or "未命名问题"
        age_days = raw.get("age_days", "")
        phenomenon = (full.get("phenomenon") or "").strip()
        root_cause = (full.get("root_cause") or "").strip()
        parts = [
            f"- 状态：{full.get('status')} · 严重度：{full.get('severity')} · 已滞留：{age_days} 天",
        ]
        if phenomenon:
            parts.append(f"### 现象描述\n{phenomenon}")
        if root_cause:
            parts.append(f"### 已知根因\n{root_cause}")
        parts.append(f"---\n来源问题记录：[[{title}]] (`{prob_id}`)")
        return title, "\n\n".join(parts), full.get("project_id"), []

    if etype == "task_batch":
        date_s = raw.get("date") or today_str(ctx.settings.tz)
        tasks = raw.get("tasks") or []
        total_overdue = raw.get("total_overdue", len(tasks))
        lines = [
            f"今日（{date_s}）共检测到 **{total_overdue}** 项逾期未完成任务（本次汇总 {len(tasks)} 项）：",
            "",
        ]
        for idx, t in enumerate(tasks, start=1):
            due = t.get("due_date") or "-"
            prio = t.get("priority") or "P2"
            proj = f" [{t['project_name']}]" if t.get("project_name") else ""
            lines.append(f"{idx}. **[{prio}]** {t.get('title', '未命名任务')}{proj}（原定截止：{due}，状态：{t.get('status')}）")
        lines.append("")
        lines.append("请尽快评估优先级并更新任务进度或调整截止日期。")
        return f"逾期任务提醒 ({date_s})", "\n".join(lines), None, []

    return match["title"], match.get("subtitle") or "", None, []


def _execute_action(
    ctx: PluginContext,
    rule: dict[str, Any],
    match: dict[str, Any],
) -> dict[str, Any]:
    """Execute the configured action on a single matched item and return execution metadata."""
    atype = rule["action_type"]
    aparam = rule.get("action_param") or {}
    base_title, body_md, project_id, source_tags = _build_action_payload_text(ctx, match)

    if atype == "create_task":
        priority = str(aparam.get("priority") or "P1").upper()
        if priority not in VALID_PRIORITIES:
            priority = "P1"
        due_offset = aparam.get("due_offset_days", 1)
        due_date: str | None = None
        if due_offset is not None and due_offset != "":
            due_date = (now_dt(ctx.settings.tz).date() + timedelta(days=int(due_offset))).isoformat()
        prefix = str(aparam.get("title_prefix") or "")
        task_title = f"{prefix}{base_title}".strip()[:200]
        created = ctx.tasks.create_task(
            TaskCreate(
                title=task_title,
                description=f"由自动化规则「{rule['name']}」自动创建",
                content=body_md,
                project_id=project_id,
                priority=priority,  # type: ignore[arg-type]
                due_date=due_date,
            )
        )
        return {
            "target": "task",
            "id": created["id"],
            "title": created["title"],
            "href": f"#/tasks/{created['id']}",
        }

    if atype == "create_record":
        rec_type = str(aparam.get("record_type") or "log").lower()
        if rec_type not in VALID_RECORD_TYPES:
            rec_type = "log"
        tags = _clean_tags(aparam.get("tags"), default=["自动化提醒"])
        tpl = str(aparam.get("title_template") or "").strip()
        if tpl:
            rec_title = tpl.replace("{date}", today_str(ctx.settings.tz)).replace("{title}", base_title)[:200]
        else:
            rec_title = f"[自动记录] {base_title}"[:200]
        created = ctx.records.create_record(
            RecordCreate(
                title=rec_title,
                content=body_md,
                type=rec_type,  # type: ignore[arg-type]
                project_id=project_id,
                tags=tags,
                source="manual",
            )
        )
        return {
            "target": "record",
            "id": created["id"],
            "title": created.get("title") or rec_title,
            "href": f"#/notes/{created['id']}",
        }

    if atype == "create_knowledge":
        reading_status = str(aparam.get("reading_status") or "unread").lower()
        if reading_status not in VALID_READING_STATUSES:
            reading_status = "unread"
        art_type = str(aparam.get("art_type") or "article").lower()
        if art_type not in VALID_KNOWLEDGE_TYPES:
            art_type = "article"
        extra_tags = _clean_tags(aparam.get("tags"), default=[])
        merged_tags = _clean_tags(source_tags + extra_tags)
        created = ctx.knowledge.create_article(
            KnowledgeCreate(
                type=art_type,  # type: ignore[arg-type]
                title=base_title[:200],
                content=body_md,
                project_id=project_id,
                reading_status=reading_status,  # type: ignore[arg-type]
                tags=merged_tags,
            )
        )
        return {
            "target": "knowledge",
            "id": created["id"],
            "title": created["title"],
            "href": f"#/knowledge/{created['id']}",
        }

    if atype == "mark_knowledge_status":
        if match["entity_type"] != "knowledge":
            raise AppError("E-3001", "当前匹配实体不是知识文档，无法更新阅读状态", status_code=400)
        reading_status = str(aparam.get("reading_status") or "read").lower()
        if reading_status not in VALID_READING_STATUSES:
            reading_status = "read"
        updated = ctx.knowledge.update_article(
            match["entity_id"],
            KnowledgeUpdate(reading_status=reading_status),  # type: ignore[arg-type]
        )
        return {
            "target": "knowledge",
            "id": updated["id"],
            "title": updated["title"],
            "reading_status": reading_status,
            "href": f"#/knowledge/{updated['id']}",
        }

    raise AppError("E-3001", f"未知动作类型: {atype}", status_code=400)


def _describe_planned_action(rule: dict[str, Any], match: dict[str, Any]) -> str:
    atype = rule["action_type"]
    aparam = rule.get("action_param") or {}
    if atype == "create_task":
        prio = aparam.get("priority", "P1")
        offset = aparam.get("due_offset_days", 1)
        due_txt = f"+{offset}天截止" if offset is not None else "无截止日"
        return f"创建任务 [{prio} · {due_txt}]：{aparam.get('title_prefix', '')}{match['title']}"
    if atype == "create_record":
        rtype = aparam.get("record_type", "log")
        tags = ", ".join(aparam.get("tags") or [])
        return f"生成 {rtype} 记录（标签：{tags or '无'}）：{match['title']}"
    if atype == "create_knowledge":
        status = aparam.get("reading_status", "unread")
        return f"沉淀知识文档（状态：{status}）：{match['title']}"
    if atype == "mark_knowledge_status":
        status = aparam.get("reading_status", "read")
        return f"标记知识文档阅读状态为「{status}」：{match['title']}"
    return atype


def _run_single_rule(
    ctx: PluginContext,
    rule_id: str,
    *,
    dry_run: bool = False,
    source: str = "manual",
) -> dict[str, Any]:
    with _LOCK:
        rules = _ensure_rules_seeded(ctx)
        rule = next((r for r in rules if r["id"] == rule_id), None)
        if not rule:
            raise AppError("E-2001", f"自动化规则不存在: {rule_id}", status_code=404)
        fired_map = _load_fired(ctx)
        pending, already_fired = _evaluate_trigger(ctx, rule, fired_map)

        if dry_run:
            preview_matches = [
                {
                    "entity_type": m["entity_type"],
                    "entity_id": m["entity_id"],
                    "title": m["title"],
                    "subtitle": m["subtitle"],
                    "href": m["href"],
                    "planned_action": _describe_planned_action(rule, m),
                }
                for m in pending
            ]
            summary = (
                f"试运行命中 {len(preview_matches)} 项（已去重跳过 {already_fired} 项），未写入数据库"
                if preview_matches
                else f"试运行未命中待处理项（已去重跳过 {already_fired} 项）"
            )
            return {
                "dry_run": True,
                "rule_id": rule["id"],
                "rule_name": rule["name"],
                "trigger_type": rule["trigger_type"],
                "action_type": rule["action_type"],
                "matched_count": len(preview_matches),
                "already_fired_count": already_fired,
                "actions_executed": 0,
                "matches": preview_matches,
                "summary": summary,
            }

        ts = now_iso(ctx.settings.tz)
        executed_items: list[dict[str, Any]] = []
        errors: list[str] = []

        for m in pending:
            try:
                created_meta = _execute_action(ctx, rule, m)
                executed_items.append(created_meta)
                fired_map[m["fired_key"]] = {
                    "fired_at": ts,
                    "rule_id": rule_id,
                    "entity_type": m["entity_type"],
                    "entity_id": m["entity_id"],
                }
                # Prevent self-triggering loops when a rule creates an entity of the same domain it watches
                if rule["trigger_type"] == "record_with_tag" and created_meta.get("target") == "record":
                    fired_map[f"record_with_tag:{rule_id}:{created_meta['id']}"] = {
                        "fired_at": ts,
                        "rule_id": rule_id,
                        "entity_type": "record",
                        "entity_id": created_meta["id"],
                        "self_guard": True,
                    }
                elif rule["trigger_type"] == "knowledge_with_tag" and created_meta.get("target") == "knowledge":
                    fired_map[f"knowledge_with_tag:{rule_id}:{created_meta['id']}"] = {
                        "fired_at": ts,
                        "rule_id": rule_id,
                        "entity_type": "knowledge",
                        "entity_id": created_meta["id"],
                        "self_guard": True,
                    }
            except Exception as exc:
                errors.append(f"{m['title']}: {exc}")

        if executed_items:
            _save_fired(ctx, fired_map)

        # Update rule execution metadata
        for idx, r in enumerate(rules):
            if r["id"] == rule_id:
                r["last_run_at"] = ts
                r["run_count"] = int(r.get("run_count") or 0) + 1
                r["last_matched_count"] = len(pending)
                rules[idx] = r
                rule = r
                break
        _write_json(ctx.data_dir / "rules.json", rules)

        summary = f"命中 {len(pending)} 项，成功执行 {len(executed_items)} 次动作"
        if already_fired:
            summary += f"，跳过已触发 {already_fired} 项"
        if errors:
            summary += f"，失败 {len(errors)} 项"

        log_entry = {
            "id": str(uuid.uuid4()),
            "timestamp": ts,
            "source": source,
            "rule_id": rule["id"],
            "rule_name": rule["name"],
            "trigger_type": rule["trigger_type"],
            "action_type": rule["action_type"],
            "matched_count": len(pending),
            "actions_executed": len(executed_items),
            "already_fired_count": already_fired,
            "summary": summary,
            "details": executed_items[:20],
            "errors": errors[:10],
        }
        _append_log(ctx, log_entry)

        return {
            "dry_run": False,
            "rule": rule,
            "rule_id": rule["id"],
            "rule_name": rule["name"],
            "trigger_type": rule["trigger_type"],
            "action_type": rule["action_type"],
            "matched_count": len(pending),
            "already_fired_count": already_fired,
            "actions_executed": len(executed_items),
            "executed_items": executed_items,
            "errors": errors,
            "summary": summary,
            "log": log_entry,
        }


def _run_all_enabled_rules(
    ctx: PluginContext,
    *,
    dry_run: bool = False,
    source: str = "manual",
) -> dict[str, Any]:
    with _LOCK:
        rules = _ensure_rules_seeded(ctx)
        enabled_ids = [r["id"] for r in rules if r.get("enabled")]

    results: list[dict[str, Any]] = []
    total_matched = 0
    total_actions = 0
    for rid in enabled_ids:
        res = _run_single_rule(ctx, rid, dry_run=dry_run, source=source)
        results.append(res)
        total_matched += int(res.get("matched_count") or 0)
        total_actions += int(res.get("actions_executed") or 0)

    return {
        "dry_run": dry_run,
        "rules_evaluated": len(enabled_ids),
        "total_matched": total_matched,
        "total_actions": total_actions,
        "results": results,
    }


def register(ctx: PluginContext) -> None:
    """Register automation-rules plugin routes and background scheduler."""
    router = ctx.create_router()
    _ensure_rules_seeded(ctx)

    @router.get("/rules")
    def list_rules(
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        q: str = Query(default=""),
        enabled: str = Query(default=""),
        source_kind: str = Query(default=""),
        trigger_type: str = Query(default=""),
        action_type: str = Query(default=""),
        sort: str = Query(default="default"),
    ) -> dict[str, Any]:
        with _LOCK:
            rules = _ensure_rules_seeded(ctx)
            logs = _load_logs(ctx)
            fired = _load_fired(ctx)

        filtered = list(rules)
        en_clean = enabled.strip().lower()
        if en_clean in {"true", "1", "enabled"}:
            filtered = [r for r in filtered if bool(r.get("enabled"))]
        elif en_clean in {"false", "0", "disabled"}:
            filtered = [r for r in filtered if not bool(r.get("enabled"))]

        sk_clean = source_kind.strip().lower()
        if sk_clean == "preset":
            filtered = [r for r in filtered if bool(r.get("is_preset"))]
        elif sk_clean == "custom":
            filtered = [r for r in filtered if not bool(r.get("is_preset"))]

        if trigger_type.strip():
            tw = trigger_type.strip()
            filtered = [r for r in filtered if r.get("trigger_type") == tw]

        if action_type.strip():
            aw = action_type.strip()
            filtered = [r for r in filtered if r.get("action_type") == aw]

        if q.strip():
            ql = q.strip().lower()

            def _matches_q(r: dict[str, Any]) -> bool:
                parts = [
                    str(r.get("name") or ""),
                    str(r.get("description") or ""),
                    str(r.get("trigger_type") or ""),
                    str(r.get("action_type") or ""),
                    json.dumps(r.get("trigger_param") or {}, ensure_ascii=False),
                    json.dumps(r.get("action_param") or {}, ensure_ascii=False),
                ]
                return any(ql in p.lower() for p in parts)

            filtered = [r for r in filtered if _matches_q(r)]

        sort_clean = sort.strip().lower()
        if sort_clean == "-updated_at":
            filtered.sort(key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True)
        elif sort_clean == "-run_count":
            filtered.sort(key=lambda r: (int(r.get("run_count") or 0), str(r.get("last_run_at") or "")), reverse=True)
        elif sort_clean == "-last_run_at":
            filtered.sort(key=lambda r: str(r.get("last_run_at") or ""), reverse=True)
        elif sort_clean == "name":
            filtered.sort(key=lambda r: str(r.get("name") or "").lower())

        total_logs = len(logs)
        start = (page - 1) * page_size
        end = start + page_size
        total_runs = sum(int(r.get("run_count") or 0) for r in rules)
        return ok_response({
            "rules": filtered,
            "total_filtered": len(filtered),
            "presets": _build_preset_templates(),
            "stats": {
                "total_rules": len(rules),
                "enabled_rules": sum(1 for r in rules if r.get("enabled")),
                "total_runs": total_runs,
                "total_fired_keys": len(fired),
            },
            "logs_page": {
                "items": logs[start:end],
                "total": total_logs,
                "page": page,
                "page_size": page_size,
            },
            "engine_config": {
                "poll_interval_minutes": int(ctx.config.get("poll_interval_minutes", 15) or 15),
                "enabled_engine": bool(ctx.config.get("enabled_engine", True)),
                "realtime_event_bus": bool(ctx.config.get("realtime_event_bus", False)),
            },
        })

    @router.get("/logs")
    def list_logs(
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
        rule_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        with _LOCK:
            logs = _load_logs(ctx)
        if rule_id:
            logs = [entry for entry in logs if entry.get("rule_id") == rule_id]
        total = len(logs)
        start = (page - 1) * page_size
        end = start + page_size
        return ok_response({
            "items": logs[start:end],
            "total": total,
            "page": page,
            "page_size": page_size,
        })

    @router.post("/rules")
    def create_rule(req: RuleCreateRequest) -> dict[str, Any]:
        _validate_rule_combination(req.trigger_type, req.action_type)
        tparam = _normalize_trigger_param(req.trigger_type, req.trigger_param)
        aparam = _normalize_action_param(req.action_type, req.action_param)
        ts = now_iso(ctx.settings.tz)
        new_rule = {
            "id": f"rule-{uuid.uuid4().hex[:10]}",
            "name": req.name.strip(),
            "description": req.description.strip(),
            "enabled": bool(req.enabled),
            "is_preset": False,
            "trigger_type": req.trigger_type,
            "trigger_param": tparam,
            "action_type": req.action_type,
            "action_param": aparam,
            "created_at": ts,
            "updated_at": ts,
            "last_run_at": None,
            "run_count": 0,
            "last_matched_count": 0,
        }
        with _LOCK:
            rules = _ensure_rules_seeded(ctx)
            rules.insert(0, new_rule)
            _write_json(ctx.data_dir / "rules.json", rules)
        return ok_response({"rule": new_rule}, message="自动化规则已创建")

    @router.patch("/rules/{rule_id}")
    def update_rule(rule_id: str, req: RulePatchRequest) -> dict[str, Any]:
        with _LOCK:
            rules = _ensure_rules_seeded(ctx)
            idx = next((i for i, r in enumerate(rules) if r["id"] == rule_id), None)
            if idx is None:
                raise AppError("E-2001", f"自动化规则不存在: {rule_id}", status_code=404)
            current = dict(rules[idx])

            new_trigger = req.trigger_type or current["trigger_type"]
            new_action = req.action_type or current["action_type"]
            _validate_rule_combination(new_trigger, new_action)

            raw_tparam = req.trigger_param if req.trigger_param is not None else (
                {} if req.trigger_type and req.trigger_type != current["trigger_type"] else current.get("trigger_param")
            )
            raw_aparam = req.action_param if req.action_param is not None else (
                {} if req.action_type and req.action_type != current["action_type"] else current.get("action_param")
            )

            current["trigger_type"] = new_trigger
            current["action_type"] = new_action
            current["trigger_param"] = _normalize_trigger_param(new_trigger, raw_tparam)
            current["action_param"] = _normalize_action_param(new_action, raw_aparam)

            if req.name is not None:
                current["name"] = req.name.strip()
            if req.description is not None:
                current["description"] = req.description.strip()
            if req.enabled is not None:
                current["enabled"] = bool(req.enabled)
            current["updated_at"] = now_iso(ctx.settings.tz)

            rules[idx] = current
            _write_json(ctx.data_dir / "rules.json", rules)
        return ok_response({"rule": current}, message="自动化规则已更新")

    @router.delete("/rules/{rule_id}")
    def delete_rule(rule_id: str) -> dict[str, Any]:
        with _LOCK:
            rules = _ensure_rules_seeded(ctx)
            next_rules = [r for r in rules if r["id"] != rule_id]
            if len(next_rules) == len(rules):
                raise AppError("E-2001", f"自动化规则不存在: {rule_id}", status_code=404)
            _write_json(ctx.data_dir / "rules.json", next_rules)
            # Clean up fired ledger entries belonging to this deleted rule
            fired = _load_fired(ctx)
            cleaned = {k: v for k, v in fired.items() if (v or {}).get("rule_id") != rule_id}
            if len(cleaned) != len(fired):
                _save_fired(ctx, cleaned)
        return ok_response({"deleted": True, "id": rule_id}, message="自动化规则已删除")

    @router.post("/rules/batch")
    def batch_rules(req: RuleBatchRequest) -> dict[str, Any]:
        want_ids = [str(rid).strip() for rid in req.ids if str(rid).strip()]
        want_set = set(want_ids)
        if not want_set:
            raise AppError("E-3001", "请至少选择一条自动化规则", status_code=400)

        if req.action in {"run", "dry_run"}:
            with _LOCK:
                rules = _ensure_rules_seeded(ctx)
                ordered_ids = [r["id"] for r in rules if r["id"] in want_set]
            if not ordered_ids:
                raise AppError("E-2001", "未找到选中的自动化规则", status_code=404)
            is_dry = req.action == "dry_run"
            results: list[dict[str, Any]] = []
            total_matched = 0
            total_actions = 0
            for rid in ordered_ids:
                res = _run_single_rule(ctx, rid, dry_run=is_dry, source="manual")
                results.append(res)
                total_matched += int(res.get("matched_count") or 0)
                total_actions += int(res.get("actions_executed") or 0)
            return ok_response(
                {
                    "action": req.action,
                    "dry_run": is_dry,
                    "affected": len(ordered_ids),
                    "rules_evaluated": len(ordered_ids),
                    "total_matched": total_matched,
                    "total_actions": total_actions,
                    "results": results,
                },
                message=(
                    f"已完成 {len(ordered_ids)} 条规则试运行预览"
                    if is_dry
                    else f"已批量执行 {len(ordered_ids)} 条规则"
                ),
            )

        with _LOCK:
            rules = _ensure_rules_seeded(ctx)
            ts = now_iso(ctx.settings.tz)
            affected = 0
            if req.action == "delete":
                kept = [r for r in rules if r["id"] not in want_set]
                affected = len(rules) - len(kept)
                _write_json(ctx.data_dir / "rules.json", kept)
                fired = _load_fired(ctx)
                cleaned = {k: v for k, v in fired.items() if (v or {}).get("rule_id") not in want_set}
                if len(cleaned) != len(fired):
                    _save_fired(ctx, cleaned)
            else:
                enable_flag = req.action == "enable"
                for rule in rules:
                    if rule["id"] in want_set:
                        rule["enabled"] = enable_flag
                        rule["updated_at"] = ts
                        affected += 1
                _write_json(ctx.data_dir / "rules.json", rules)

        label_map = {"enable": "启用", "disable": "停用", "delete": "删除"}
        return ok_response(
            {"affected": affected, "action": req.action},
            message=f"已批量{label_map[req.action]} {affected} 条规则",
        )

    @router.post("/rules/{rule_id}/run")
    def run_rule(
        rule_id: str,
        dry_run: bool | None = Query(default=None),
        body: RunRuleRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        is_dry = bool(dry_run) if dry_run is not None else bool(body.dry_run if body else False)
        return ok_response(_run_single_rule(ctx, rule_id, dry_run=is_dry, source="manual"))

    @router.post("/run-all")
    def run_all_rules(
        dry_run: bool | None = Query(default=None),
        body: RunRuleRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        is_dry = bool(dry_run) if dry_run is not None else bool(body.dry_run if body else False)
        return ok_response(_run_all_enabled_rules(ctx, dry_run=is_dry, source="manual"))

    def _scheduled_eval() -> None:
        if not ctx.is_enabled():
            return
        if not bool(ctx.config.get("enabled_engine", True)):
            return
        _run_all_enabled_rules(ctx, dry_run=False, source="scheduler")

    def _on_core_event(_topic: str, _payload: dict[str, Any]) -> None:
        if not ctx.is_enabled() or not bool(ctx.config.get("enabled_engine", True)):
            return
        if not bool(ctx.config.get("realtime_event_bus", False)):
            return
        rules = _ensure_rules_seeded(ctx)
        if not any(r.get("enabled") for r in rules):
            return
        _run_all_enabled_rules(ctx, dry_run=False, source="event_bus")

    ctx.subscribe_event("record.created", _on_core_event)
    ctx.subscribe_event("task.completed", _on_core_event)
    ctx.subscribe_event("problem.resolved", _on_core_event)

    try:
        poll_min = max(1, int(ctx.config.get("poll_interval_minutes", 15)))
    except Exception:
        poll_min = 15

    ctx.register_scheduler(max(60, poll_min * 60), _scheduled_eval, name="自动化规则引擎巡检")
    ctx.include_router(router)
