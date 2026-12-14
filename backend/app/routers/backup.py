"""Backup export, import, index rebuild, and trash cleanup routes (A-160 ~ A-163)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile

from starlette.concurrency import run_in_threadpool

from app.auth import require_auth
from app.database import Database, get_db
from app.exceptions import AppError
from app.schemas.backup import BackupScheduleUpdate
from app.schemas.common import ok_response
from app.services.backup_service import BackupService
from app.utils.safe_archive import ZipPolicy, read_upload_bounded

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


def _reject_backup_key_header(x_backup_key: str | None) -> None:
    if x_backup_key is not None:
        raise AppError(
            "E-4006",
            "安全限制：禁止通过 HTTP X-Backup-Key 请求头传递系统备份主密钥，统一从只读密钥文件读取",
            status_code=400,
        )


@router.post("/import")
async def import_backup(
    request: Request,
    file: UploadFile = File(...),
    mode: str = Query(default="merge"),
    tx_id: str | None = Query(default=None, pattern=r"^tx-[0-9a-f]{32}$"),
    confirm_replace: bool = Query(default=False),
    form_mode: str | None = Form(default=None, alias="mode"),
    form_confirm_replace: bool | None = Form(default=None, alias="confirm_replace"),
    x_backup_key: str | None = Header(default=None, alias="X-Backup-Key"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _reject_backup_key_header(x_backup_key)
    if ((form_mode is not None and "mode" in request.query_params and form_mode != mode)
            or (form_confirm_replace is not None and "confirm_replace" in request.query_params
                and form_confirm_replace != confirm_replace)):
        raise AppError("E-3001", "导入参数冲突，请重新确认", status_code=400)
    eff_mode = form_mode if form_mode is not None else mode
    eff_confirm = bool(form_confirm_replace if form_confirm_replace is not None else confirm_replace)
    data = await read_upload_bounded(file, ZipPolicy.for_worklog().max_archive_bytes)
    return ok_response(
        await run_in_threadpool(
            _svc(request, db).import_zip, data,
            tx_id=tx_id,
            mode=eff_mode,
            confirm_replace=eff_confirm,
            target_worklog_dir=request.app.state.settings.root_path,
        )
    )


@router.post("/rebuild-index")
def rebuild_index(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    from app.services.file_batch import mutation
    service = _svc(request, db)
    with mutation(service, "index.rebuild"):
        result = service.rebuild_index()
        if not result["rebuilt"]:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=409, content={**ok_response(result), "code": "E-4007",
                                "message": "发现悬空关联或无法读取的文件，保留原索引"})
        return ok_response(result)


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
    mode: str = Query(default="merge"),
    tx_id: str | None = Query(default=None, pattern=r"^tx-[0-9a-f]{32}$"),
    confirm_replace: bool = Query(default=False),
    x_backup_key: str | None = Header(default=None, alias="X-Backup-Key"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Restore worklog files and rebuild SQLite index from a local backup archive."""
    _reject_backup_key_header(x_backup_key)
    return ok_response(
        _svc(request, db).restore_local_backup(
            filename,
            tx_id=tx_id,
            mode=mode,
            confirm_replace=confirm_replace,
            target_worklog_dir=request.app.state.settings.root_path,
        )
    )


@router.delete("/archives/{filename:path}")
def delete_archive(
    filename: str,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Delete a local backup ZIP archive by filename."""
    _svc(request, db).delete_local_backup(filename)
    return ok_response({"deleted": filename})


@router.get("/system-archives")
def list_system_archives(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """List encrypted full-system backup archives ordered newest first."""
    items = _svc(request, db).list_system_backups()
    return ok_response({"items": items, "total": len(items)})


@router.post("/system-archives", status_code=201)
def create_system_archive(
    request: Request,
    x_backup_key: str | None = Header(default=None, alias="X-Backup-Key"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Create an encrypted full-system backup archive using read-only mounted secret key file."""
    _reject_backup_key_header(x_backup_key)
    return ok_response(_svc(request, db).create_system_backup(None))


@router.post("/system-archives/{filename:path}/verify")
def verify_system_archive(
    filename: str,
    request: Request,
    x_backup_key: str | None = Header(default=None, alias="X-Backup-Key"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Decrypt and verify integrity and manifest of a stored archive via read-only key file."""
    _reject_backup_key_header(x_backup_key)
    return ok_response(_svc(request, db).verify_system_backup(filename, None))


@router.get("/system-archives/{filename:path}/download")
def download_system_archive(
    filename: str,
    request: Request,
    db: Database = Depends(get_db),
) -> Response:
    """Download an encrypted full-system backup archive by filename."""
    name, blob = _svc(request, db).read_system_backup(filename)
    return Response(
        content=blob,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )
