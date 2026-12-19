"""Report Pydantic schemas."""

from datetime import date as calendar_date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

ReportPolishStyle = Literal["concise", "executive", "technical"]


class _ReportPeriod(BaseModel):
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
    content: str = Field(..., min_length=1)


class ReportPolishRequest(BaseModel):
    style: ReportPolishStyle = "concise"
    instructions: str = Field(default="", max_length=500)
