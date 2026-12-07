"""Pydantic schemas for read-only share links."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ShareEntityType = Literal["record", "knowledge", "report"]
ShareStatusFilter = Literal["active", "revoked", "expired", "inactive"]
ShareBatchAction = Literal["revoke", "delete"]


class ShareCreateRequest(BaseModel):
    """Payload to create a read-only share link."""

    entity_type: ShareEntityType
    entity_id: str = Field(..., min_length=1)
    expires_days: int | None = Field(default=None, ge=1, le=3650)
    password: str | None = Field(default=None, max_length=64)


class ShareVerifyRequest(BaseModel):
    """Payload to verify password for a protected share link."""

    password: str = Field(..., min_length=1, max_length=64)


class ShareBatchRequest(BaseModel):
    """Payload for batch revoke/delete operations on share links."""

    ids: list[str] = Field(..., min_length=1)
    action: ShareBatchAction
