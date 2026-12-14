"""Notification channels, schedule, trigger, and delivery logs routes (/api/v1/notifications)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response
from app.schemas.notification import (
    NotificationChannelCreate,
    NotificationChannelUpdate,
    NotificationScheduleUpdate,
    NotificationTriggerRequest,
)
from app.services.notification_service import NotificationService

router = APIRouter(
    prefix="/api/v1/notifications",
    tags=["Notifications"],
    dependencies=[Depends(require_auth)],
)


def _svc(request: Request, db: Database) -> NotificationService:
    return NotificationService(db, request.app.state.settings)


@router.get("/channels")
def list_channels(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    items = _svc(request, db).list_channels()
    return ok_response({"items": items, "total": len(items)})


@router.post("/channels", status_code=201)
def create_channel(
    body: NotificationChannelCreate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).create_channel(body))


@router.put("/channels/{channel_id}")
def update_channel(
    channel_id: str,
    body: NotificationChannelUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).update_channel(channel_id, body))


@router.delete("/channels/{channel_id}")
def delete_channel(
    channel_id: str,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).delete_channel(channel_id))


@router.post("/channels/{channel_id}/test")
def test_channel(
    channel_id: str,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).test_channel(channel_id))


@router.get("/schedule")
def get_schedule(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_schedule())


@router.put("/schedule")
def update_schedule(
    body: NotificationScheduleUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).update_schedule(body))


@router.post("/trigger")
def trigger_notification(
    body: NotificationTriggerRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    result = _svc(request, db).trigger(body.event_type)
    if not result["sent_count"]:
        failed = result["failed_count"] > 0
        message = f'全部 {result["failed_count"]} 个通知渠道发送失败' if failed else "没有已启用的通知渠道"
        return JSONResponse(status_code=502 if failed else 409, content={
            **ok_response(result, message), "code": "E-5002" if failed else "E-3001"
        })
    return ok_response(result)


@router.get("/logs")
def list_logs(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).list_logs(limit=limit)
    return ok_response({"items": items, "total": len(items)})


@router.delete("/logs")
def clear_logs(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """Clear all notification delivery logs."""
    return ok_response(_svc(request, db).clear_logs(), message="推送日志已清空")
