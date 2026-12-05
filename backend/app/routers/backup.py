"""Backup export, import, index rebuild, and trash cleanup routes (A-160 ~ A-163)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.backup import BackupScheduleUpdate
from app.schemas.common import ok_response
from app.services.backup_service import BackupService

router = APIRouter(
    prefix="/api/v1/backup", tags=["Backup"], dependencies=[Depends(require_auth)]
)


def _svc(request: Request, db: Database) -> BackupService:
    return BackupService(db, request.app.state.settings)


@router.post("/export")
def export_backup(request: Request, db: Database = Depends(get_db)) -> Response:
    filename, zip_bytes = _svc(request, db).export_zip()
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/import")
async def import_backup(
    request: Request,
    file: UploadFile = File(...),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read()
    return ok_response(_svc(request, db).import_zip(data))


@router.post("/rebuild-index")
def rebuild_index(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).rebuild_index())


@router.delete("/trash/cleanup")
def cleanup_trash(
    request: Request,
    older_than_days: int = Query(default=30, ge=0, le=3650),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).cleanup_trash(older_than_days))


@router.get("/schedule")
def get_backup_schedule(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """Return automatic local backup schedule configuration."""
    return ok_response(_svc(request, db).get_backup_schedule())


@router.put("/schedule")
def update_backup_schedule(
    body: BackupScheduleUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Update automatic local backup schedule configuration."""
    return ok_response(
        _svc(request, db).update_backup_schedule(
            body.auto_backup_enabled,
            body.auto_backup_time,
            body.auto_backup_keep,
        )
    )


@router.get("/archives")
def list_archives(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """List local backup ZIP archives ordered newest first."""
    items = _svc(request, db).list_local_backups()
    return ok_response({"items": items, "total": len(items)})


@router.post("/archives", status_code=201)
def create_archive(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """Create a local backup ZIP archive and prune excess archives per retention policy."""
    return ok_response(_svc(request, db).create_local_backup())


@router.get("/archives/{filename:path}/download")
def download_archive(
    filename: str,
    request: Request,
    db: Database = Depends(get_db),
) -> Response:
    """Download a local backup ZIP archive by filename."""
    name, zip_bytes = _svc(request, db).read_local_backup(filename)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@router.post("/archives/{filename:path}/restore")
def restore_archive(
    filename: str,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Restore worklog files and rebuild SQLite index from a local backup archive."""
    return ok_response(_svc(request, db).restore_local_backup(filename))


@router.delete("/archives/{filename:path}")
def delete_archive(
    filename: str,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Delete a local backup ZIP archive by filename."""
    _svc(request, db).delete_local_backup(filename)
    return ok_response({"deleted": filename})
