"""Report Pydantic schemas."""

from datetime import date as calendar_date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

ReportPolishStyle = Literal["concise", "executive", "technical"]


class _ReportPeriod(BaseModel):
    expected_version: int | None = Field(default=None, ge=1, strict=True)

    @field_validator("date", "start_date", "end_date", "month", check_fields=False)
    @classmethod
    def validate_calendar(cls, value: str | None) -> str | None:
        if value:
            calendar_date.fromisoformat(value + "-01" if len(value) == 7 else value)
        return value


class DailyReportGenerateRequest(_ReportPeriod):
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    force_new_version: bool = False


class WeeklyReportGenerateRequest(_ReportPeriod):
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    force_new_version: bool = False


class MonthlyReportGenerateRequest(_ReportPeriod):
    month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    force_new_version: bool = False


class ReportUpdateRequest(BaseModel):
    expected_version: int | None = Field(default=None, ge=1, strict=True)
    content: str = Field(..., min_length=1)


class ReportPolishRequest(BaseModel):
    style: ReportPolishStyle = "concise"
    instructions: str = Field(default="", max_length=500)


class PortfolioRequest(_ReportPeriod):
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    project_ids: list[str] = Field(min_length=1, max_length=30)
    template: Literal["brief", "detail"]
    force_new_version: bool = False

    @field_validator("project_ids")
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids) or not all(ids):
            raise ValueError("项目选择必须有效且不重复")
        return sorted(ids)
