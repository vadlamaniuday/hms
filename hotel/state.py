from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def default_state() -> dict:
    return {
        "version": 1,
        "run_started": None,
        "last_hotel_time": None,
        "cursor": 0,
        "rooms": {},
        "bookings": {},
        "messages": {},
        "cleaning": {},
        "repairs": {},
        "repair_queue": [],
        "waitlist": {},
        "notices": {},
        "blocks": {},
        "applied_commands": [],
        "notice_clean_done": [],
        "stats": {
            "assignments": 0,
            "moves": 0,
            "checkouts": 0,
            "cleanings_started": 0,
            "cleanings_finished": 0,
            "repairs_started": 0,
            "repairs_finished": 0,
            "messages": 0,
            "replies": 0,
            "escalations": 0,
            "guests_left_waiting": 0,
            "notices": 0,
            "notice_actions": 0,
        },
        "alerted": {},
    }


class Store:
    def __init__(self, path: str):
        self.path = Path(path)

    def load(self) -> dict:
        if not self.path.exists():
            return default_state()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A corrupt state file must not stop the hotel.  Keep a copy for
            # forensics and start from a clean slate.
            try:
                self.path.replace(self.path.with_suffix(".corrupt.json"))
            except OSError:
                pass
            return default_state()
        base = default_state()
        base.update(data or {})
        if not isinstance(base.get("stats"), dict):
            base["stats"] = default_state()["stats"]
        else:
            stats = default_state()["stats"]
            stats.update(base["stats"])
            base["stats"] = stats
        return base

    def save(self, state: dict) -> None:
        state = dict(state)
        # Transient helper used by notice block checks.
        state.pop("_now", None)
        payload = json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def reset(self) -> None:
        if self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".bak")
            try:
                self.path.replace(backup)
            except OSError:
                pass
