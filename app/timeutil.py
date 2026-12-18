from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from app.errors import ValidationError


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def now_iso() -> str:
    return iso(utcnow())  # type: ignore[return-value]


def parse_dt(value: Optional[str], field: str = "timestamp") -> Optional[datetime]:
    """Parse an ISO-8601 timestamp. Naive values are rejected: publication times must be unambiguous."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError(f"Invalid {field}: expected ISO-8601 date-time, got {value!r}.")
    if dt.tzinfo is None:
        raise ValidationError(f"Invalid {field}: a timezone offset is required (e.g. 2026-01-01T12:00:00Z).")
    return dt.astimezone(timezone.utc)
