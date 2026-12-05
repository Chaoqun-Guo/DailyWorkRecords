"""Project and Milestone Pydantic schemas."""

from typing import Literal
from pydantic import BaseModel, Field

ProjectStatus = Literal["active", "paused", "completed", "archived"]
MilestoneStatus = Literal["pending", "completed", "missed"]


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1)
    slug: str | None = None
    description: str = ""
    content: str = ""
    status: ProjectStatus = "active"


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    description: str | None = None
    content: str | None = None
    status: ProjectStatus | None = None


class MilestoneCreate(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    target_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    status: MilestoneStatus = "pending"


class MilestoneUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1)
    description: str | None = None
    target_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    status: MilestoneStatus | None = None


class ProjectSummaryCreate(BaseModel):
    title: str = Field(..., min_length=1)
    content: str = ""
