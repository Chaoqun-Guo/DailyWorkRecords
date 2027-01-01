"""Project API routes (A-050 ~ A-061)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response, paginated_data
from app.schemas.project import (
    MilestoneAlignment,
    MilestoneCreate,
    MilestoneUpdate,
    ProjectCreate,
    ProjectKnowledgeLinkCreate,
    ProjectSummaryCreate,
    ProjectUpdate,
    PlanReview,
)
from app.services.project_service import ProjectService
from app.services.project_activity import project_links, project_snapshot
from app.utils.time_utils import today_str
from app.services.record_service import RecordService
from app.services.task_service import TaskService

router = APIRouter(
    prefix="/api/v1/projects", tags=["Projects"], dependencies=[Depends(require_auth)]
)


def _svc(request: Request, db: Database) -> ProjectService:
    return ProjectService(db, request.app.state.settings, allow_task_alignment=True)


@router.post("", status_code=201)
def create_project(
    body: ProjectCreate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    from app.routers.entity_events import task_created
    return ok_response(_svc(request, db).create_project(body, on_task=lambda task: task_created(request, task)))


@router.get("")
def list_projects(
    request: Request,
    status: str | None = None,
    sort: str = "-updated_at",
    include_follow_up: bool = False,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).list_projects(status=status, sort=sort, include_follow_up=include_follow_up)
    return ok_response({"items": items, "total": len(items)})


@router.get("/{project_id}")
def get_project(project_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_project(project_id))


@router.put("/{project_id}")
def update_project(
    project_id: str, body: ProjectUpdate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).update_project(project_id, body))


@router.delete("/{project_id}")
def delete_project(project_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    _svc(request, db).soft_delete(project_id)
    return ok_response(None, message="项目已移入回收站")


@router.get("/{project_id}/records")
def get_project_records(
    project_id: str,
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _svc(request, db).require_project(project_id)
    items, total = RecordService(db, request.app.state.settings).list_records(
        project_id=project_id, page=page, page_size=page_size
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/{project_id}/tasks")
def get_project_tasks(
    project_id: str,
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _svc(request, db).require_project(project_id)
    items, total = TaskService(db, request.app.state.settings).list_tasks(
        project_id=project_id, page=page, page_size=page_size
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/{project_id}/progress")
def get_project_progress(project_id: str, request: Request, db: Database = Depends(get_db)):
    service = _svc(request, db)
    with db.write_lock, db.read_conn() as conn:
        conn.execute("BEGIN")
        _, records, tasks, problems, summary = project_snapshot(
            conn, project_id, service.md, today_str(service.settings.tz)
        )
        members = {kind: {row["id"]: row["title"] for row in rows}
                   for kind, rows in (("record", records), ("task", tasks), ("problem", problems))}
        members["knowledge"] = dict(conn.execute(
            "SELECT id, title FROM knowledge_articles WHERE project_id=? AND is_deleted=0", (project_id,)
        ))
        summary["links"] = project_links(conn, project_id, records, members)
        summary["events"] = request.app.state.plugin_manager.project_events(project_id, members)
    return ok_response(summary)


@router.post("/{project_id}/planning")
def review_planning(project_id: str, body: PlanReview, request: Request, db: Database = Depends(get_db)):
    return ok_response(_svc(request, db).review_plan(project_id, body))


@router.get("/{project_id}/timeline")
def get_project_timeline(
    project_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    items = _svc(request, db).get_timeline(project_id)
    return ok_response({"items": items, "total": len(items)})


@router.get("/{project_id}/milestones")
def list_milestones(
    project_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    items = _svc(request, db).list_milestones(project_id)
    return ok_response({"items": items, "total": len(items)})


@router.post("/{project_id}/milestones/{milestone_id}/align-task")
def align_milestone(
    project_id: str,
    milestone_id: str,
    body: MilestoneAlignment,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).update_milestone(project_id, milestone_id, body))


@router.post("/{project_id}/milestones", status_code=201)
def add_milestone(
    project_id: str,
    body: MilestoneCreate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).add_milestone(project_id, body))


@router.put("/{project_id}/milestones/{milestone_id}")
def update_milestone(
    project_id: str,
    milestone_id: str,
    body: MilestoneUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).update_milestone(project_id, milestone_id, body))


@router.delete("/{project_id}/milestones/{milestone_id}")
def delete_milestone(
    project_id: str,
    milestone_id: str,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Delete a project milestone by id."""
    return ok_response(_svc(request, db).delete_milestone(project_id, milestone_id), message="里程碑已删除")


@router.post("/{project_id}/knowledge-links")
def link_project_knowledge(
    project_id: str,
    body: ProjectKnowledgeLinkCreate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Manually associate an existing knowledge article with a project."""
    res = _svc(request, db).link_knowledge(project_id, body.article_id)
    msg = "该知识文档已关联到此项目" if res["already_linked"] else f"已关联知识文档「{res['article']['title']}」"
    return ok_response(res, message=msg)


@router.delete("/{project_id}/knowledge-links/{article_id}")
def unlink_project_knowledge(
    project_id: str,
    article_id: str,
    request: Request,
    expected_role: Literal["owner", "reference"] | None = None,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Remove project association from a knowledge article without deleting it."""
    result = _svc(request, db).unlink_knowledge(project_id, article_id, expected_role=expected_role)
    return ok_response(result, message="已取消项目与该知识文档的关联")


@router.post("/{project_id}/archive")
def archive_project(project_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).archive_project(project_id))


@router.get("/{project_id}/summaries")
def list_project_summaries(project_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    items = _svc(request, db).list_summaries(project_id)
    return ok_response({"items": items, "total": len(items)})


@router.post("/{project_id}/summaries", status_code=201)
def create_project_summary(
    project_id: str,
    body: ProjectSummaryCreate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).create_summary(project_id, body))
