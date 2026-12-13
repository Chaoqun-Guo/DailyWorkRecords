"""Focus Timer plugin backend: Pomodoro session persistence, stats aggregation, and Work Record sync."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.exceptions import AppError
from app.plugins.manager import PluginContext
from app.schemas.record import RecordCreate
from app.utils.file_utils import atomic_write_text
from app.utils.time_utils import get_tz, now_iso, today_str, week_bounds

MAX_STORED_SESSIONS = 1000

MODE_LABELS = {
    "focus": "深度专注",
    "short_break": "短时休息",
    "long_break": "长时休息",
}


class SessionCreateRequest(BaseModel):
    duration_minutes: int = Field(..., ge=1, le=240)
    mode: Literal["focus", "short_break", "long_break"] = "focus"
    task_id: str | None = None
    project_id: str | None = None
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    save_as_record: bool = False


class SessionUpdateRequest(BaseModel):
    summary: str | None = None
    tags: list[str] | None = None


class SessionBatchRequest(BaseModel):
    action: Literal["delete"] = "delete"
    session_ids: list[str] = Field(..., min_length=1)


def _sessions_path(ctx: PluginContext) -> Path:
    return ctx.data_dir / "sessions.json"


def _load_sessions(ctx: PluginContext) -> list[dict[str, Any]]:
    path = _sessions_path(ctx)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _save_sessions(ctx: PluginContext, sessions: list[dict[str, Any]]) -> None:
    atomic_write_text(
        _sessions_path(ctx),
        json.dumps(sessions[:MAX_STORED_SESSIONS], ensure_ascii=False, indent=2),
    )


def _session_local_date(completed_at: str, tz_name: str) -> str:
    raw = (completed_at or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is not None:
            dt = dt.astimezone(get_tz(tz_name))
        return dt.date().isoformat()
    except ValueError:
        return raw[:10] if len(raw) >= 10 else ""


def _compute_stats(sessions: list[dict[str, Any]], tz_name: str) -> dict[str, int]:
    today = today_str(tz_name)
    week_start, week_end = week_bounds(today, tz_name)

    total_sessions = 0
    today_minutes = 0
    week_minutes = 0
    total_minutes = 0

    for item in sessions:
        if item.get("mode", "focus") != "focus":
            continue
        minutes = max(0, int(item.get("duration_minutes") or 0))
        total_sessions += 1
        total_minutes += minutes
        local_date = _session_local_date(str(item.get("completed_at") or ""), tz_name)
        if local_date == today:
            today_minutes += minutes
        if local_date and week_start <= local_date <= week_end:
            week_minutes += minutes

    return {
        "total_sessions": total_sessions,
        "today_minutes": today_minutes,
        "week_minutes": week_minutes,
        "total_minutes": total_minutes,
    }


def _clean_tags(raw_tags: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for tag in raw_tags:
        val = str(tag).strip().lstrip("#")
        if val and val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def _fetch_active_projects(ctx: PluginContext) -> list[dict[str, Any]]:
    try:
        rows = ctx.projects.list_projects(status="active") or []
    except Exception:
        return []
    return [
        {
            "id": p["id"],
            "name": p.get("name", ""),
            "slug": p.get("slug", ""),
        }
        for p in rows
        if p.get("id")
    ]


def _fetch_open_tasks(ctx: PluginContext) -> list[dict[str, Any]]:
    try:
        rows, _ = ctx.tasks.list_tasks(page=1, page_size=200)
    except Exception:
        return []
    open_tasks = []
    for t in rows or []:
        if t.get("status") in ("todo", "doing") and t.get("id"):
            open_tasks.append(
                {
                    "id": t["id"],
                    "title": t.get("title", ""),
                    "project_id": t.get("project_id"),
                    "status": t.get("status", "todo"),
                    "priority": t.get("priority", "P2"),
                }
            )
    return open_tasks


def _resolve_linked_entities(
    ctx: PluginContext, project_id: str | None, task_id: str | None
) -> tuple[str | None, str, str | None, str]:
    valid_project_id: str | None = None
    project_name = ""
    if project_id and project_id.strip():
        pid = project_id.strip()
        try:
            proj = ctx.projects.get_project(pid)
            valid_project_id = proj["id"]
            project_name = proj.get("name", "")
        except AppError:
            valid_project_id = None

    valid_task_id: str | None = None
    task_title = ""
    if task_id and task_id.strip():
        tid = task_id.strip()
        try:
            task = ctx.tasks.get_task(tid)
            valid_task_id = task["id"]
            task_title = task.get("title", "")
            if valid_project_id is None and task.get("project_id"):
                try:
                    proj = ctx.projects.get_project(task["project_id"])
                    valid_project_id = proj["id"]
                    project_name = proj.get("name", "")
                except AppError:
                    pass
        except AppError:
            valid_task_id = None

    return valid_project_id, project_name, valid_task_id, task_title


def register(ctx: PluginContext) -> None:
    """Register focus-timer plugin endpoints."""
    router = ctx.create_router()

    @router.get("/sessions")
    def list_sessions(q: str = "", mode: str = "") -> dict[str, Any]:
        all_sessions = _load_sessions(ctx)
        stats = _compute_stats(all_sessions, ctx.settings.tz)
        qk = q.strip().lower()
        mk = mode.strip().lower()
        shown = all_sessions
        if mk:
            shown = [s for s in shown if str(s.get("mode") or "").lower() == mk]
        if qk:
            shown = [
                s
                for s in shown
                if qk in str(s.get("summary") or "").lower()
                or qk in str(s.get("project_name") or "").lower()
                or qk in str(s.get("task_title") or "").lower()
                or any(qk in str(t).lower() for t in (s.get("tags") or []))
            ]
        projects = _fetch_active_projects(ctx)
        tasks = _fetch_open_tasks(ctx)
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "sessions": shown,
                "stats": stats,
                "projects": projects,
                "tasks": tasks,
                "settings": ctx.config.get_all(),
            },
        }

    @router.post("/sessions", status_code=201)
    def create_session(body: SessionCreateRequest) -> dict[str, Any]:
        clean_tags = _clean_tags(body.tags)
        summary = body.summary.strip()
        completed_at = now_iso(ctx.settings.tz)
        valid_project_id, project_name, valid_task_id, task_title = _resolve_linked_entities(
            ctx, body.project_id, body.task_id
        )

        record_id: str | None = None
        record_href: str | None = None

        if body.save_as_record and body.mode == "focus":
            first_line = next((ln.strip() for ln in summary.splitlines() if ln.strip()), "")
            title_hint = first_line[:48] if first_line else (task_title or project_name or "深度专注")
            meta_lines = [
                f"- **专注时长**: {body.duration_minutes} 分钟",
                f"- **完成时间**: {completed_at}",
            ]
            if project_name:
                meta_lines.append(f"- **关联项目**: {project_name}")
            if task_title:
                meta_lines.append(f"- **关联任务**: {task_title}")

            sections = ["## 专注记录\n\n" + "\n".join(meta_lines)]
            if summary:
                sections.append(f"## 完成内容\n\n{summary}")

            created = ctx.records.create_record(
                RecordCreate(
                    title=f"🍅 专注 {body.duration_minutes} 分钟：{title_hint}",
                    content="\n\n".join(sections),
                    type="log",
                    project_id=valid_project_id,
                    task_id=valid_task_id,
                    tags=clean_tags,
                    source="manual",
                )
            )
            record_id = created["id"]
            record_href = f"#/notes/{created['id']}"

        entry = {
            "session_id": str(uuid.uuid4()),
            "duration_minutes": body.duration_minutes,
            "mode": body.mode,
            "mode_label": MODE_LABELS.get(body.mode, body.mode),
            "task_id": valid_task_id,
            "task_title": task_title,
            "project_id": valid_project_id,
            "project_name": project_name,
            "summary": summary,
            "tags": clean_tags,
            "completed_at": completed_at,
            "record_id": record_id,
            "record_href": record_href,
        }

        sessions = _load_sessions(ctx)
        sessions.insert(0, entry)
        _save_sessions(ctx, sessions)
        stats = _compute_stats(sessions, ctx.settings.tz)

        return {
            "code": 0,
            "message": "专注记录已保存" if record_id else "专注会话已记录",
            "data": {
                "session": entry,
                "stats": stats,
            },
        }

    @router.patch("/sessions/{session_id}")
    def update_session(session_id: str, body: SessionUpdateRequest) -> dict[str, Any]:
        sessions = _load_sessions(ctx)
        target = next((s for s in sessions if s.get("session_id") == session_id), None)
        if not target:
            raise AppError("E-2001", "专注会话不存在", status_code=404, detail=session_id)
        if body.summary is not None:
            target["summary"] = body.summary.strip()
        if body.tags is not None:
            target["tags"] = _clean_tags(body.tags)
        _save_sessions(ctx, sessions)
        return {"code": 0, "message": "专注会话已更新", "data": {"session": target}}

    @router.post("/sessions/batch")
    def batch_sessions(body: SessionBatchRequest) -> dict[str, Any]:
        id_set = {x.strip() for x in body.session_ids if str(x).strip()}
        if not id_set:
            raise AppError("E-3001", "请选择至少一条专注会话", status_code=400)
        sessions = _load_sessions(ctx)
        filtered = [item for item in sessions if item.get("session_id") not in id_set]
        removed = len(sessions) - len(filtered)
        if removed > 0:
            _save_sessions(ctx, filtered)
        return {
            "code": 0,
            "message": f"已批量删除 {removed} 条专注会话",
            "data": {"deleted": removed, "stats": _compute_stats(filtered, ctx.settings.tz)},
        }

    @router.delete("/sessions/{session_id}")
    def delete_session(session_id: str) -> dict[str, Any]:
        sessions = _load_sessions(ctx)
        filtered = [item for item in sessions if item.get("session_id") != session_id]
        if len(filtered) == len(sessions):
            raise AppError("E-2001", "专注会话不存在", status_code=404, detail=session_id)
        _save_sessions(ctx, filtered)
        return {
            "code": 0,
            "message": "已删除专注会话",
            "data": {
                "session_id": session_id,
                "deleted": True,
                "stats": _compute_stats(filtered, ctx.settings.tz),
            },
        }

    @router.delete("/sessions")
    def clear_sessions() -> dict[str, Any]:
        sessions = _load_sessions(ctx)
        removed = len(sessions)
        _save_sessions(ctx, [])
        return {
            "code": 0,
            "message": "专注历史已清空",
            "data": {
                "removed": removed,
                "stats": _compute_stats([], ctx.settings.tz),
            },
        }

    ctx.include_router(router)
