"""Report Pydantic schemas."""

from typing import Literal

from pydantic import BaseModel, Field

ReportPolishStyle = Literal["concise", "executive", "technical"]


class DailyReportGenerateRequest(BaseModel):
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    force_new_version: bool = False


class WeeklyReportGenerateRequest(BaseModel):
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    force_new_version: bool = False


class MonthlyReportGenerateRequest(BaseModel):
    month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    force_new_version: bool = False


class ReportUpdateRequest(BaseModel):
    content: str = Field(..., min_length=1)


class ReportPolishRequest(BaseModel):
    style: ReportPolishStyle = "concise"
    instructions: str = Field(default="", max_length=500)
