"""Workflow Pipelines plugin backend: cross-plugin Event Bus orchestration & execution logs."""

from __future__ import annotations

import json
import hashlib
import threading
import uuid
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from app.exceptions import AppError, SyncBusy
from app.plugins.sdk import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

TopicLiteral = Literal[
    "record.created",
    "record.updated",
    "task.created",
    "task.completed",
    "problem.created",
    "problem.resolved",
    "knowledge.created",
    "clip.saved",
    "*",
]
ActionLiteral = Literal["create_task", "create_record", "create_knowledge", "send_notification"]

PRESET_PIPELINES: list[dict[str, Any]] = [
    {
        "id": "preset-clip-to-memory",
        "name": "剪藏长文自动生成长期记忆卡片",
        "trigger_topic": "clip.saved",
        "keyword_filter": "",
        "action_type": "create_knowledge",
        "action_config": {"title_prefix": "[剪藏要点] ", "type": "memory"},
        "enabled": False,
        "run_count": 0,
        "last_run_at": None,
        "is_preset": True,
    },
    {
        "id": "preset-task-done-log",
        "name": "重要任务完成后自动记里程碑日志",
        "trigger_topic": "task.completed",
        "keyword_filter": "",
        "action_type": "create_record",
        "action_config": {"title_prefix": "✅ 任务达成：", "type": "log"},
        "enabled": False,
        "run_count": 0,
        "last_run_at": None,
        "is_preset": True,
    },
    {
        "id": "preset-problem-sop",
        "name": "线上故障解决后提醒沉淀复盘 SOP",
        "trigger_topic": "problem.resolved",
        "keyword_filter": "",
        "action_type": "create_task",
        "action_config": {"title_prefix": "沉淀复盘SOP：", "priority": "P2"},
        "enabled": False,
        "run_count": 0,
        "last_run_at": None,
        "is_preset": True,
    },
]


class PipelineCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    trigger_topic: TopicLiteral = "record.created"
    keyword_filter: str = Field(default="", max_length=80)
    action_type: ActionLiteral = "create_task"
    action_config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class PipelinePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    trigger_topic: TopicLiteral | None = None
    keyword_filter: str | None = Field(default=None, max_length=80)
    action_type: ActionLiteral | None = None
    action_config: dict[str, Any] | None = None
    enabled: bool | None = None


class PipelineBatchRequest(BaseModel):
    action: Literal["enable", "disable", "delete"]
    pipeline_ids: list[str] = Field(..., min_length=1, max_length=200)


class TriggerEventRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=60)
    payload: dict[str, Any] = Field(default_factory=dict)


def _pipelines_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "pipelines.json"


def _load_pipelines(ctx: PluginContext) -> list[dict[str, Any]]:
    p = _pipelines_path(ctx)
    if not p.is_file():
        atomic_write_text(p, json.dumps(PRESET_PIPELINES, ensure_ascii=False, indent=2))
        return [dict(x) for x in PRESET_PIPELINES]
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_pipelines(ctx: PluginContext, items: list[dict[str, Any]]) -> None:
    atomic_write_text(_pipelines_path(ctx), json.dumps(items, ensure_ascii=False, indent=2))


def _history(ctx):
    path = ctx.data_dir / "executions.json"
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not all(isinstance(row, dict) and row.get("id") for row in rows):
        raise AppError("E-5003", "流水线历史异常，已暂停执行", 503)
    return rows


def _save_runs(ctx, rows):
    limit = min(200, max(10, int(ctx.config.get("max_executions_history", 50))))
    atomic_write_text(ctx.data_dir / "executions.json", json.dumps(rows[:limit], ensure_ascii=False))


def _source_id(payload):
    try:
        return str(uuid.UUID(str(payload.get("id"))))
    except ValueError:
        return None


def _signature(pipe, title, body, project):
    fields = [pipe[k] for k in ("id", "name", "trigger_topic", "keyword_filter", "action_type", "action_config")]
    return hashlib.sha256(json.dumps([fields, title, body.strip(), project], sort_keys=True, default=str).encode()).hexdigest()


