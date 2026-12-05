"""Pydantic schemas for scoped API tokens and webhook inbox ingest."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.record import RecordType


class TokenCreateRequest(BaseModel):
    """Request body for creating a scoped API token."""

    name: str = Field(..., min_length=1, max_length=64)
    expires_days: int | None = Field(default=None, ge=1, le=3650)


class IngestInboxRequest(BaseModel):
    """Request body for external webhook / shortcut inbox ingestion."""

    title: str = ""
    content: str = ""
    text: str = ""
    body: str = ""
    type: RecordType = "inbox"
    tags: list[str] = Field(default_factory=list)
    source_url: str = Field(default="", max_length=2048)
    project_id: str | None = None
    record_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
