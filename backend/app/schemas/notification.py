"""Pydantic schemas for notification channels, schedules, and triggers."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ChannelType = Literal["feishu", "dingtalk", "webhook", "email"]
EventType = Literal["daily_summary", "overdue_reminder"]

_TIME_HHMM_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"


class NotificationChannelCreate(BaseModel):
    """Request body for creating a notification channel."""

    name: str = Field(..., min_length=1, max_length=64)
    channel_type: ChannelType
    config: dict[str, Any]
    is_enabled: bool = True


class NotificationChannelUpdate(BaseModel):
    """Request body for updating a notification channel."""

    name: str | None = Field(default=None, min_length=1, max_length=64)
    channel_type: ChannelType | None = None
    config: dict[str, Any] | None = None
    is_enabled: bool | None = None


class NotificationScheduleUpdate(BaseModel):
    """Request body for updating daily summary and overdue reminder schedules."""

    daily_summary_enabled: bool
    daily_summary_time: str = Field(..., pattern=_TIME_HHMM_PATTERN)
    overdue_reminder_enabled: bool
    overdue_reminder_time: str = Field(..., pattern=_TIME_HHMM_PATTERN)


class NotificationTriggerRequest(BaseModel):
    """Request body for manually triggering a notification event."""

    event_type: EventType
