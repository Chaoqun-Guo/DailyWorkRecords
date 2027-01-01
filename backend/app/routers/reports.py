"""Report API routes (A-090 ~ A-098)."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Query, Request, Response

from app.auth import require_auth
from app.database import Database, get_db
from app.schemas.common import ok_response, paginated_data
from app.schemas.report import (
    DailyReportGenerateRequest,
    MonthlyReportGenerateRequest,
    ReportPolishRequest,
    ReportUpdateRequest,
    WeeklyReportGenerateRequest,
    PortfolioRequest,
)
from app.services.report_service import ReportService

router = APIRouter(
    prefix="/api/v1/reports", tags=["Reports"], dependencies=[Depends(require_auth)]
)


def _svc(request: Request, db: Database) -> ReportService:
    return ReportService(db, request.app.state.settings)


@router.post("/daily/generate")
def generate_daily_report(
    body: DailyReportGenerateRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).generate_daily(body.date, body.force_new_version, body.expected_version))


@router.get("/daily/{target_date}")
def get_daily_report(
    target_date: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_daily(target_date))


@router.put("/daily/{target_date}")
def edit_daily_report(
    target_date: str,
    body: ReportUpdateRequest,
    request: Request,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).edit_daily(target_date, body.content, body.expected_version))


@router.post("/weekly/generate")
def generate_weekly_report(
    body: WeeklyReportGenerateRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(
        _svc(request, db).generate_weekly(body.start_date, body.end_date, body.force_new_version, body.expected_version)
    )


@router.post("/portfolio/generate")
def generate_portfolio(body: PortfolioRequest, request: Request, db: Database = Depends(get_db)):
    from app.services.portfolio import generate
    return ok_response(generate(_svc(request, db), body))


@router.post("/monthly/generate")
def generate_monthly_report(
    body: MonthlyReportGenerateRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).generate_monthly(body.month, body.force_new_version, body.expected_version))


@router.post("/project/{project_id}/generate")
def generate_project_report(
    project_id: str,
    request: Request,
    force_new_version: bool = False,
    expected_version: int | None = Query(None, ge=1),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).generate_project_report(project_id, force_new_version, expected_version))


@router.get("")
def list_reports(
    request: Request,
    type: str | None = None,
    project_id: str | None = None,
    status: str | None = None,
    start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    q: str | None = None,
    sort: Literal["-report_date", "report_date", "-updated_at", "-created_at"] = "-report_date",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    items, total = _svc(request, db).list_reports(
        report_type=type,
        project_id=project_id,
        status=status,
        start_date=start_date,
        end_date=end_date,
        q=q,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return ok_response(paginated_data(items, total, page, page_size))


@router.get("/{report_id}")
def get_report(report_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    return ok_response(_svc(request, db).get_report(report_id))


@router.put("/{report_id}")
def edit_report(
    report_id: str, body: ReportUpdateRequest, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response(_svc(request, db).edit_report(report_id, body.content, body.expected_version))


@router.get("/{report_id}/versions")
def get_report_versions(
    report_id: str, request: Request, db: Database = Depends(get_db)
) -> dict[str, Any]:
    return ok_response({"items": _svc(request, db).get_versions(report_id)})


@router.post("/{report_id}/versions/{version_number}/rollback")
def rollback_report_version(
    report_id: str,
    version_number: int,
    request: Request,
    expected_version: int | None = Query(None, ge=1),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Rollback a report to a specified historical version snapshot."""
    return ok_response(_svc(request, db).rollback_version(report_id, version_number, expected_version))


@router.get("/{report_id}/export")
def export_report_markdown(
    report_id: str, request: Request, db: Database = Depends(get_db)
) -> Response:
    filename, raw = _svc(request, db).export_markdown(report_id)
    return Response(
        content=raw.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/{report_id}/ai-polish")
def ai_polish_report(
    report_id: str,
    request: Request,
    body: ReportPolishRequest = Body(default_factory=ReportPolishRequest),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return ok_response(_svc(request, db).ai_polish(report_id, body.style, body.instructions))


@router.delete("/{report_id}")
def delete_report(report_id: str, request: Request, db: Database = Depends(get_db)) -> dict[str, Any]:
    """Delete a generated report along with its Markdown file and version snapshots."""
    return ok_response(_svc(request, db).delete_report(report_id), message="报告已删除")


@router.get("/{report_id}/sources")
def generation_sources(report_id: str, request: Request, page: int = Query(1, ge=1),
                       db: Database = Depends(get_db)):
    return ok_response(_svc(request, db).generation_sources(report_id, page))
