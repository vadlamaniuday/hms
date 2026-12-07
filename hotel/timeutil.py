from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


def as_dt(value) -> datetime | None:
    """Parse the many date shapes an old hotel system might return.

    Always returns a timezone-aware datetime.  Naive values are assumed to be
    UTC, which keeps comparisons consistent even if the API omits the suffix.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None

    s = str(value).strip()
    if not s:
        return None

    # Normalise common ISO variants.
    s = s.replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        pass

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%H:%M",
        "%H:%M:%S",
        "%I:%M %p",
        "%I%p",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            if fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I%p"):
                # Caller (notice parser) resolves the date; default to today.
                return dt.replace(tzinfo=UTC)
            return dt.replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def minutes_between(a: datetime | None, b: datetime | None) -> float | None:
    if a is None or b is None:
        return None
    return (b - a).total_seconds() / 60.0


def minutes_since(a: datetime | None, b: datetime | None) -> float | None:
    """Return b - a in minutes (positive means b is later)."""
    return minutes_between(a, b)


def add_minutes(dt: datetime | None, minutes: float) -> datetime | None:
    if dt is None:
        return None
    return dt + timedelta(minutes=minutes)


def fmt_hotel(dt: datetime | None) -> str:
    if not dt:
        return "-"
    return dt.strftime("%Y-%m-%d %H:%M")


def resolve_clock_time(text: str, now: datetime) -> datetime | None:
    """Resolve '14:00', '2pm', '2 pm' to a datetime on the hotel day.

    If the parsed time is more than an hour before `now`, assume the notice
    means tomorrow (a late-evening instruction such as "by 06:00").
    """
    if now is None:
        return None
    m = re.search(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b", text)
    if not m:
        m = re.search(r"\b(1[0-2]|0?[1-9])\s*([ap])\.?m\.?\b", text, re.I)
        if m:
            hour = int(m.group(1)) % 12
            if m.group(2).lower() == "p":
                hour += 12
            candidate = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if candidate < now - timedelta(hours=1):
                candidate += timedelta(days=1)
            return candidate
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate < now - timedelta(hours=1):
        candidate += timedelta(days=1)
    return candidate


class HotelClock:
    """Tracks the hotel's clock from every API response."""

    def __init__(self) -> None:
        self.now: datetime | None = None
        self.rate: float | None = None  # hotel seconds per real second
        self.started: datetime | None = None

    def update(self, value) -> None:
        dt = as_dt(value)
        if dt is None:
            return
        self.now = dt
        if self.started is None:
            self.started = dt