def _dispatch(ctx, pipe, topic, title, body, payload):
    cfg = pipe.get("action_config") or {}
    prefix = str(cfg.get("title_prefix") or "")
    atype = pipe.get("action_type")
    created_type = ""
    created_id = ""

    if atype == "create_task":
        t = ctx.tasks.create_task(
            TaskCreate(
                project_id=payload.get("project_id") or None,
                title=f"{prefix}{title}"[:180],
                description=f"由流水线「{pipe['name']}」响应事件 `{topic}` 自动创建。\n\n{body[:500]}",
                priority=str(cfg.get("priority") or "P2"),  # type: ignore[arg-type]
            )
        )
        created_type = "task"
        created_id = t["id"]
    elif atype == "create_record":
        r = ctx.records.create_record(
            RecordCreate(
                project_id=payload.get("project_id") or None,
                type=str(cfg.get("type") or "log"),  # type: ignore[arg-type]
                title=f"{prefix}{title}"[:180],
                content=f"触发流水线：{pipe['name']} (`{topic}`)\n\n{body}",
                tags=["自动化流水线"],
                status="active",
                source="manual",
            )
        )
        created_type = "record"
        created_id = r["id"]
    elif atype == "create_knowledge":
        k = ctx.knowledge.create_article(
            KnowledgeCreate(
                project_id=payload.get("project_id") or None,
                type=str(cfg.get("type") or "memory"),  # type: ignore[arg-type]
                title=f"{prefix}{title}"[:180],
                content=f"触发流水线：{pipe['name']} (`{topic}`)\n\n{body}",
                tags=["流水线沉淀"],
            )
        )
        created_type = "knowledge"
        created_id = k["id"]
    elif atype == "send_notification":
        delivery = ctx.notify.send(
            title=f"{prefix}{title}"[:120],
            content=f"触发流水线：{pipe['name']} (`{topic}`)\n\n{body[:800]}",
            event_type=f"pipeline:{topic}",
        )
        created_type = "notification"
        created_id = ""

        if not delivery.get("sent_count") or delivery.get("failed_count"):
            raise AppError("E-5003", "未确认所有通知送达", 503)
    else:
        raise AppError("E-5003", "不支持的流水线动作", 503)
    return created_type, created_id


def _run(ctx, pipe, topic, title, body, payload, previous=None):
    runs = _history(ctx)
    row = dict(id=str(uuid.uuid4()), pipeline_id=pipe["id"], action=pipe["action_type"],
               topic=topic if topic in get_args(TopicLiteral) else "other", source_id=_source_id(payload),
               time=now_iso(ctx.settings.tz), state="unknown",
               signature=_signature(pipe, title, body, payload.get("project_id")))
    if previous:
        prior = next((item for item in runs if item["id"] == previous and item["state"] == "retryable"), None)
        if not prior:
            raise AppError("E-4007", "已处理或记录失效", 409)
        prior["state"] = "retried"
        row["retry_of"] = previous
    runs.insert(0, row)
    # Persist a non-replayable reservation before any side effect, including a retry.
    _save_runs(ctx, runs)
    try:
        kind, key = _dispatch(ctx, pipe, topic, title, body, payload)
    except SyncBusy:
        if row["source_id"] and payload.get("content") and topic in {"record.created", "record.updated", "task.created",
                                        "task.completed", "knowledge.created"} and row["action"] != "send_notification":
            row["state"] = "retryable"
        else:
            row["state"] = "blocked"
        _save_runs(ctx, runs)
        raise
    except Exception:
        row["state"] = "unconfirmed"
        _save_runs(ctx, runs)
        raise
    row.update(state="success", target_type=kind, target_id=key)
    _save_runs(ctx, runs)
    pipe["run_count"] = int(pipe.get("run_count") or 0) + 1
    pipe["last_run_at"] = row["time"]
    return dict(pipeline_id=pipe["id"], pipeline_name=pipe["name"], action_type=pipe["action_type"],
                created_entity_type=kind, created_entity_id=key, execution_id=row["id"])


