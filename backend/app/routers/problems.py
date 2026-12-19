"""Problem tracking API routes (A-070 ~ A-076)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.plugins.sdk import emit_app_event
from app.schemas.common import ok_response, paginated_data
from app.schemas.problem import ProblemCreate, ProblemStatusUpdate, ProblemUpdate
from app.services.problem_service import ProblemService

router = APIRouter(
    prefix="/api/v1/problems", tags=["Problems"], dependencies=[Depends(require_auth)]
)


def _svc(request: Request, db: Database) -> ProblemService:
    return ProblemService(db, request.app.state.settings)


@router.post("", status_code=201)
def create_problem(
    body: ProblemCreate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    created = _svc(request, db).create_problem(body)
    emit_app_event(request, "problem.created", {
        "id": created["id"],
        "title": created.get("title") or "",
        "content": created.get("phenomenon") or "",
        "severity": created.get("severity"),
        "status": created.get("status"),
        "project_id": created.get("project_id"),
    })
    return ok_response(created)


@router.get("")
def list_problems(
    request: Request,
    status: str | None = None,
    severity: str | None = None,
    project_id: str | None = None,
    q: str | None = None,
    start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    sort: Literal["-updated_at", "-created_at", "created_at", "-severity", "severity"] = "-updated_at",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_problems(
        status=status,
        severity=severity,
        project_id=project_id,
        q=q,
        start_date=start_date,
        end_date=end_date,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/{problem_id}")
def get_problem(problem_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_problem(problem_id))


@router.put("/{problem_id}")
def update_problem(
    problem_id: str, body: ProblemUpdate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    updated, previous = _svc(request, db).update_problem_with_previous(problem_id, body)
    topic = "problem.resolved" if previous != updated["status"] and updated.get("status") == "resolved" else "problem.updated"
    emit_app_event(request, topic, {
        "id": updated["id"],
        "title": updated.get("title") or "",
        "content": updated.get("solution") or updated.get("phenomenon") or "",
        "severity": updated.get("severity"),
        "status": updated.get("status"),
        "project_id": updated.get("project_id"),
    })
    return ok_response(updated)


@router.patch("/{problem_id}/status")
def update_problem_status(
    problem_id: str,
    body: ProblemStatusUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    updated, previous = _svc(request, db).update_problem_with_previous(problem_id, ProblemUpdate(status=body.status))
    topic = "problem.resolved" if previous != updated["status"] and updated.get("status") == "resolved" else "problem.updated"
    emit_app_event(request, topic, {
        "id": updated["id"],
        "title": updated.get("title") or "",
        "content": updated.get("solution") or updated.get("phenomenon") or "",
        "severity": updated.get("severity"),
        "status": updated.get("status"),
        "project_id": updated.get("project_id"),
    })
    return ok_response(updated)


@router.get("/{problem_id}/records")
def get_problem_records(
    problem_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    items, total = _svc(request, db).get_related_records(problem_id)
    return ok_response(paginated_data(items, total, 1, 100))


@router.delete("/{problem_id}")
def delete_problem(problem_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    _svc(request, db).soft_delete(problem_id)
    return ok_response(None, message="问题记录已移入回收站")


@router.post("/{problem_id}/ai-suggest")
def ai_suggest_problem(
    problem_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).ai_suggest(problem_id))
