"""UTC internally, Asia/Tashkent (or configured zone) only for presentation."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

DEFAULT_FORMAT = "%Y-%m-%d %H:%M:%S %Z"


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_local(value: datetime, tz: ZoneInfo | str) -> datetime:
    if value.tzinfo is None:
        raise ValueError("naive datetimes are not allowed; store timezone-aware UTC values")
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    return value.astimezone(zone)


def format_local(value: datetime, tz: ZoneInfo | str, fmt: str = DEFAULT_FORMAT) -> str:
    return to_local(value, tz).strftime(fmt)