def _retry(ctx, key):
    with _LOCK:
        row = next((item for item in _history(ctx) if item["id"] == key), None)
        if not row or row["state"] != "retryable":
            raise AppError("E-4007", "仅允许重试未开始写入的锁冲突", 409)
        items = _load_pipelines(ctx)
        pipe = next((p for p in items if p["id"] == row["pipeline_id"] and p["enabled"]), None)
        if not pipe or pipe["action_type"] == "send_notification":
            raise AppError("E-4007", "原规则已停用或不可用", 409)
        kind = row["topic"].split(".")[0]
        read = {"record": ctx.records.get_record, "task": ctx.tasks.get_task, "knowledge": ctx.knowledge.get_article}[kind]
        source = read(row["source_id"])
        title = (source.get("title") or row["topic"]).strip()
        body = (source.get("description" if kind == "task" else "content") or "").strip()
        if not body or _signature(pipe, title, body, source.get("project_id")) != row["signature"]:
            raise AppError("E-4007", "来源或规则已变化，无法安全重试", 409)
        if row["topic"] == "task.completed" and source.get("status") != "done":
            raise AppError("E-4007", "任务已重开", 409)
        result = _run(ctx, pipe, row["topic"], title, body, source, key)
        _save_pipelines(ctx, items)
        return result


