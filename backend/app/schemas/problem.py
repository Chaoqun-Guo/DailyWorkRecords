"""Problem Pydantic schemas."""

from typing import Literal
from pydantic import BaseModel, Field

ProblemStatus = Literal["open", "investigating", "resolved"]
ProblemSeverity = Literal["low", "medium", "high", "critical"]


class ProblemCreate(BaseModel):
    title: str = Field(..., min_length=1)
    phenomenon: str = ""
    root_cause: str = ""
    solution: str = ""
    status: ProblemStatus = "open"
    severity: ProblemSeverity = "medium"
    project_id: str | None = None


class ProblemUpdate(BaseModel):
    confirm_cross_project: bool = Field(default=False, strict=True)
    title: str | None = Field(default=None, min_length=1)
    phenomenon: str | None = None
    root_cause: str | None = None
    solution: str | None = None
    status: ProblemStatus | None = None
    severity: ProblemSeverity | None = None
    project_id: str | None = None


class ProblemStatusUpdate(BaseModel):
    status: ProblemStatus
