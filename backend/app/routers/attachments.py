"""Attachments upload, authenticated download, and deletion routes (A-140 ~ A-142)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response
from app.services.attachment_service import AttachmentService

router = APIRouter(
    prefix="/api/v1/attachments",
    tags=["Attachments"],
    dependencies=[Depends(require_auth)],
)


def _svc(request: Request, db: Database) -> AttachmentService:
    return AttachmentService(db, request.app.state.settings)


@router.post("/upload", status_code=201)
async def upload_attachment(
    request: Request,
    file: UploadFile = File(...),
    record_id: str | None = Form(default=None),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read()
    res = _svc(request, db).upload(
        filename=file.filename or "upload.bin",
        content_type=file.content_type,
        data=data,
        record_id=record_id,
    )
    return ok_response(res)


@router.get("/{attachment_id}")
def download_attachment(
    attachment_id: str, request: Request, db: Database = Depends(get_db)
) -> FileResponse:
    path, mime, orig_name = _svc(request, db).get_download_info(attachment_id)
    return FileResponse(path=str(path), media_type=mime, filename=orig_name)


@router.delete("/{attachment_id}")
def delete_attachment(
    attachment_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    _svc(request, db).delete_attachment(attachment_id)
    return ok_response(None, message="附件已删除")
