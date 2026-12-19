"""Task API routes (A-030 ~ A-037)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.plugins.sdk import emit_app_event
from app.schemas.common import ok_response, paginated_data
from app.schemas.task import TaskCreate, TaskStatusUpdate, TaskUpdate
from app.services.task_service import TaskService

router = APIRouter(prefix="/api/v1/tasks", tags=["Tasks"], dependencies=[Depends(require_auth)])


def _svc(request: Request, db: Database) -> TaskService:
    return TaskService(db, request.app.state.settings)


@router.post("", status_code=201)
def create_task(body: TaskCreate, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    created = _svc(request, db).create_task(body)
    emit_app_event(request, "task.created", {
        "id": created["id"],
        "title": created.get("title") or "",
        "content": created.get("description") or "",
        "priority": created.get("priority"),
        "status": created.get("status"),
        "project_id": created.get("project_id"),
    })
    return ok_response(created)


@router.get("")
def list_tasks(
    request: Request,
    status: str | None = None,
    priority: str | None = None,
    project_id: str | None = None,
    due_before: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    due_after: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    q: str | None = None,
    sort: str = "priority",
    scope: Literal["all", "active", "history"] = "all",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_tasks(
        status=status,
        priority=priority,
        project_id=project_id,
        due_before=due_before,
        due_after=due_after,
        q=q,
        sort=sort,
        page=page,
        page_size=page_size,
        scope=scope,
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/history")
def get_history_tasks(
    request: Request,
    priority: str | None = None,
    project_id: str | None = None,
    due_before: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    due_after: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    q: str | None = None,
    sort: str = "-completed_at",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_history(
        priority=priority,
        project_id=project_id,
        due_before=due_before,
        due_after=due_after,
        q=q,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/today")
def get_today_tasks(
    request: Request,
    status: str | None = None,
    priority: str | None = None,
    project_id: str | None = None,
    due_before: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    due_after: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    q: str | None = None,
    sort: str = "",
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).list_today(
        status=status,
        priority=priority,
        project_id=project_id,
        due_before=due_before,
        due_after=due_after,
        q=q,
        sort=sort,
    )
    return ok_response({"items": items, "total": len(items)})


@router.get("/overdue")
def get_overdue_tasks(
    request: Request,
    status: str | None = None,
    priority: str | None = None,
    project_id: str | None = None,
    due_before: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    due_after: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    q: str | None = None,
    sort: str = "",
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).list_overdue(
        status=status,
        priority=priority,
        project_id=project_id,
        due_before=due_before,
        due_after=due_after,
        q=q,
        sort=sort,
    )
    return ok_response({"items": items, "total": len(items)})


@router.get("/{task_id}")
def get_task(task_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_task(task_id))


@router.put("/{task_id}")
def update_task(
    task_id: str, body: TaskUpdate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    updated, previous = _svc(request, db).update_task_with_previous(task_id, body)
    topic = "task.completed" if previous != updated["status"] and updated.get("status") == "done" else "task.updated"
    emit_app_event(request, topic, {
        "id": updated["id"],
        "title": updated.get("title") or "",
        "content": updated.get("description") or "",
        "priority": updated.get("priority"),
        "status": updated.get("status"),
        "project_id": updated.get("project_id"),
    })
    return ok_response(updated)


@router.patch("/{task_id}/status")
def update_task_status(
    task_id: str, body: TaskStatusUpdate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    updated, previous = _svc(request, db).update_task_with_previous(task_id, TaskUpdate(status=body.status))
    topic = "task.completed" if previous != updated["status"] and updated.get("status") == "done" else "task.updated"
    emit_app_event(request, topic, {
        "id": updated["id"],
        "title": updated.get("title") or "",
        "content": updated.get("description") or "",
        "priority": updated.get("priority"),
        "status": updated.get("status"),
        "project_id": updated.get("project_id"),
    })
    return ok_response(updated)


@router.delete("/{task_id}")
def delete_task(task_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    _svc(request, db).soft_delete(task_id)
    return ok_response(None, message="任务已移入回收站")
