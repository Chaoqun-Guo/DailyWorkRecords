"""Pydantic schemas for scoped API tokens and webhook inbox/clip ingestion."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.record import RecordType

VALID_TOKEN_SCOPES: tuple[str, ...] = (
    "ingest:write",
    "mcp:read",
    "mcp:write",
    "clipper:write",
    "bot:chat",
    "tasks:write",
    "search:read",
)


class TokenCreateRequest(BaseModel):
    """Request body for creating a scoped API token."""

    name: str = Field(..., min_length=1, max_length=64)
    expires_days: int | None = Field(default=None, ge=1, le=3650)
    scopes: list[str] = Field(default_factory=lambda: ["ingest:write"])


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


class IngestClipRequest(BaseModel):
    """Request body for browser extension one-click web clipping."""

    url: str = Field(default="", max_length=2048)
    title: str = Field(..., min_length=1, max_length=240)
    content_markdown: str = Field(default="")
    selection_text: str = Field(default="")
    target: Literal["knowledge", "record"] = "knowledge"
    tags: list[str] = Field(default_factory=list)
    project_id: str | None = None
