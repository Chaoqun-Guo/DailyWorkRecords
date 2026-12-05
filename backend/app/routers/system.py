"""System, auth, and health endpoints (A-170 ~ A-175)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.auth import authenticate_user, change_admin_password, invalidate_tokens, require_auth
from app.config import Settings, request_id_ctx
from app.database import Database, get_db
from app.schemas.auth import ChangePasswordRequest, LoginRequest
from app.schemas.common import ok_response
from app.services.integrity_service import IntegrityService
from app.utils.security_utils import mask_secret
from app.utils.time_utils import now_iso

router = APIRouter(prefix="/api/v1", tags=["System"])


@router.get("/system/health")
def health_check(request: Request, db: Database = Depends(get_db)) -> Any:
    settings: Settings = request.app.state.settings
    started_at: float = request.app.state.started_at

    sqlite_status = "ok"
    fts5_status = "ok"
    writable = False

    try:
        with db.read_conn() as conn:
            conn.execute("SELECT 1").fetchone()
            conn.execute("SELECT count(*) FROM records_fts").fetchone()
    except Exception:
        sqlite_status = "error"
        fts5_status = "error"

    try:
        settings.root_path.mkdir(parents=True, exist_ok=True)
        probe = settings.root_path / f".health.tmp.{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except Exception:
        writable = False

    healthy = sqlite_status == "ok" and fts5_status == "ok" and writable
    payload = {
        "status": "healthy" if healthy else "degraded",
        "version": "2.0.0",
        "sqlite": sqlite_status,
        "fts5": fts5_status,
        "worklog_writable": writable,
        "timezone": settings.tz,
        "server_time": now_iso(settings.tz),
        "uptime_seconds": int(time.monotonic() - started_at),
    }
    if not healthy:
        return JSONResponse(
            status_code=503,
            content={"code": "E-5002", "message": "服务健康检查异常", "data": payload, "request_id": request_id_ctx.get()},
        )
    return ok_response(payload)


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    token, expires_in = authenticate_user(db, settings, body.password)
    return ok_response(
        {"access_token": token, "token_type": "bearer", "expires_in": expires_in}
    )


@router.post("/auth/logout")
def logout(
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    invalidate_tokens(db, settings)
    return ok_response(None, message="已登出")


@router.post("/auth/change-password")
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    change_admin_password(db, settings, body.old_password, body.new_password)
    return ok_response(None, message="密码已修改，请重新登录")


@router.get("/system/config")
def get_system_config(
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    db_size = settings.db_path.stat().st_size if settings.db_path.exists() else 0
    total_files = sum(
        1
        for p in settings.root_path.rglob("*")
        if p.is_file() and ".tmp" not in p.name
    ) if settings.root_path.exists() else 0

    return ok_response(
        {
            "version": "2.0.0",
            "tz": settings.tz,
            "server_time": now_iso(settings.tz),
            "log_level": settings.log_level,
            "max_upload_size": settings.max_upload_size,
            "sync_enabled": settings.sync_enabled,
            "sync_interval": settings.sync_interval,
            "webdav_url": settings.webdav_url,
            "webdav_user": settings.webdav_user,
            "webdav_pass_masked": mask_secret(settings.webdav_pass),
            "llm_configured": bool((settings.llm_api_key or "").strip()),
            "db_size_bytes": db_size,
            "total_files": total_files,
        }
    )


@router.get("/system/integrity-check")
def integrity_check(
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(IntegrityService(db, request.app.state.settings).check())
