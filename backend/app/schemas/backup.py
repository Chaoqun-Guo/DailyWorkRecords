"""Pydantic schemas for local backup archives and auto-backup schedules."""

from __future__ import annotations

from pydantic import BaseModel, Field


class BackupScheduleUpdate(BaseModel):
    """Request body for updating automatic local backup schedule."""

    auto_backup_enabled: bool
    auto_backup_time: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    auto_backup_keep: int = Field(..., ge=1, le=90)
