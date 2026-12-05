"""Dashboard API routes (A-001 ~ A-004)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response
from app.services.dashboard_service import DashboardService

router = APIRouter(
    prefix="/api/v1/dashboard", tags=["Dashboard"], dependencies=[Depends(require_auth)]
)


class DashboardLayoutUpdate(BaseModel):
    order: list[str] = Field(default_factory=list)
    hidden: list[str] = Field(default_factory=list)


def _svc(request: Request, db: Database) -> DashboardService:
    return DashboardService(db, request.app.state.settings)


@router.get("/today")
def dashboard_today(
    request: Request,
    date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_today(date))


@router.get("/stats")
def dashboard_stats(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_stats(days))


@router.get("/recent")
def dashboard_recent(
    request: Request,
    limit: int = Query(default=10, ge=1, le=50),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items = _svc(request, db).get_recent(limit)
    return ok_response({"items": items, "total": len(items)})


@router.get("/projects")
def dashboard_projects(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    items = _svc(request, db).get_projects()
    return ok_response({"items": items, "total": len(items)})


@router.get("/layout")
def get_dashboard_layout(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_layout())


@router.put("/layout")
def update_dashboard_layout(
    body: DashboardLayoutUpdate,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(
        _svc(request, db).update_layout(body.order, body.hidden),
        message="首页概览模块配置已保存",
    )


@router.delete("/layout")
def reset_dashboard_layout(request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).reset_layout(), message="已恢复默认首页概览模块")