def _execute_pipelines_for_event(ctx: PluginContext, topic: str, payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or payload.get("name") or topic).strip()
    body = str(payload.get("content") or payload.get("summary") or json.dumps(payload, ensure_ascii=False)).strip()
    haystack = f"{title}\n{body}".lower()
    ts = now_iso(ctx.settings.tz)
    executions: list[dict[str, Any]] = []

    with _LOCK:
        items = _load_pipelines(ctx)
        changed = False
        for pipe in items:
            if not pipe.get("enabled"):
                continue
            ptopic = pipe.get("trigger_topic")
            if ptopic != "*" and ptopic != topic:
                continue
            kw = str(pipe.get("keyword_filter") or "").strip().lower()
            if kw and kw not in haystack:
                continue

            executions.append(_run(ctx, pipe, topic, title, body, payload))
            changed = True
        if changed:
            _save_pipelines(ctx, items)

    return {"topic": topic, "matched_count": len(executions), "executions": executions}


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()
    ctx.subscribe_event("*", lambda topic, payload: _execute_pipelines_for_event(ctx, topic, payload))

    @router.get("/pipelines")
    def list_pipelines(
        q: str = "",
        enabled: str = "",
        kind: str = "",
        trigger_topic: str = "",
        action_type: str = "",
        sort_by: str = "default",
    ):
        all_items = _load_pipelines(ctx)
        enabled_count = sum(1 for x in all_items if x.get("enabled"))
        stats = {
            "total_pipelines": len(all_items),
            "enabled_pipelines": enabled_count,
            "disabled_pipelines": len(all_items) - enabled_count,
            "total_runs": sum(int(x.get("run_count") or 0) for x in all_items),
        }

        filtered = list(all_items)
        q_norm = q.strip().lower()
        if q_norm:
            filtered = [
                x
                for x in filtered
                if q_norm in str(x.get("name") or "").lower()
                or q_norm in str(x.get("trigger_topic") or "").lower()
                or q_norm in str(x.get("keyword_filter") or "").lower()
                or q_norm in str(x.get("action_type") or "").lower()
            ]

        en_norm = enabled.strip().lower()
        if en_norm in ("enabled", "true", "1"):
            filtered = [x for x in filtered if bool(x.get("enabled"))]
        elif en_norm in ("disabled", "false", "0"):
            filtered = [x for x in filtered if not bool(x.get("enabled"))]

        kind_norm = kind.strip().lower()
        if kind_norm == "preset":
            filtered = [x for x in filtered if bool(x.get("is_preset"))]
        elif kind_norm == "custom":
            filtered = [x for x in filtered if not bool(x.get("is_preset"))]

        if trigger_topic.strip():
            tt = trigger_topic.strip()
            filtered = [x for x in filtered if x.get("trigger_topic") == tt]
        if action_type.strip():
            at = action_type.strip()
            filtered = [x for x in filtered if x.get("action_type") == at]

        if sort_by == "-run_count":
            filtered.sort(key=lambda x: int(x.get("run_count") or 0), reverse=True)
        elif sort_by == "-last_run_at":
            filtered.sort(key=lambda x: str(x.get("last_run_at") or ""), reverse=True)
        elif sort_by == "name":
            filtered.sort(key=lambda x: str(x.get("name") or "").lower())

        return ok_response(
            {
                "items": filtered,
                "total": len(filtered),
                "total_all": len(all_items),
                "stats": stats,
            }
        )

    @router.post("/pipelines")
    def create_pipeline(body: PipelineCreate):
        clean_name = body.name.strip()
        if not clean_name:
            raise AppError("E-1001", "流水线名称不能为空", status_code=400)
        item = {
            "id": str(uuid.uuid4())[:10],
            "name": clean_name,
            "trigger_topic": body.trigger_topic,
            "keyword_filter": body.keyword_filter.strip(),
            "action_type": body.action_type,
            "action_config": body.action_config,
            "enabled": body.enabled,
            "run_count": 0,
            "last_run_at": None,
            "is_preset": False,
        }
        with _LOCK:
            items = _load_pipelines(ctx)
            items.insert(0, item)
            _save_pipelines(ctx, items)
        return ok_response(item)

    @router.post("/pipelines/batch")
    def batch_pipelines(body: PipelineBatchRequest):
        id_set = {pid.strip() for pid in body.pipeline_ids if pid and pid.strip()}
        if not id_set:
            raise AppError("E-1001", "请选择至少一条流水线", status_code=400)
        affected_ids: list[str] = []
        with _LOCK:
            items = _load_pipelines(ctx)
            if body.action in ("enable", "disable"):
                target_en = body.action == "enable"
                for item in items:
                    if item.get("id") in id_set:
                        item["enabled"] = target_en
                        affected_ids.append(item["id"])
            elif body.action == "delete":
                kept: list[dict[str, Any]] = []
                for item in items:
                    if item.get("id") in id_set:
                        affected_ids.append(item["id"])
                    else:
                        kept.append(item)
                items = kept
            if not affected_ids:
                raise AppError("E-2001", "未找到指定的流水线", status_code=404)
            _save_pipelines(ctx, items)
        return ok_response(
            {
                "action": body.action,
                "affected_count": len(affected_ids),
                "affected_ids": affected_ids,
            }
        )

    @router.patch("/pipelines/{pid}")
    def patch_pipeline(pid: str, body: PipelinePatch):
        with _LOCK:
            items = _load_pipelines(ctx)
            found = next((x for x in items if x["id"] == pid), None)
            if not found:
                raise AppError("E-2001", "流水线不存在", status_code=404)
            if body.name is not None:
                clean_name = body.name.strip()
                if not clean_name:
                    raise AppError("E-1001", "流水线名称不能为空", status_code=400)
                found["name"] = clean_name
            if body.trigger_topic is not None:
                found["trigger_topic"] = body.trigger_topic
            if body.keyword_filter is not None:
                found["keyword_filter"] = body.keyword_filter.strip()
            if body.action_type is not None:
                found["action_type"] = body.action_type
            if body.action_config is not None:
                found["action_config"] = body.action_config
            if body.enabled is not None:
                found["enabled"] = body.enabled
            _save_pipelines(ctx, items)
            return ok_response(found)

    @router.delete("/pipelines/{pid}")
    def delete_pipeline(pid: str):
        with _LOCK:
            items = _load_pipelines(ctx)
            before = len(items)
            items = [x for x in items if x["id"] != pid]
            if len(items) == before:
                raise AppError("E-2001", "流水线不存在", status_code=404)
            _save_pipelines(ctx, items)
        return ok_response({"deleted": pid})

    @router.post("/trigger")
    def trigger_event(body: TriggerEventRequest):
        outcomes = ctx.emit_event(body.topic, body.payload)
        own = next((o for o in outcomes if o.get("plugin_id") == ctx.plugin_id), None)
        if not own or not own.get("ok"):
            # A prior action can already have committed. Never replay this broadcast.
            raise AppError("E-5003", "流水线未完整执行，部分动作可能已生效，请先检查事件和目标数据", status_code=503)
        return ok_response(own["result"])

    @router.get("/executions")
    def executions():
        with _LOCK:
            return ok_response({"items": [{k: v for k, v in row.items() if k != "signature"}
                                          for row in _history(ctx)]})

    @router.post("/executions/{key}/retry")
    def retry(key: str):
        return ok_response(_retry(ctx, key))

    @router.get("/events")
    def list_events():
        items = []
        for event in ctx.list_recent_events(limit=40):
            # Subscriber results and exception text may contain document content or credentials.
            outcomes = [dict(plugin_id=item["plugin_id"], ok=item["ok"] is True)
                        for item in event["outcomes"]]
            items.append(dict(topic=event["topic"], source=event["source"], emitted_at=event["emitted_at"],
                              subscriber_count=len(outcomes), outcomes=outcomes,
                              failed=[o["plugin_id"] for o in outcomes if not o["ok"]]))
        return ok_response({"items": items})

    ctx.include_router(router)
