"""FastAPI application factory and entry point."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.auth import ensure_auth_initialized
from app.config import (
    Settings,
    get_settings,
    is_test_runtime,
    request_id_ctx,
    setup_logging,
)
from app.database import Database
from app.exceptions import AppError, register_exception_handlers
from app.routers import (
    attachments,
    backup,
    dashboard,
    ingest,
    knowledge,
    mcp,
    notifications,
    plugins as plugins_router,
    problems,
    projects,
    records,
    reports,
    search,
    shares,
    sync,
    system,
    tasks,
    tokens,
    trash,
)
from app.plugins.manager import PluginManager
from app.plugins.install_tx import PluginRuntimeGuard
from app.services.attachment_tx_service import AttachmentTxService
from app.services.file_batch import FileBatch, mutation
from app.services.backup_service import BackupService
from app.services.import_tx_service import ImportTxService
from app.services.llm_service import hydrate_llm_settings
from app.services.notification_service import NotificationService
from app.utils.file_utils import ensure_worklog_dirs

logger = logging.getLogger("worklog.main")


def _resolve_frontend_dir() -> Path | None:
    candidates = [
        Path("/app/static"),
        Path(__file__).resolve().parents[2] / "frontend",
    ]
    for path in candidates:
        if path.is_dir() and (path / "index.html").is_file():
            return path
    return None


def _assert_single_worker_runtime() -> None:
    """Fail-closed startup guard preventing multi-worker bypass of in-process memory gates."""
    for env_key in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = str(os.environ.get(env_key, "")).strip()
        if not raw:
            continue
        try:
            workers = int(raw)
        except ValueError as exc:
            raise AppError(
                "E-5003",
                f"非法的环境变量配置 {env_key}={raw!r}，系统强制要求单 Worker 运行",
                status_code=503,
            ) from exc
        if workers > 1:
            raise AppError(
                "E-5003",
                f"系统禁止多 Worker 模式启动 ({env_key}={workers})，必须单 Worker 运行以保障维护与调度一致",
                status_code=503,
            )

    argv = sys.argv or []
    for idx, arg in enumerate(argv):
        if arg == "--workers" and idx + 1 < len(argv):
            try:
                if int(argv[idx + 1]) > 1:
                    raise AppError(
                        "E-5003",
                        f"系统禁止多 Worker 模式启动 (--workers {argv[idx + 1]})",
                        status_code=503,
                    )
            except ValueError:
                pass
        elif arg.startswith("--workers="):
            val = arg.split("=", 1)[1].strip()
            try:
                if int(val) > 1:
                    raise AppError(
                        "E-5003",
                        f"系统禁止多 Worker 模式启动 (--workers={val})",
                        status_code=503,
                    )
            except ValueError:
                pass


def _is_maintenance_write_route(method: str, path: str) -> bool:
    """Routes that explicitly enter L0-M maintenance_guard() inside their service layer."""
    if method != "POST":
        return False
    if path in (
        "/api/v1/backup/import",
        "/api/v1/backup/inspection",
        "/api/v1/backup/system-archives",
        "/api/v1/system/recovery/unlock",
        "/api/v1/system/initialize",
    ):
        return True
    if re.fullmatch(r"/api/v1/backup/archives/[^/]+/restore", path):
        return True
    return False


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    setup_logging(settings)

    db = Database(settings.db_path)
    plugin_manager = PluginManager(db, settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _assert_single_worker_runtime()
        startup_recovery = ImportTxService(db, settings).recover_on_startup()
        if not startup_recovery.get("recovery_locked"):
            db.check_schema_compatibility()
            attachment = AttachmentTxService(db, settings).recover_on_startup()
            if attachment.get("recovery_locked"):
                startup_recovery = attachment
        batch = FileBatch(db, settings)
        if not startup_recovery.get("recovery_locked") and os.path.lexists(batch.marker):
            try:
                with db.maintenance_gate.maintenance_guard("file_batch.recover"), mutation(batch, "recover"):
                    batch.recover()
            except AppError:
                if not db.maintenance_gate.is_recovery_locked():
                    raise
                startup_recovery = {"status": "failed", "recovery_locked": True}
        _app.state.startup_recovery = startup_recovery
        scheduler_task = None

        def start_business():
            nonlocal scheduler_task
            fresh = db.check_schema_compatibility() == "empty"
            if scheduler_task is not None:
                return
            with db.maintenance_gate.writer_guard("startup"):
                ensure_worklog_dirs(settings.root_path)
                db.init_schema()
                ensure_auth_initialized(db, settings)
                hydrate_llm_settings(db, settings)
                # Empty databases can receive plugin presets on the first mount.
                # Never exempt pre-existing files, or a previously initialized database.
                pdata = settings.data_path / "plugins"
                pristine = fresh and not any(pdata.rglob("*"))
                plugin_manager.mount_plugins(_app)
                if pristine:
                    from app.services.system_init_service import plugin_fingerprints
                    plugin_manager.initial_presets = plugin_fingerprints(pdata)
            scheduler_task = asyncio.create_task(_scheduler_loop())

        async def _scheduler_loop() -> None:
            while True:
                await asyncio.sleep(30)
                try:
                    from app.services.inspection import Inspection
                    await asyncio.to_thread(Inspection(db, settings).run)
                except Exception as exc:
                    logger.warning("Inspection deferred: %s", type(exc).__name__)
                try:
                    def _run_notify_tick() -> None:
                        with db.maintenance_gate.writer_guard("scheduler.notification"):
                            NotificationService(db, settings).run_pending_schedules()

                    await asyncio.to_thread(_run_notify_tick)
                except AppError as exc:
                    if exc.code in ("E-4007", "E-5003"):
                        logger.info("Notification scheduler tick deferred due to maintenance gate")
                    else:
                        logger.warning(
                            "Notification scheduler tick failed",
                            extra={"data": {"error": str(exc)}},
                        )
                except Exception as exc:
                    logger.warning(
                        "Notification scheduler tick failed",
                        extra={"data": {"error": str(exc)}},
                    )
                try:
                    def _run_backup_tick() -> None:
                        with db.maintenance_gate.writer_guard("scheduler.backup"):
                            BackupService(db, settings).run_scheduled_backup()

                    await asyncio.to_thread(_run_backup_tick)
                except AppError as exc:
                    if exc.code in ("E-4007", "E-5003"):
                        logger.info("Backup scheduler tick deferred due to maintenance gate")
                    else:
                        logger.warning(
                            "Backup scheduler tick failed",
                            extra={"data": {"error": str(exc)}},
                        )
                except Exception as exc:
                    logger.warning(
                        "Backup scheduler tick failed",
                        extra={"data": {"error": str(exc)}},
                    )
                try:
                    def _run_plugin_tick() -> None:
                        with db.maintenance_gate.writer_guard("scheduler.plugins"):
                            plugin_manager.run_scheduled_tasks(time.monotonic())

                    await asyncio.to_thread(_run_plugin_tick)
                except AppError as exc:
                    if exc.code in ("E-4007", "E-5003"):
                        logger.info("Plugin scheduler tick deferred due to maintenance gate")
                    else:
                        logger.warning(
                            "Plugin scheduler tick failed",
                            extra={"data": {"error": str(exc)}},
                        )
                except Exception as exc:
                    logger.warning(
                        "Plugin scheduler tick failed",
                        extra={"data": {"error": str(exc)}},
                    )

        _app.state.start_business = start_business
        if startup_recovery.get("recovery_locked"):
            logger.critical("Workspace frozen pending verified recovery")
        else:
            start_business()
        try:
            yield
        finally:
            if scheduler_task is not None:
                scheduler_task.cancel()
                with suppress(asyncio.CancelledError):
                    await scheduler_task

    app = FastAPI(
        title="Personal Worklog & Knowledge Management System",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.maintenance_gate = db.maintenance_gate
    app.state.plugin_manager = plugin_manager
    app.state.share_verifications = shares.ShareVerificationWindow()
    app.add_middleware(PluginRuntimeGuard, manager=plugin_manager)
    app.state.started_at = time.monotonic()

    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:8]}"
        token = request_id_ctx.set(rid)
        try:
            method = request.method.upper()
            path = request.url.path
            if path.startswith("/api/") and request.headers.get("X-Backup-Key") is not None:
                return JSONResponse({"code": "E-4006", "message": "禁止传递备份密钥", "request_id": rid}, 400)
            if db.maintenance_gate.is_recovery_locked() and path.startswith("/api/"):
                allowed = {"/api/v1/auth/login", "/api/v1/system/recovery/unlock"}
                if (method != "GET" and path not in allowed) or path.startswith("/api/v1/plugins/"):
                    return JSONResponse({"code": "E-5003", "message": "恢复未完成，写入冻结", "request_id": rid}, 503)
            exempt_write = (
                path in ("/api/v1/auth/login", "/api/v1/auth/verify-password")
                or _is_maintenance_write_route(method, path)
            )
            if method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/") and not exempt_write:
                try:
                    with db.maintenance_gate.writer_guard(f"http:{method}:{path}"):
                        response = await call_next(request)
                except AppError as exc:
                    response = JSONResponse(
                        status_code=exc.status_code,
                        content={
                            "code": exc.code,
                            "message": exc.message,
                            "detail": exc.detail,
                            "request_id": rid,
                        },
                    )
            else:
                response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            if (path == "/" or path.startswith(("/js/", "/css/"))) and "cache-control" not in response.headers:
                response.headers["Cache-Control"] = "no-cache"
            return response
        finally:
            request_id_ctx.reset(token)

    register_exception_handlers(app)
    app.include_router(system.router)
    app.include_router(dashboard.router)
    app.include_router(records.router)
    app.include_router(tasks.router)
    app.include_router(projects.router)
    app.include_router(problems.router)
    app.include_router(reports.router)
    app.include_router(knowledge.router)
    app.include_router(search.router)
    app.include_router(attachments.router)
    app.include_router(sync.router)
    app.include_router(backup.router)
    app.include_router(trash.router)
    app.include_router(tokens.router)
    app.include_router(ingest.router)
    app.include_router(mcp.router)
    app.include_router(notifications.router)
    app.include_router(shares.admin_router)
    app.include_router(shares.public_router)
    app.include_router(plugins_router.router)

    frontend_dir = _resolve_frontend_dir()
    if frontend_dir is not None:
        for sub in ("css", "js", "vendor"):
            sub_path = frontend_dir / sub
            if sub_path.is_dir():
                app.mount(f"/{sub}", StaticFiles(directory=str(sub_path)), name=sub)

        @app.get("/", include_in_schema=False)
        def serve_index():
            return FileResponse(str(frontend_dir / "index.html"))

        @app.get("/manifest.json", include_in_schema=False)
        def serve_manifest():
            return FileResponse(
                str(frontend_dir / "manifest.json"),
                media_type="application/manifest+json",
            )

        @app.get("/icon.svg", include_in_schema=False)
        def serve_icon():
            return FileResponse(
                str(frontend_dir / "icon.svg"),
                media_type="image/svg+xml",
            )

        @app.get("/sw.js", include_in_schema=False)
        def serve_sw():
            return FileResponse(
                str(frontend_dir / "sw.js"),
                media_type="application/javascript",
                headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
            )

    return app


_default_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if not is_test_runtime()[0]:
    app = create_app()
