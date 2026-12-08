"""Webhook, browser clipper, and bot gateway ingestion routes (/api/v1/ingest)."""

from __future__ import annotations

import hmac
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Body, Depends, Header, Request

from app.auth import authenticate_scoped_token, require_ingest_auth, require_scoped_auth
from app.config import Settings
from app.database import Database, get_db
from app.exceptions import AppError
from app.plugins.sdk import emit_app_event
from app.repositories.project_repo import ProjectRepo
from app.schemas.common import ok_response
from app.schemas.ingest import IngestClipRequest, IngestInboxRequest
from app.schemas.knowledge import KnowledgeCreate
from app.schemas.record import RecordCreate
from app.services.knowledge_service import KnowledgeService
from app.services.record_service import RecordService

router = APIRouter(
    prefix="/api/v1/ingest",
    tags=["Ingest"],
)


def _validate_http_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or any(ch.isspace() for ch in cleaned)
    ):
        raise AppError("E-3001", "URL 仅支持有效的 http/https 链接", status_code=400)
    return cleaned


@router.post("/inbox", status_code=201)
def ingest_inbox(
    body: IngestInboxRequest,
    request: Request,
    _auth: dict[str, Any] = Depends(require_ingest_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Ingest a quick note into Inbox via scoped API token or admin JWT."""
    settings: Settings = request.app.state.settings
    raw_content = body.content or body.text or body.body
    title = body.title.strip()
    source_url = _validate_http_url(body.source_url)
    project_id = (body.project_id or "").strip() or None

    if source_url and source_url not in raw_content:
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


@router.post("/clip", status_code=201)
def ingest_clip(
    body: IngestClipRequest,
    request: Request,
    _auth: dict[str, Any] = Depends(require_scoped_auth("clipper:write", "ingest:write")),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """One-click web clip endpoint for browser extension companion."""
    settings: Settings = request.app.state.settings
    source_url = _validate_http_url(body.url)
    title = body.title.strip()
    parts = [p.strip() for p in (body.selection_text, body.content_markdown) if p and p.strip()]
    content = "\n\n".join(parts) or (f"[网页剪藏]({source_url})" if source_url else title)
    if source_url and source_url not in content:
        content = f"> 来源：[{source_url}]({source_url})\n\n{content}"
    tags = [t.strip() for t in body.tags if str(t).strip()] or ["网页剪藏"]

    if body.target == "knowledge":
        art = KnowledgeService(db, settings).create_article(
            KnowledgeCreate(
                type="article",
                title=title,
                content=content,
                source_url=source_url,
                project_id=body.project_id or None,
                tags=tags,
            )
        )
        emit_app_event(request, "clip.saved", {
            "id": art["id"],
            "entity_type": "knowledge",
            "title": art["title"],
            "content": content,
            "source_url": source_url,
            "tags": tags,
        })
        return ok_response({"entity_type": "knowledge", "id": art["id"], "title": art["title"]})

    rec = RecordService(db, settings).create_record(
        RecordCreate(
            type="note",
            title=title,
            content=content,
            project_id=body.project_id or None,
            tags=tags,
            status="active",
            source="inbox",
        )
    )
    emit_app_event(request, "clip.saved", {
        "id": rec["id"],
        "entity_type": "record",
        "title": rec["title"],
        "content": content,
        "source_url": source_url,
        "tags": tags,
    })
    return ok_response({"entity_type": "record", "id": rec["id"], "title": rec["title"]})


@router.post("/bot-webhook")
def ingest_bot_webhook(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
    authorization: str | None = Header(default=None),
    x_worklog_token: str | None = Header(default=None, alias="X-Worklog-Token"),
    x_telegram_secret: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Bidirectional IM bot webhook receiver delegating to im-bot-gateway plugin."""
    mgr = request.app.state.plugin_manager
    if not mgr.is_enabled("im-bot-gateway"):
        raise AppError("E-4004", "插件 im-bot-gateway 当前已停用", status_code=403)

    # Authenticate via scoped token/JWT OR configured plugin verify secret
    raw_token = (x_worklog_token or "").strip()
    if not raw_token and authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization[7:].strip()

    if raw_token:
        authenticate_scoped_token(request, db, raw_token, {"bot:chat", "ingest:write"})
    else:
        pctx = mgr._contexts.get("im-bot-gateway")
        expected_secret = str(pctx.config.get("webhook_verify_token", "") if pctx else "").strip()
        supplied_secret = str(
            x_telegram_secret
            or payload.get("token")
            or payload.get("secret")
            or (payload.get("header") or {}).get("token")
            or ""
        ).strip()
        if not expected_secret or not supplied_secret or not hmac.compare_digest(expected_secret, supplied_secret):
            raise AppError("E-1002", "机器人回调鉴权失败", status_code=401)

    res = mgr.dispatch_im_bot(payload)
    if isinstance(res, dict) and "_raw_response" in res:
        return res["_raw_response"]
    return ok_response(res)
