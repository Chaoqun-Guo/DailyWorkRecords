"""Post-commit notifications shared by direct creation and Inbox conversion."""
from app.plugins.sdk import emit_app_event


def task_created(request, created):
    emit_app_event(request, "task.created", {
        "id": created["id"],
        "title": created.get("title") or "",
        "content": created.get("description") or "",
        "priority": created.get("priority"),
        "status": created.get("status"),
        "project_id": created.get("project_id"),
    })


def problem_created(request, created):
    emit_app_event(request, "problem.created", {
        "id": created["id"],
        "title": created.get("title") or "",
        "content": created.get("phenomenon") or "",
        "severity": created.get("severity"),
        "status": created.get("status"),
        "project_id": created.get("project_id"),
    })


def knowledge_created(request, created):
    emit_app_event(request, "knowledge.created", {
        "id": created["id"],
        "type": created.get("type"),
        "title": created.get("title") or "",
        "content": created.get("content") or "",
        "tags": created.get("tags") or [],
        "project_id": created.get("project_id"),
    })


def record_updated(request, updated):
    emit_app_event(request, "record.updated", {
        "id": updated["id"],
        "type": updated.get("type"),
        "title": updated.get("title") or "",
        "content": updated.get("content") or "",
        "tags": updated.get("tags") or [],
        "project_id": updated.get("project_id"),
        "status": updated.get("status"),
    })
