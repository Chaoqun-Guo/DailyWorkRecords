"""Timezone-aware date and timestamp helpers."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import get_settings


def is_expired(expires_at: str | None) -> bool:
    """Return True if expires_at is set and current UTC time has reached it."""
    if not expires_at:
        return False
    exp_dt = datetime.fromisoformat(expires_at)
    if exp_dt.tzinfo is None:
        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= exp_dt


def get_tz(tz_name: str | None = None) -> ZoneInfo:
    """Resolve ZoneInfo from explicit name or settings."""
    name = tz_name or get_settings().tz or "Asia/Shanghai"
    return ZoneInfo(name)


def now_dt(tz_name: str | None = None) -> datetime:
    """Return current timezone-aware datetime."""
    return datetime.now(get_tz(tz_name))


def now_iso(tz_name: str | None = None) -> str:
    """Return current ISO 8601 timestamp string (seconds precision with offset)."""
    return now_dt(tz_name).isoformat(timespec="seconds")


def today_str(tz_name: str | None = None) -> str:
    """Return current YYYY-MM-DD date string in configured timezone."""
    return now_dt(tz_name).date().isoformat()


def parse_date(date_str: str) -> date:
    """Parse YYYY-MM-DD string into date object."""
    return date.fromisoformat(date_str)


def iso_week_id(date_str: str) -> str:
    """Convert YYYY-MM-DD into ISO week label like 2026-W49."""
    d = parse_date(date_str)
    iso = d.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def week_bounds(ref_date_str: str | None = None, tz_name: str | None = None) -> tuple[str, str]:
    """Return Monday..Sunday YYYY-MM-DD bounds for the week containing ref_date_str."""
    d = parse_date(ref_date_str) if ref_date_str else now_dt(tz_name).date()
    start = d - timedelta(days=d.weekday())
    end = start + timedelta(days=6)
    return start.isoformat(), end.isoformat()


def month_bounds(month_str: str) -> tuple[str, str]:
    """Return first and last day YYYY-MM-DD for YYYY-MM."""
    year_s, month_s = month_str.split("-")
    year, month = int(year_s), int(month_s)
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}"
