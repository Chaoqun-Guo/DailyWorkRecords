"""Workflow Pipelines plugin backend: cross-plugin Event Bus orchestration & execution logs."""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.common import ok_response
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.schemas.task import TaskCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import now_iso

_LOCK = threading.RLock()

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
    trigger_topic: Literal[
        "record.created",
        "record.updated",
        "task.created",
        "task.completed",
        "problem.created",
        "problem.resolved",
        "knowledge.created",
        "clip.saved",
        "*",
    ] = "record.created"
    keyword_filter: str = Field(default="", max_length=80)
    action_type: Literal["create_task", "create_record", "create_knowledge", "send_notification"] = "create_task"
    action_config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class PipelinePatch(BaseModel):
    enabled: bool | None = None
    keyword_filter: str | None = None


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

            cfg = pipe.get("action_config") or {}
            prefix = str(cfg.get("title_prefix") or "")
            atype = pipe.get("action_type")
            created_type = ""
            created_id = ""

            if atype == "create_task":
                t = ctx.tasks.create_task(
                    TaskCreate(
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
                        type=str(cfg.get("type") or "memory"),  # type: ignore[arg-type]
                        title=f"{prefix}{title}"[:180],
                        content=f"触发流水线：{pipe['name']} (`{topic}`)\n\n{body}",
                        tags=["流水线沉淀"],
                    )
                )
                created_type = "knowledge"
                created_id = k["id"]
            elif atype == "send_notification":
                ctx.notify.send(
                    title=f"{prefix}{title}"[:120],
                    content=f"触发流水线：{pipe['name']} (`{topic}`)\n\n{body[:800]}",
                    event_type=f"pipeline:{topic}",
                )
                created_type = "notification"
                created_id = ""

            pipe["run_count"] = int(pipe.get("run_count") or 0) + 1
            pipe["last_run_at"] = ts
            changed = True
            executions.append(
                {
                    "pipeline_id": pipe["id"],
                    "pipeline_name": pipe["name"],
                    "action_type": atype,
                    "created_entity_type": created_type,
                    "created_entity_id": created_id,
                }
            )
        if changed:
            _save_pipelines(ctx, items)

    return {"topic": topic, "matched_count": len(executions), "executions": executions}


def register(ctx: PluginContext) -> None:
    router = ctx.create_router()
    ctx.subscribe_event("*", lambda topic, payload: _execute_pipelines_for_event(ctx, topic, payload))

    @router.get("/pipelines")
    def list_pipelines():
        items = _load_pipelines(ctx)
        return ok_response({"items": items, "total": len(items)})

    @router.post("/pipelines")
    def create_pipeline(body: PipelineCreate):
        item = {
            "id": str(uuid.uuid4())[:10],
            "name": body.name.strip(),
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

    @router.patch("/pipelines/{pid}")
    def patch_pipeline(pid: str, body: PipelinePatch):
        with _LOCK:
            items = _load_pipelines(ctx)
            found = next((x for x in items if x["id"] == pid), None)
            if not found:
                raise AppError("E-2001", "流水线不存在", status_code=404)
            if body.enabled is not None:
                found["enabled"] = body.enabled
            if body.keyword_filter is not None:
                found["keyword_filter"] = body.keyword_filter.strip()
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
        own = next((o["result"] for o in outcomes if o.get("plugin_id") == ctx.plugin_id and o.get("ok")), None)
        if not own:
            own = _execute_pipelines_for_event(ctx, body.topic, body.payload)
        return ok_response(own)

    @router.get("/events")
    def list_events():
        return ok_response({"items": ctx.list_recent_events(limit=40)})

    ctx.include_router(router)
