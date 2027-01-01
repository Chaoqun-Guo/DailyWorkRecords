"""System, auth, and health endpoints (A-170 ~ A-175)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import __version__
from app.auth import (
    authenticate_user,
    change_admin_password,
    invalidate_tokens,
    require_auth,
    verify_admin_password,
)
from app.config import Settings, request_id_ctx
from app.database import Database, get_db
from app.plugins.reset import PluginDataSelection
from app.schemas.auth import ChangePasswordRequest, LoginRequest
from app.schemas.common import ok_response
from app.services.integrity_service import IntegrityService
from app.services.import_tx_service import ImportTxService
from app.services.llm_service import (
    get_llm_runtime_config,
    test_llm_connection,
    update_llm_runtime_config,
)
from app.services.system_init_service import InitResourceId, SystemInitService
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
    if db.maintenance_gate.is_recovery_locked():
        return JSONResponse({"status": "recovery_required"}, status_code=503)

    try:
        with db.read_conn() as conn:
            conn.execute("SELECT 1").fetchone()
            conn.execute("SELECT count(*) FROM records_fts").fetchone()
    except Exception:
        sqlite_status = "error"
        fts5_status = "error"

    try:
        with db.maintenance_gate.writer_guard("health.probe"):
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
        "version": __version__,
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


class VerifyPasswordRequest(BaseModel):
    password: str


@router.post("/auth/verify-password")
def verify_password_endpoint(
    body: VerifyPasswordRequest,
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Verify admin password for high-risk dual confirmation dialogs."""
    verify_admin_password(db, request.app.state.settings, body.password)
    return ok_response({"verified": True})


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
            "version": __version__,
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
    strict: bool = False,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    service = IntegrityService(db, request.app.state.settings)
    return ok_response(service.check_strict() if strict else service.check())


