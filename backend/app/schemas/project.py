"""Project and Milestone Pydantic schemas."""

from typing import Literal
from datetime import date
from pydantic import BaseModel, Field, field_validator

from app.schemas.task import TaskStatus

ProjectStatus = Literal["active", "paused", "completed", "archived"]
MilestoneStatus = Literal["pending", "completed", "missed"]


class ProjectPlan(BaseModel):
    goal: str = Field(default="", max_length=2000)
    start: str = Field(default="", pattern=r"^(?:\d{4}-\d{2}-\d{2})?$")
    end: str = Field(default="", pattern=r"^(?:\d{4}-\d{2}-\d{2})?$")
    parents: dict[str, str] = Field(default_factory=dict, max_length=5000, exclude_if=lambda v: not v)
    durations: dict[str, int] = Field(default_factory=dict, max_length=5000, exclude_if=lambda v: not v)
    predecessors: dict[str, str] = Field(default_factory=dict, max_length=5000)

    @field_validator("durations", mode="before")
    @classmethod
    def validate_days(cls, values):
        if not isinstance(values, dict) or any(type(v) is not int or not 1 <= v <= 3650 for v in values.values()):
            raise ValueError("预计工期应为 1 至 3650 个自然日")
        return values

    @field_validator("start", "end")
    @classmethod
    def validate_day(cls, value, info):
        if value:
            date.fromisoformat(value)
            if info.field_name == "end" and info.data.get("start", "") > value:
                raise ValueError("项目结束日期早于起始日期")
        return value


class ProjectCreate(BaseModel):
    template: Literal["blank", "delivery", "research"] = "blank"
    name: str = Field(..., min_length=1)
    slug: str | None = None
    description: str = ""
    content: str = ""
    status: ProjectStatus = "active"


class ProjectUpdate(BaseModel):
    expected_content: str | None = None
    expected_name: str | None = None
    expected_description: str | None = None
    plan: ProjectPlan | None = None
    expected_plan: ProjectPlan | None = None
    name: str | None = Field(default=None, min_length=1)
    description: str | None = None
    content: str | None = None
    status: ProjectStatus | None = None


MilestoneStatus = Literal["pending", "completed", "missed"]
MilestoneSourceType = Literal["custom", "task", "record", "problem", "timeline"]


class _Calendar(BaseModel):
    @field_validator("target_date", check_fields=False)
    @classmethod
    def calendar_date(cls, value):
        if value:
            date.fromisoformat(value)
        return value


class MilestoneCreate(_Calendar):
    title: str = ""
    description: str = ""
    target_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    status: MilestoneStatus = "pending"
    source_type: MilestoneSourceType = "custom"
    source_id: str | None = None


class ProjectKnowledgeLinkCreate(BaseModel):
    article_id: str = Field(..., min_length=1)


class MilestoneAlignment(BaseModel):
    task_status: TaskStatus
    milestone_status: MilestoneStatus


class MilestoneUpdate(_Calendar):
    title: str | None = Field(default=None, min_length=1)
    description: str | None = None
    target_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    status: MilestoneStatus | None = None


class ProjectSummaryCreate(BaseModel):
    title: str = Field(..., min_length=1)
    content: str = ""


class PlanReview(BaseModel):
    model_config = {"extra": "forbid"}
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: Literal["baseline", "simulate", "apply", "repair"]
    estimates: dict[str, int | None] = Field(default_factory=dict, max_length=5000)
    confirmation: str = ""

    @field_validator("estimates", mode="before")
    @classmethod
    def check_estimates(cls, values):
        if not isinstance(values, dict) or any(
            v is not None and (type(v) is not int or not 1 <= v <= 3650) for v in values.values()
        ):
            raise ValueError("请输入 1 至 3650 的整数或留空")
        return values


class ProjectBaseline(BaseModel):
    saved: str
    tasks: dict[str, str | None]
    done: int = Field(ge=0, strict=True)
    target: str | None
    forecast: str | None

    @field_validator("tasks", "target", "forecast")
    @classmethod
    def check_dates(cls, value):
        for day in value.values() if isinstance(value, dict) else (value,):
            if day is not None and str(date.fromisoformat(day)) != day:
                raise ValueError("日期应为 YYYY-MM-DD")
        return value
