"""Work records, Inbox, versions, and trash API routes (A-010 ~ A-022)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.routers import entity_events
from app.database import Database, get_db
from app.plugins.sdk import emit_app_event
from app.schemas.common import ok_response, paginated_data
from app.schemas.knowledge import ManualLinkCreate
from app.schemas.record import (
    SuggestedLink,
    RecordBatchRequest,
    RecordClassifyRequest,
    RecordConvertRequest,
    RecordCreate,
    RecordUpdate,
)
from app.services import record_matches
from app.services.record_service import RecordService

router = APIRouter(prefix="/api/v1/records", tags=["Records"], dependencies=[Depends(require_auth)])


def _svc(request: Request, db: Database) -> RecordService:
    return RecordService(db, request.app.state.settings)


@router.post("", status_code=201)
def create_record(
    body: RecordCreate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    created = _svc(request, db).create_record(body)
    emit_app_event(request, "record.created", {
        "id": created["id"],
        "type": created.get("type"),
        "title": created.get("title") or "",
        "content": created.get("content") or "",
        "tags": created.get("tags") or [],
        "project_id": created.get("project_id"),
        "status": created.get("status"),
    })
    return ok_response(created)


@router.get("")
def list_records(
    request: Request,
    status: str | None = None,
    type: str | None = None,
    project_id: str | None = None,
    task_id: str | None = None,
    problem_id: str | None = None,
    tag: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    q: str | None = None,
    sort: str = "-created_at",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_records(
        status=status,
        rec_type=type,
        project_id=project_id,
        task_id=task_id,
        problem_id=problem_id,
        tag=tag,
        start_date=start_date,
        end_date=end_date,
        q=q,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/inbox")
def list_inbox(
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_records(status="inbox", page=page, page_size=page_size)
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/trash")
def list_trash(
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_trash(page=page, page_size=page_size)
    return ok_response(paginated_data(items, total, page, page_size))


@router.post("/batch")
def batch_records(
    body: RecordBatchRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).batch_action(body))


@router.get("/{record_id}")
def get_record(
    record_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_record(record_id))


@router.put("/{record_id}")
def update_record(
    record_id: str, body: RecordUpdate, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    updated = _svc(request, db).update_record(record_id, body)
    entity_events.record_updated(request, updated)
    return ok_response(updated)


@router.delete("/{record_id}")
def delete_record(
    record_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    _svc(request, db).soft_delete(record_id)
    return ok_response(None, message="已移入回收站")


@router.post("/{record_id}/restore")
def restore_record(
    record_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).restore_record(record_id))


@router.delete("/{record_id}/permanent")
def permanent_delete_record(
    record_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    _svc(request, db).permanent_delete(record_id)
    return ok_response(None, message="已彻底删除")


@router.post("/{record_id}/convert", status_code=201)
def convert_inbox_record(
    record_id: str, body: RecordConvertRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    result = _svc(request, db).convert_inbox(record_id, body)
    notify = {"task": entity_events.task_created, "problem": entity_events.problem_created,
              "knowledge": entity_events.knowledge_created}
    notify[body.target](request, result["target"])
    entity_events.record_updated(request, result["record"])
    return ok_response(result)


@router.post("/{record_id}/classify")
def classify_inbox_record(
    record_id: str,
    body: RecordClassifyRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).classify_inbox(record_id, body))


@router.get("/{record_id}/versions")
def list_record_versions(
    record_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    items = _svc(request, db).get_versions(record_id)
    return ok_response({"items": items})


@router.post("/{record_id}/links")
def add_record_manual_link(
    record_id: str,
    body: ManualLinkCreate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Manually associate a work record with another entity via [[wikilink]]."""
    res = _svc(request, db).add_manual_link(
        record_id,
        target_type=body.target_type,
        target_id=body.target_id,
        target_title=body.target_title,
    )
    msg = "该工作记录已存在此关联" if res["already_linked"] else f"已手动关联「{res['target_title']}」"
    return ok_response(res, message=msg)


@router.delete("/{record_id}/links")
def remove_record_manual_link(
    record_id: str,
    request: Request,
    target_title: str = Query(default=""),
    target_id: str | None = Query(default=None),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Remove a manual [[wikilink]] association from a work record."""
    res = _svc(request, db).remove_manual_link(
        record_id, target_title=target_title, target_id=target_id
    )
    return ok_response(res, message="已移除手动关联")


@router.post("/{record_id}/versions/{version_number}/rollback")
def rollback_record_version(
    record_id: str,
    version_number: int,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).rollback_version(record_id, version_number))


@router.get("/{record_id}/suggestions")
def suggest_links(record_id: str, request: Request, db: Database = Depends(get_db)):
    return ok_response(record_matches.suggestions(_svc(request, db), record_id))


@router.post("/{record_id}/suggestions")
def adopt_link(record_id: str, body: SuggestedLink, request: Request, db: Database = Depends(get_db)):
    updated = record_matches.adopt(_svc(request, db), record_id, body)
    entity_events.record_updated(request, updated)
    return ok_response(updated)
