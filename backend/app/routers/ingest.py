"""Webhook and shortcut inbox ingestion routes (/api/v1/ingest)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request

from app.auth import require_ingest_auth
from app.config import Settings
from app.database import Database, get_db
from app.exceptions import AppError
from app.repositories.project_repo import ProjectRepo
from app.schemas.common import ok_response
from app.schemas.ingest import IngestInboxRequest
from app.schemas.record import RecordCreate
from app.services.record_service import RecordService

router = APIRouter(
    prefix="/api/v1/ingest",
    tags=["Ingest"],
    dependencies=[Depends(require_ingest_auth)],
)


@router.post("/inbox", status_code=201)
def ingest_inbox(
    body: IngestInboxRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Ingest a quick note into Inbox via scoped API token or admin JWT."""
    settings: Settings = request.app.state.settings
    raw_content = body.content or body.text or body.body
    title = body.title.strip()
    source_url = body.source_url.strip()
    project_id = (body.project_id or "").strip() or None

    if source_url:
        parsed_url = urlparse(source_url)
        if (
            parsed_url.scheme.lower() not in {"http", "https"}
            or not parsed_url.netloc
            or any(ch.isspace() for ch in source_url)
        ):
            raise AppError("E-3001", "source_url 仅支持有效的 http/https 链接", status_code=400)
        if source_url not in raw_content:
            link_md = f"[来源链接]({source_url})"
            raw_content = f"{raw_content}\n\n{link_md}" if raw_content.strip() else link_md

    if not title and not raw_content.strip():
        raise AppError("E-3001", "记录标题与内容不能同时为空", status_code=400)

    if project_id:
        with db.read_conn() as conn:
            project = ProjectRepo.get_by_id(conn, project_id)
        if not project:
            raise AppError("E-2001", "关联项目不存在", status_code=404, detail=project_id)

    status = "inbox" if (not project_id and not title) else "active"
    rec_req = RecordCreate(
        type=body.type,
        title=title,
        content=raw_content,
        project_id=project_id,
        tags=body.tags,
        record_date=body.record_date,
        status=status,
        source="inbox",
    )
    created = RecordService(db, settings).create_record(rec_req)
    return ok_response(created)
