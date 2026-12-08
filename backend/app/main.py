"""FastAPI application factory and entry point."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.auth import ensure_auth_initialized
from app.config import Settings, get_settings, request_id_ctx, setup_logging
from app.database import Database
from app.exceptions import register_exception_handlers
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
from app.services.backup_service import BackupService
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


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()
    setup_logging(settings)

    db = Database(settings.db_path)
    plugin_manager = PluginManager(db, settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ensure_worklog_dirs(settings.root_path)
        db.init_schema()
        ensure_auth_initialized(db, settings)
        hydrate_llm_settings(db, settings)

        async def _scheduler_loop() -> None:
            while True:
                await asyncio.sleep(30)
                try:
                    await asyncio.to_thread(
                        NotificationService(db, settings).run_pending_schedules
                    )
                except Exception as exc:
                    logger.warning(
                        "Notification scheduler tick failed",
                        extra={"data": {"error": str(exc)}},
                    )
                try:
                    await asyncio.to_thread(
                        BackupService(db, settings).run_scheduled_backup
                    )
                except Exception as exc:
                    logger.warning(
                        "Backup scheduler tick failed",
                        extra={"data": {"error": str(exc)}},
                    )
                try:
                    await asyncio.to_thread(
                        plugin_manager.run_scheduled_tasks,
                        time.monotonic(),
                    )
                except Exception as exc:
                    logger.warning(
                        "Plugin scheduler tick failed",
                        extra={"data": {"error": str(exc)}},
                    )

        scheduler_task = asyncio.create_task(_scheduler_loop())
        try:
            yield
        finally:
            scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler_task

    app = FastAPI(
        title="Personal Worklog & Knowledge Management System",
        version="2.0.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.plugin_manager = plugin_manager
    app.state.started_at = time.monotonic()

    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        rid = request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:8]}"
        token = request_id_ctx.set(rid)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            path = request.url.path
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
    plugin_manager.mount_plugins(app)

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


app = create_app()