@router.get("/system/governance-preview")
def governance_preview(request: Request, _user: dict[str, Any] = Depends(require_auth),
                       db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(IntegrityService(db, request.app.state.settings).governance_preview())


@router.get("/system/recovery/status")
def system_recovery_status(
    request: Request,
    tx_id: str | None = Query(default=None, pattern=r"^tx-[0-9a-f]{12,32}$"),
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Return read-only status of RECOVERY_REQUIRED.lock and active import transaction."""
    tx_svc = ImportTxService(db, request.app.state.settings)
    lock_info = active_tx = transaction = None
    if os.path.lexists(tx_svc.recovery_lock_path):
        try:
            info = json.loads(tx_svc.recovery_lock_path.read_text(encoding="utf-8"))
            lock_info = {k: info.get(k) for k in ("tx_id", "state", "snapshot_filename", "reason")}
            if info.get("operation") == "system.initialize":
                lock_info["operation"] = "system.initialize"
                lock_info["check_available"] = bool(info.get("snapshot_filename") and info.get("snapshot_sha256"))
        except (OSError, ValueError, AttributeError):
            lock_info = {"raw_present": True}
    try:
        if os.path.lexists(tx_svc.active_tx_path):
            active = tx_svc._read_record(tx_svc.active_tx_path)
            active_tx = {k: active[k] for k in ("tx_id", "state")}
        if tx_id and os.path.lexists(tx_svc._state_path(tx_id)):
            record = tx_svc._read_record(tx_svc._state_path(tx_id))
            if record["tx_id"] != tx_id:
                raise ValueError("事务标识冲突")
            transaction = {"tx_id": tx_id, "state": record["state"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AppError("E-5003", "事务状态无法核验，请检查恢复日志", status_code=503) from exc
    return ok_response(
        {
            "recovery_locked": db.maintenance_gate.is_recovery_locked(),
            "lock_info": lock_info,
            "active_tx": active_tx,
            "transaction": transaction,
            "gate": db.maintenance_gate.status(),
        }
    )


@router.get("/system/recovery/initialization-check")
def check_initialization_snapshot(
    request: Request, _user: dict[str, Any] = Depends(require_auth), db: Database = Depends(get_db)
) -> JSONResponse:
    """Frozen diagnostic only. No client-supplied filename or destination."""
    from app.exceptions import AppError
    from app.services.system_backup_service import SystemBackupService

    settings = request.app.state.settings
    lock = ImportTxService(db, settings).recovery_lock_path
    try:
        info = json.loads(lock.read_bytes()) if lock.is_file() and not lock.is_symlink() else {}
        if info.get("operation") == "system.initialize" and info.get("snapshot_filename") and info.get("snapshot_sha256"):
            result = SystemBackupService(db, settings).rehearse(info["snapshot_filename"], info["snapshot_sha256"])
            return JSONResponse(ok_response(result), headers={"Cache-Control": "no-store"})
    except (OSError, ValueError, AttributeError):
        pass
    raise AppError("E-4009", "没有可核对摘要的初始化恢复点，请保留现场并人工核查", 409)


@router.post("/system/recovery/unlock")
async def system_recovery_unlock(
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Unlock RECOVERY_REQUIRED.lock only after full DB, strict integrity, and fingerprint verification."""
    from starlette.concurrency import run_in_threadpool

    result = await run_in_threadpool(ImportTxService(db, request.app.state.settings).unlock_recovery)
    request.app.state.start_business()
    return ok_response(result, message="恢复锁定已核验解除")


@router.get("/system/initialize/preview")
def system_initialize_preview(
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Preview selectable system resources and current item counts before initialization."""
    return ok_response(SystemInitService(db, request.app.state.settings).preview(request.app.state.plugin_manager))


@router.post("/system/initialize")
def system_initialize(
    body: SystemInitializeRequest,
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Selectively initialize checked system resources across SQLite and disk."""
    settings: Settings = request.app.state.settings
    if body.confirm_text != "INIT":
        from app.exceptions import AppError

        raise AppError("E-3001", "二次确认关键词必须为 INIT", status_code=400)
    verify_admin_password(db, settings, body.admin_password)
    plugin_manager = getattr(request.app.state, "plugin_manager", None)
    res = SystemInitService(db, settings).initialize(
        list(body.resources), plugin_manager=plugin_manager
    )
    return ok_response(res, message=f"已完成 {len(res['initialized'])} 项资源初始化")


class LLMConfigUpdateRequest(BaseModel):
    api_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False


class LLMConfigTestRequest(BaseModel):
    api_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class SystemInitializeRequest(BaseModel, extra="forbid"):
    resources: list[InitResourceId | PluginDataSelection] = Field(..., min_length=1)
    confirm_text: str
    admin_password: str = Field(..., min_length=1, repr=False)


@router.get("/system/llm-config")
def get_llm_config(
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(get_llm_runtime_config(db, request.app.state.settings))


@router.put("/system/llm-config")
def put_llm_config(
    body: LLMConfigUpdateRequest,
    request: Request,
    _user: dict[str, Any] = Depends(require_auth),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    updated = update_llm_runtime_config(
        db,
        request.app.state.settings,
        api_url=body.api_url,
        model=body.model,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
    )
    return ok_response(updated, message="AI 模型配置已保存并即时生效")


@router.post("/system/llm-config/test")
def probe_llm_config(
    request: Request,
    body: LLMConfigTestRequest | None = None,
    _user: dict[str, Any] = Depends(require_auth),
) -> dict[str, Any]:
    current = request.app.state.settings
    temp_settings = Settings.model_construct(
        **{
            **current.model_dump(),
            "llm_api_url": (body.api_url.strip().rstrip("/") if body and body.api_url is not None else current.llm_api_url),
            "llm_model": (body.model.strip() if body and body.model is not None else current.llm_model),
            "llm_api_key": (
                body.api_key.strip()
                if body and body.api_key is not None and body.api_key.strip()
                else current.llm_api_key
            ),
        }
    )
    return ok_response(test_llm_connection(temp_settings))


@router.get("/system/performance")
def performance(_user: dict[str, Any] = Depends(require_auth), db: Database = Depends(get_db)):
    import sys

    peak = None
    try:
        import resource
        usage = resource.getrusage(resource.RUSAGE_SELF)
        peak = round(usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024), 1)
    except (ImportError, OSError):
        pass
    current = db.connection_stats()
    counts = {key: current[key] for key in ("active_connections", "active_transactions",
                                             "open_cursors", "in_flight_queries")}
    return ok_response({**db.query_stats(), **counts, "peak_mib": peak,
                        "cpu_seconds": round(time.process_time(), 2)})
