"""Pydantic schemas for work records, Inbox, batch operations, and versions."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

RecordType = Literal["note", "log", "snippet", "meeting", "idea", "inbox"]
RecordStatus = Literal["active", "inbox", "organized", "archived"]
RecordSource = Literal["inbox", "manual", "backfill"]


class _RecordDate(BaseModel):
    @field_validator("record_date", check_fields=False)
    @classmethod
    def validate_day(cls, value: str | None) -> str | None:
        if value:
            date.fromisoformat(value)
        return value


class RecordCreate(_RecordDate):
    confirm_cross_project: bool = Field(default=False, strict=True)
    title: str = ""
    content: str = ""
    type: RecordType = "note"
    record_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    project_id: str | None = None
    task_id: str | None = None
    problem_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    source: RecordSource = "manual"
    status: RecordStatus | None = None


class RecordUpdate(_RecordDate):
    confirm_cross_project: bool = Field(default=False, strict=True)
    title: str | None = None
    content: str | None = None
    type: RecordType | None = None
    record_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    project_id: str | None = None
    task_id: str | None = None
    problem_id: str | None = None
    tags: list[str] | None = None
    attachments: list[str] | None = None
    status: RecordStatus | None = None


class RecordConvertRequest(BaseModel, extra="forbid", str_strip_whitespace=True):
    target: Literal["task", "problem", "knowledge"]
    title: str | None = Field(default=None, min_length=1, max_length=300)


class RecordClassifyRequest(BaseModel):
    confirm_cross_project: bool = Field(default=False, strict=True)
    title: str | None = None
    type: RecordType = "note"
    project_id: str | None = None
    task_id: str | None = None
    problem_id: str | None = None
    tags: list[str] = Field(default_factory=list)


class RecordBatchRequest(BaseModel):
    confirm_cross_project: bool = Field(default=False, strict=True)
    ids: list[str] = Field(..., min_length=1)
    action: Literal["assign_project", "add_tags", "organize", "delete", "restore"]
    payload: dict[str, Any] = Field(default_factory=dict)


class SuggestedLink(BaseModel):
    kind: Literal["knowledge", "task", "problem", "classification"]
    id: str
    revision: str
    title: str
