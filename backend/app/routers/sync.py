"""Sync status, trigger, logs, and conflict resolution routes (A-150 ~ A-154)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response
from app.schemas.sync import ConflictResolveRequest, PullMergeRequest
from app.services.sync_service import SyncService

router = APIRouter(
    prefix="/api/v1/sync", tags=["Sync"], dependencies=[Depends(require_auth)]
)


def _svc(request: Request, db: Database) -> SyncService:
    return SyncService(db, request.app.state.settings)


@router.get("/status")
def sync_status(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_status())


@router.get("/overview")
def sync_overview(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """Read-only UI projection. Keep command and diagnostic details in /status."""
    state = _svc(request, db).get_status()
    return ok_response({key: state[key] for key in (
        "sync_enabled", "status", "last_sync_at", "error_code",
        "error_message", "files_synced", "files_failed",
    )})


@router.post("/trigger")
def sync_trigger(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).trigger_sync())


@router.post("/test-connection")
def sync_test_connection(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).test_connection())


@router.get("/logs")
def sync_logs(
    request: Request,
    lines: int = Query(default=100, ge=1, le=1000),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response({"lines": _svc(request, db).get_logs(lines)})


@router.get("/conflicts")
def list_conflicts(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    items = _svc(request, db).list_conflicts()
    return ok_response({"items": items, "total": len(items)})


@router.post("/conflicts/resolve")
def resolve_conflict(
    body: ConflictResolveRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).resolve_conflict(body.conflict_path, body.keep))


@router.get("/remote-preview")
def remote_preview(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).remote_preview())


@router.post("/pull-merge")
def pull_merge(body: PullMergeRequest, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).pull_merge())


@router.get("/conflicts/diff")
def conflict_diff(
    request: Request,
    conflict_path: str = Query(..., min_length=1),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_conflict_diff(conflict_path))
