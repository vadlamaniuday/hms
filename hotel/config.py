from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: str = ".env") -> None:
    """Minimal .env loader (no external dependency).

    Existing environment variables always win, so `HOTEL_API_KEY=... python
    main.py` overrides the file.
    """
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    base_url: str = "https://ai-interview.azzurrohotels.com:3007/api/hotel/v1"
    api_key: str = ""

    # Network / pacing.  The brief allows 5 req/s; we deliberately stay far
    # below that because the API is described as an old, fragile system.
    rate_limit: float = 3.0
    timeout: float = 20.0
    poll_seconds: float = 1.0
    rooms_seconds: float = 8.0
    bookings_seconds: float = 25.0
    status_seconds: float = 10.0

    # Hotel policy (in hotel minutes).
    max_wait_minutes: float = 30.0
    clean_deadline_minutes: float = 240.0
    cleaning_duration_minutes: float = 30.0
    repair_deadline_minutes: float = 120.0
    repair_duration_minutes: float = 45.0
    reply_deadline_minutes: float = 120.0
    safety_reply_deadline_minutes: float = 30.0
    # 0 means "assign when the guest arrives".  A positive value pre-assigns
    # rooms for imminent arrivals; the default stays at 0 because a no-show
    # would otherwise hold a room hostage.
    assign_lookahead_minutes: float = 0.0

    # Operational knobs.
    max_cleaners: int = 2
    max_repairers: int = 1
    dry_run: bool = False

    # Files.
    state_file: str = "state.json"
    log_file: str = "hotel.log"
    jsonl_file: str = "hotel-events.jsonl"
    alert_file: str = "alerts.log"
    notice_file: str = "NOTICE.md"
    control_file: str = "control.json"

    # Derived convenience.
    root: Path = field(default_factory=lambda: Path.cwd())

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        return cls(
            base_url=os.environ.get("HOTEL_BASE_URL", cls.base_url),
            api_key=os.environ.get("HOTEL_API_KEY", ""),
            rate_limit=_float("HOTEL_RATE_LIMIT", 3.0),
            timeout=_float("HOTEL_TIMEOUT", 20.0),
            poll_seconds=_float("HOTEL_POLL_SECONDS", 1.0),
            rooms_seconds=_float("HOTEL_ROOMS_SECONDS", 8.0),
            bookings_seconds=_float("HOTEL_BOOKINGS_SECONDS", 25.0),
            status_seconds=_float("HOTEL_STATUS_SECONDS", 10.0),
            max_wait_minutes=_float("HOTEL_MAX_WAIT_MINUTES", 30.0),
            clean_deadline_minutes=_float("HOTEL_CLEAN_DEADLINE_MINUTES", 240.0),
            cleaning_duration_minutes=_float("HOTEL_CLEANING_DURATION_MINUTES", 30.0),
            repair_deadline_minutes=_float("HOTEL_REPAIR_DEADLINE_MINUTES", 120.0),
            repair_duration_minutes=_float("HOTEL_REPAIR_DURATION_MINUTES", 45.0),
            reply_deadline_minutes=_float("HOTEL_REPLY_DEADLINE_MINUTES", 120.0),
            safety_reply_deadline_minutes=_float("HOTEL_SAFETY_REPLY_DEADLINE_MINUTES", 30.0),
            assign_lookahead_minutes=_float("HOTEL_ASSIGN_LOOKAHEAD_MINUTES", 0.0),
            max_cleaners=int(_float("HOTEL_MAX_CLEANERS", 2)),
            max_repairers=int(_float("HOTEL_MAX_REPAIRERS", 1)),
            dry_run=_bool("HOTEL_DRY_RUN", False),
            state_file=os.environ.get("HOTEL_STATE_FILE", "state.json"),
            log_file=os.environ.get("HOTEL_LOG_FILE", "hotel.log"),
            jsonl_file=os.environ.get("HOTEL_JSONL_FILE", "hotel-events.jsonl"),
            alert_file=os.environ.get("HOTEL_ALERT_FILE", "alerts.log"),
            notice_file=os.environ.get("HOTEL_NOTICE_FILE", "NOTICE.md"),
            control_file=os.environ.get("HOTEL_CONTROL_FILE", "control.json"),
        )
