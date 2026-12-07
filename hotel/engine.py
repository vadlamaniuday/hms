from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from .api import ApiError
from .config import Config
from .logging_utils import Logger
from .notices import (
    active_blocks,
    add_block,
    is_blocked,
    notice_markdown,
    parse_notice,
    remove_block,
)
from .rules import (
    TOPIC_ORDER,
    analyze_comment,
    build_reply,
    classify_message,
    extract_rooms,
    infer_room_type,
    is_physical_problem,
    required_rank,
    room_floor,
    room_hard_ok,
    room_key,
    room_score,
    room_type_rank,
    summarize_plan,
)
from .state import Store, default_state
from .timeutil import (
    HotelClock,
    add_minutes,
    as_dt,
    fmt_hotel,
    iso,
    minutes_between,
)

FINISHED_KEYS = (
    "finished",
    "day_finished",
    "complete",
    "completed",
    "done",
    "ended",
)
FINISHED_STATUS = {"finished", "complete", "completed", "ended", "closed", "over"}


def _occupied(value) -> bool:
    if value is None:
        return False
    if isinstance(value, (bool, int, float)):
        return bool(value)
    s = str(value).strip().lower()
    return s not in {"", "0", "false", "no", "none", "null", "free", "vacant"}


def _bool_value(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    s = str(value).strip().lower()
    if s in {"true", "yes", "1", "y", "clean", "in_use", "occupied", "on"}:
        return True
    if s in {"false", "no", "0", "n", "dirty", "free", "vacant", "off", ""}:
        return False
    return default


def _as_int(value, default=0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (list, tuple, dict, set)):
        return len(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class HotelEngine:
    def __init__(self, api, cfg: Config):
        self.api = api
        self.cfg = cfg
        self.store = Store(cfg.state_file)
        self.state = self.store.load()
        self.clock = HotelClock()
        self.log = Logger(cfg.log_file, cfg.jsonl_file, cfg.alert_file)
        self.notice_path = Path(cfg.notice_file)
        self.control_path = Path(cfg.control_file)

        self._last_rooms_at = 0.0
        self._last_bookings_at = 0.0
        self._last_status_at = 0.0
        self._last_heartbeat = 0.0
        self._last_save = 0.0
        self._stop = False
        self._ticks = 0
        self._alert_times: dict[str, float] = {}

    # ------------------------------------------------------------------ boot
    def boot(self) -> None:
        while True:
            status = self._wait_for_day()
            self.clock.update(status.get("hotel_time") or self.api.last_hotel_time)
            if self._new_run_detected():
                self.log.alert(
                    "new hotel day detected (hotel clock moved backwards); "
                    "archiving old state and starting fresh"
                )
                self.store.reset()
                self.state = default_state()
                self.state["run_started"] = iso(self.clock.now)
                self.state["run_started_real"] = time.time()
                self.store.save(self.state)
            try:
                self.refresh_rooms(force=True)
                self.refresh_bookings(force=True)
                break
            except ApiError as exc:
                if exc.status in (404, 409, 410):
                    # The day ended between /status and the snapshot.
                    self.log.info("day ended while booting; waiting for the next one")
                    time.sleep(3)
                    continue
                raise

        if not self.state.get("run_started"):
            self.state["run_started"] = iso(self.clock.now)
            self.state["run_started_real"] = time.time()

        self.reconcile_room_assignments()
        self.sync_cleaning_jobs()
        self._save()

        counts = self.room_counts()
        self.log.info(
            "agent online",
            hotel_time=fmt_hotel(self.clock.now),
            rooms=len(self.state["rooms"]),
            bookings=len(self.state["bookings"]),
            free_clean=counts["free_clean"],
            dirty=counts["dirty"],
            blocked=counts["blocked"],
        )
        self.log.info(
            "policy",
            max_cleaners=self.cfg.max_cleaners,
            max_repairers=self.cfg.max_repairers,
            max_wait_min=self.cfg.max_wait_minutes,
            clean_deadline_min=self.cfg.clean_deadline_minutes,
            reply_deadline_min=self.cfg.reply_deadline_minutes,
            safety_deadline_min=self.cfg.safety_reply_deadline_minutes,
        )
        if self.state.get("notices"):
            open_notices = [
                n for n in self.state["notices"].values() if not n.get("actions_complete")
            ]
            for notice in open_notices:
                self._alert_notice(notice, repeat=False)

    def _wait_for_day(self) -> dict:
        """Wait politely until a hotel day is running (not yet finished)."""
        waited = 0
        while not self._stop:
            try:
                status = self.api.status()
            except ApiError as exc:
                message = str(exc).lower()
                if exc.status in (404, 409, 410) and any(
                    phrase in message
                    for phrase in (
                        "no hotel day",
                        "not running",
                        "not started",
                        "no day",
                        "day is over",
                        "day has ended",
                    )
                ):
                    if waited % 30 == 0:
                        self.log.info(
                            "waiting for a hotel day to start on the candidate page",
                            detail=str(exc)[:140],
                            waited_seconds=waited,
                        )
                    time.sleep(3)
                    waited += 3
                    continue
                raise
            if self._finished(status):
                if waited % 30 == 0:
                    self.log.info(
                        "hotel day is over; waiting for the next day",
                        waited_seconds=waited,
                    )
                time.sleep(3)
                waited += 3
                continue
            return status
        raise SystemExit(0)

    def _new_run_detected(self) -> bool:
        last = as_dt(self.state.get("last_hotel_time"))
        now = self.clock.now
        if last is None or now is None:
            return False
        if now.date() != last.date():
            return True
        if now < last - timedelta(minutes=5):
            return True
        return False

    # --------------------------------------------------------------- main loop
    def run(self, max_ticks: int | None = None) -> None:
        self.boot()
        tick = 0
        while not self._stop:
            if max_ticks is not None and tick >= max_ticks:
                break
            started = time.monotonic()
            try:
                self.tick()
            except KeyboardInterrupt:
                self.log.info("interrupted by user")
                break
            except ApiError as exc:
                if exc.status in (401, 403):
                    self.log.alert(
                        f"API rejected the key (HTTP {exc.status}); stopping instead "
                        "of hammering the server. Check HOTEL_API_KEY."
                    )
                    self._stop = True
                    break
                self.log.error(f"API error in tick: {exc}")
                self._save()
                time.sleep(2.0)
            except Exception as exc:  # keep the hotel running through surprises
                import os
                import traceback

                self.log.error(f"tick failed: {type(exc).__name__}: {exc}")
                if os.environ.get("HOTEL_DEBUG"):
                    traceback.print_exc()
                self._save()
                time.sleep(2.0)
            tick += 1
            elapsed = time.monotonic() - started
            remaining = self.cfg.poll_seconds - elapsed
            if remaining > 0 and not self._stop:
                time.sleep(remaining)
        self._save()
        self.summary()

    def tick(self) -> None:
        self._ticks += 1
        mono = time.monotonic()
        now = self.clock.now

        # 1) poll day status (cheap, but not every tick)
        if now is None or mono - self._last_status_at >= self.cfg.status_seconds:
            try:
                status = self.api.status()
            except ApiError as exc:
                if exc.status == 410:
                    self.log.info("hotel day finished")
                    self._stop = True
                    return
                raise
            self._last_status_at = mono
            self.clock.update(status.get("hotel_time") or self.api.last_hotel_time)
            if self._finished(status):
                self.log.info("hotel day finished")
                self._stop = True
                return

        now = self.clock.now
        self.state["_now"] = iso(now)
        self.state["last_hotel_time"] = iso(now)

        # 2) manual control file
        self.apply_control()

        # 3) room snapshot first, then events (events are newer)
        if mono - self._last_rooms_at >= self.cfg.rooms_seconds:
            self.refresh_rooms()
            self._last_rooms_at = mono

        # 4) events
        events, next_after = self.api.events(self.state.get("cursor", 0))
        self.clock.update(self.api.last_hotel_time)
        self.state["_now"] = iso(self.clock.now)
        if events:
            self.log.event(f"received {len(events)} event(s)", after=self.state.get("cursor"))
        for event in events:
            try:
                self.handle_event(event)
            except Exception as exc:
                self.log.error(
                    f"event handler failed: {type(exc).__name__}: {exc}",
                    event_type=event.get("type") if isinstance(event, dict) else None,
                )
        # Only advance the cursor after the batch has been processed.  A
        # crash mid-batch replays it, and idempotency guards absorb duplicates.
        if next_after is not None and next_after != self.state.get("cursor"):
            self.state["cursor"] = next_after

        # 5) booking report (refreshed hourly by the API, so poll slowly)
        if mono - self._last_bookings_at >= self.cfg.bookings_seconds:
            self.refresh_bookings()
            self._last_bookings_at = mono

        self.reconcile_room_assignments()
        self.sync_cleaning_jobs()
        self.plan_notices()
        self.plan_assignments()
        self.plan_cleaning()
        self.plan_repairs()
        self.retry_replies()
        self.check_deadlines()
        self.heartbeat()

        self._save()

    def _finished(self, status: dict) -> bool:
        if not isinstance(status, dict):
            return False
        for key in FINISHED_KEYS:
            if status.get(key) is True:
                return True
        value = str(status.get("status", "")).strip().lower()
        return value in FINISHED_STATUS

    def _hotel_dt(self, value):
        """Parse an API timestamp, anchoring time-only values to the hotel day.

        A time-only value such as "14:00" is anchored to the hotel clock's
        date, not the real machine date.  Full ISO timestamps pass through.
        """
        dt = as_dt(value)
        if dt is None or self.clock.now is None:
            return dt
        s = str(value).strip()
        if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", s):
            return dt.replace(
                year=self.clock.now.year,
                month=self.clock.now.month,
                day=self.clock.now.day,
            )
        return dt

    # ------------------------------------------------------------- persistence
    def _save(self) -> None:
        self.store.save(self.state)
        self._last_save = time.monotonic()

    # ---------------------------------------------------------------- ingestion
    def refresh_rooms(self, force: bool = False) -> None:
        raw = self.api.rooms()
        self.clock.update(self.api.last_hotel_time)
        now = self.clock.now
        for item in raw:
            if not isinstance(item, dict):
                continue
            key = room_key(item.get("room") or item.get("room_number"))
            if not key or key not in {f"{f}0{s}" for f in range(1, 5) for s in range(1, 6)}:
                continue
            old = self.state["rooms"].get(key, {})
            type_name = item.get("type") or item.get("room_type") or old.get("type")
            rank = (
                room_type_rank(type_name)
                if type_name
                else old.get("type_rank") or infer_room_type(key)
            )
            floor = room_floor(key, item.get("floor") or old.get("floor"))
            clean = _bool_value(item.get("clean"), default=old.get("clean", True))
            cleaner = _bool_value(
                item.get("cleaner_inside"), default=old.get("cleaner_inside", False)
            ) or _occupied(item.get("cleaner_inside"))
            occupied_by = item.get("occupied_by", old.get("occupied_by"))
            was_clean = old.get("clean", True)

            # /rooms can be a moment older than the event stream.  Right after
            # cleaning.finished, a stale snapshot still says "dirty"; trusting
            # it makes us clean the same room forever.  Keep the room clean for
            # a short grace window unless a guest is actually in it.
            if (
                not clean
                and was_clean
                and not _occupied(occupied_by)
                and not cleaner
                and old.get("cleaned_at")
            ):
                cleaned_at = as_dt(old.get("cleaned_at"))
                age = minutes_between(cleaned_at, now)
                if age is not None and age < 5:
                    clean = True

            room = dict(old)
            room.update(
                {
                    "room": key,
                    "floor": floor,
                    "type": type_name or f"rank-{rank}",
                    "type_rank": rank,
                    "occupied_by": occupied_by,
                    "clean": clean,
                    "cleaner_inside": cleaner,
                }
            )
            if clean:
                room["dirty_since"] = None
                self.state["cleaning"].pop(key, None)
            elif not _occupied(occupied_by):
                if not room.get("dirty_since") or was_clean:
                    room["dirty_since"] = iso(now)
                    # A genuinely new dirty period: reset the retry counter.
                    room["clean_attempts"] = 0
            if cleaner and not clean:
                self.state["cleaning"].setdefault(
                    key, {"started": iso(now), "source": "observed"}
                )
            self.state["rooms"][key] = room

    def refresh_bookings(self, force: bool = False) -> None:
        raw = self.api.bookings()
        self.clock.update(self.api.last_hotel_time)
        for item in raw:
            if not isinstance(item, dict):
                continue
            bid = str(item.get("booking_id") or item.get("id") or "")
            if not bid:
                continue
            old = self.state["bookings"].get(bid)
            self._merge_booking(item, old)

    def _merge_booking(self, raw: dict, old: dict | None) -> dict:
        old = old or {}
        bid = str(raw.get("booking_id") or raw.get("id") or old.get("booking_id") or "")
        if not bid:
            return old

        booking = dict(old)
        for key, value in raw.items():
            if key in ("id", "booking"):
                continue
            if value is not None:
                booking[key] = value
        booking["booking_id"] = bid

        guest = booking.get("guest")
        if isinstance(guest, dict):
            booking["guest"] = (
                guest.get("name")
                or guest.get("full_name")
                or guest.get("guest_name")
                or str(guest)
            )
        elif guest is None:
            booking["guest"] = old.get("guest", "")

        booking["room_type"] = booking.get("room_type") or booking.get("type") or "single"
        booking["children"] = _as_int(booking.get("children"))
        booking["step_free"] = _bool_value(
            booking.get("step_free"), default=old.get("step_free", False)
        )

        # Preserve the audit trail even if the API echoes a shorter list.
        history = []
        for room in list(old.get("room_history") or []) + list(raw.get("room_history") or []):
            key = room_key(room)
            if key and key not in history:
                history.append(key)
        if history:
            booking["room_history"] = history

        status = str(booking.get("status") or "").strip().lower()
        status_key = status.replace("-", "_").replace(" ", "_")
        if status:
            booking["status"] = status

        # Local lifecycle flags survive the (hourly, stale) report.
        for flag in (
            "arrived",
            "checked_out",
            "cancelled",
            "left_without_room",
            "assigned_at",
            "arrived_at",
            "checked_out_at",
        ):
            if flag in old:
                booking[flag] = old[flag]

        raw_room = raw.get("room")
        prior_room = room_key(old.get("room") or (raw_room if raw_room not in (None, "", 0) else ""))
        if raw_room not in (None, "", 0):
            if not old.get("room") or not old.get("assigned_at"):
                booking["room"] = room_key(raw_room)
        elif old.get("room") and status not in {"cancelled", "canceled", "checked_out", "departed"}:
            # The report may be up to an hour old; keep our newer assignment.
            booking["room"] = old["room"]

        was_staying = (
            bool(old.get("arrived"))
            or str(old.get("status") or "").lower()
            in {"checked_in", "checked-in", "in_house", "staying"}
        )
        if status_key in {"cancelled", "canceled", "cancel"}:
            booking["cancelled"] = True
            booking["room"] = None
            self.state.get("waitlist", {}).pop(bid, None)
            self._release_room(prior_room, bid, dirty=was_staying)
        elif status_key in {"checked_out", "departed", "checkedout"}:
            booking["checked_out"] = True
            booking["room"] = None
            self._release_room(prior_room, bid, dirty=True)
        elif status_key in {"checked_in", "in_house", "staying", "arrived", "checkedin"}:
            booking["arrived"] = True

        self.state["bookings"][bid] = booking
        return booking

    def _release_room(self, room: str, bid: str, dirty: bool = False) -> None:
        if not room:
            return
        r = self.state["rooms"].get(room)
        if not r:
            return
        occupant = r.get("occupied_by")
        if _occupied(occupant) and str(occupant) != str(bid):
            return
        r["occupied_by"] = None
        if dirty and r.get("clean"):
            r["clean"] = False
            r["dirty_since"] = iso(self.clock.now)

    # ------------------------------------------------------------------ events
    def handle_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        etype = str(event.get("type") or event.get("event_type") or "").strip().lower()
        etype = etype.replace("-", "_")
        if "." not in etype:
            etype = etype.replace("_", ".", 1)
        data = event.get("data") or {}
        if not isinstance(data, dict):
            data = {"value": data}
        occurred = self._hotel_dt(event.get("occurred_at")) or self.clock.now

        if etype == "booking.created":
            booking = self._event_booking(data)
            if booking:
                self.log.event(
                    "booking created",
                    booking_id=booking.get("booking_id"),
                    guest=booking.get("guest"),
                    room_type=booking.get("room_type"),
                    arrival=booking.get("arrival_time"),
                    comment=booking.get("comment") or None,
                    step_free=booking.get("step_free"),
                    children=booking.get("children"),
                )
        elif etype == "booking.changed":
            booking = self._event_booking(data, changes=data.get("changes"))
            if booking:
                self.log.event(
                    "booking changed",
                    booking_id=booking.get("booking_id"),
                    room=booking.get("room"),
                    status=booking.get("status"),
                )
        elif etype == "booking.cancelled":
            bid = _event_booking_id(data)
            booking = self.state["bookings"].get(bid)
            if booking:
                old_room = room_key(booking.get("room"))
                was_staying = bool(booking.get("arrived"))
                booking["cancelled"] = True
                booking["room"] = None
                self._release_room(old_room, bid, dirty=was_staying)
            elif bid:
                # Events can arrive out of order at day start: remember the
                # cancellation so a later booking.created cannot resurrect it.
                self.state["bookings"][bid] = {
                    "booking_id": bid,
                    "cancelled": True,
                    "status": "cancelled",
                    "room": None,
                }
            self.state["waitlist"].pop(bid, None)
            self.log.event("booking cancelled", booking_id=bid)
        elif etype == "guest.arrived":
            bid = _event_booking_id(data)
            if not bid:
                self.log.warn("arrival event without booking id", data=str(data)[:200])
                return
            existed = bid in self.state["bookings"]
            booking = self.state["bookings"].get(bid)
            if booking is None:
                booking = self._merge_booking(dict(data, booking_id=bid), None)
            elif isinstance(data.get("booking"), dict):
                booking = self._merge_booking(data["booking"], booking)
            if not existed:
                # We may have started mid-day or missed the creation event;
                # the booking report has the room type, comment and step-free
                # flag we need to choose a suitable room.
                self.refresh_bookings()
                booking = self.state["bookings"].get(bid, booking)
            booking["arrived"] = True
            booking["arrived_at"] = iso(occurred)
            self.log.event(
                "guest arrived",
                booking_id=bid,
                guest=booking.get("guest"),
                room_type=booking.get("room_type"),
                comment=booking.get("comment") or None,
            )
        elif etype == "guest.checked_out":
            self._handle_checkout(data, occurred)
        elif etype == "message.received":
            self._handle_message(data, occurred)
        elif etype == "cleaning.finished":
            key = room_key(data.get("room") or data.get("room_number"))
            if key:
                self._mark_clean(key)
                self.log.event("cleaning finished", room=key)
        elif etype == "repair.finished":
            key = room_key(data.get("room") or data.get("room_number"))
            if key:
                self._mark_repaired(key)
                self.log.event("repair finished", room=key)
        elif etype == "notice":
            text = (
                data.get("text")
                or data.get("message")
                or data.get("notice")
                or data.get("value")
                or event.get("text")
                or event.get("message")
                or ""
            )
            self.handle_notice(str(text), occurred)
        else:
            self.log.warn("unknown event type", event_type=etype, data=str(data)[:200])

        self.clock.update(event.get("hotel_time") or self.api.last_hotel_time)
        self.state["_now"] = iso(self.clock.now)

    def _event_booking(self, data: dict, changes=None) -> dict | None:
        inner = data.get("booking") if isinstance(data.get("booking"), dict) else {}
        merged = dict(inner)
        for key, value in data.items():
            if key != "booking" and value is not None:
                merged[key] = value

        if isinstance(changes, dict):
            for key, change in changes.items():
                if isinstance(change, dict):
                    if "to" in change:
                        merged[key] = change["to"]
                    elif "new" in change:
                        merged[key] = change["new"]
                    elif "value" in change:
                        merged[key] = change["value"]
                else:
                    merged[key] = change
        elif isinstance(changes, list):
            for change in changes:
                if not isinstance(change, dict):
                    continue
                key = change.get("field") or change.get("key")
                if key:
                    merged[key] = change.get("to", change.get("new", change.get("value")))

        bid = merged.get("booking_id") or merged.get("id")
        if not bid:
            return None
        merged["booking_id"] = str(bid)
        old = self.state["bookings"].get(str(bid))
        booking = self._merge_booking(merged, old)

        # Keep optimistic room occupancy in step with a changed assignment.
        if booking and booking.get("room"):
            key = room_key(booking.get("room"))
            room = self.state["rooms"].setdefault(key, self._room_defaults(key))
            room["occupied_by"] = booking["booking_id"]
        return booking

    def _handle_checkout(self, data: dict, occurred) -> None:
        bid = _event_booking_id(data)
        booking = self.state["bookings"].get(bid)
        room = room_key(
            data.get("room")
            or data.get("room_number")
            or (booking or {}).get("room")
        )
        if booking:
            booking["checked_out"] = True
            booking["checked_out_at"] = iso(occurred)
            booking["room"] = None
        if not room and bid:
            for key, candidate in self.state["rooms"].items():
                if str(candidate.get("occupied_by")) == bid:
                    room = key
                    break
        if room:
            r = self.state["rooms"].setdefault(room, self._room_defaults(room))
            r["occupied_by"] = None
            r["clean"] = False
            r["cleaner_inside"] = False
            r["dirty_since"] = iso(occurred)
            r["cleaned_at"] = None
            r["clean_attempts"] = 0
            self.state["cleaning"].pop(room, None)
        self.state["stats"]["checkouts"] += 1
        self.log.event("guest checked out", booking_id=bid, room=room or None)

    def _handle_message(self, data: dict, occurred) -> None:
        mid = str(data.get("message_id") or data.get("id") or "")
        if not mid:
            self.log.warn("message without id", data=str(data)[:200])
            return
        if mid in self.state["messages"]:
            msg = self.state["messages"][mid]
            if not msg.get("replied"):
                self.try_reply(mid)
            return

        bid = _event_booking_id(data)
        text = str(data.get("text") or data.get("message") or data.get("body") or "")
        topics, escalate = classify_message(text)
        urgent = "safety" in topics
        deadline = add_minutes(
            occurred,
            self.cfg.safety_reply_deadline_minutes
            if urgent
            else self.cfg.reply_deadline_minutes,
        )
        booking = self.state["bookings"].get(bid, {})
        if bid and not booking:
            self.refresh_bookings()
            booking = self.state["bookings"].get(bid, {})
        room = self._resolve_room(booking, text)

        msg = {
            "message_id": mid,
            "booking_id": bid or None,
            "text": text,
            "received_at": iso(occurred),
            "topics": topics,
            "escalate": escalate,
            "deadline": iso(deadline),
            "urgent": urgent,
            "room": room,
            "replied": False,
            "reply_text": None,
            "replied_at": None,
            "attempts": 0,
            "next_attempt": 0.0,
        }
        self.state["messages"][mid] = msg
        self.state["stats"]["messages"] += 1
        if escalate:
            self.state["stats"]["escalations"] += 1

        self.log.event(
            "message received",
            message_id=mid,
            booking_id=bid or None,
            room=room,
            topics=",".join(topics),
            escalate=escalate,
            text=text[:240],
        )

        if urgent:
            self.log.alert(
                f"SAFETY message from {booking.get('guest') or bid or 'guest'}: {text[:180]}"
            )

        if room and ("room_problem" in topics or "safety" in topics) and is_physical_problem(text):
            self.request_repair(
                room,
                reason=f"guest message: {text[:160]}",
                source=f"message:{mid}",
                deadline=add_minutes(occurred, self.cfg.repair_deadline_minutes),
            )

        self.try_reply(mid)

    def _resolve_room(self, booking: dict, text: str = "") -> str | None:
        if booking.get("room"):
            return room_key(booking.get("room"))
        rooms = extract_rooms(text)
        return rooms[0] if rooms else None

    def _mark_clean(self, room: str) -> None:
        r = self.state["rooms"].setdefault(room, self._room_defaults(room))
        r["clean"] = True
        r["cleaner_inside"] = False
        r["dirty_since"] = None
        r["cleaned_at"] = iso(self.clock.now)
        r["clean_attempts"] = 0
        self.state["cleaning"].pop(room, None)
        self.state["stats"]["cleanings_finished"] += 1

    def _mark_repaired(self, room: str) -> None:
        self.state["repairs"].pop(room, None)
        self.state["stats"]["repairs_finished"] += 1
        # Rooms blocked only until repair are released automatically.
        for record in list(self.state.get("blocks", {}).get(room, [])):
            if record.get("auto_unblock"):
                remove_block(self.state, room, record.get("source"))
        self.log.action(
            "repair complete",
            room=room,
            still_blocked=is_blocked(self.state, room),
        )

    # ------------------------------------------------------------------ notices
    def handle_notice(self, text: str, occurred=None) -> dict:
        now = occurred or self.clock.now
        rooms = list(self.state["rooms"].values())
        if not rooms:
            self.refresh_rooms(force=True)
            rooms = list(self.state["rooms"].values())
        notice = parse_notice(text, now, rooms)
        existing = self.state["notices"].get(notice["id"])
        if existing:
            return existing
        self.state["notices"][notice["id"]] = notice
        self.state["stats"]["notices"] += 1
        self.log._emit(
            "NOTICE",
            f"operations notice {notice['id']}: {text[:240]}",
            hotel_time=fmt_hotel(now),
        )
        self._alert_notice(notice, repeat=False)
        self._write_notice_file(notice)
        self.plan_notices()
        return notice

    def _alert_notice(self, notice: dict, repeat: bool = True) -> None:
        rooms = ", ".join(notice.get("rooms") or []) or "-"
        lines = [
            "OPERATIONS NOTICE",
            f"Text: {notice.get('text')}",
            f"Deadline: {notice.get('deadline')} ({notice.get('deadline_text')})",
            f"Categories: {', '.join(notice.get('categories') or []) or '-'}",
            f"Rooms: {rooms}",
            f"Plan: block={notice.get('block_rooms') or '-'} "
            f"move={notice.get('move_rooms') or '-'} "
            f"repair={notice.get('repair_rooms') or '-'}",
            f"Auto-handled: {notice.get('actions_complete')}",
        ]
        if notice.get("manual_needed"):
            lines.append("MANUAL REVIEW RECOMMENDED")
        if repeat:
            self.log.banner(lines, color="\033[35m")
        else:
            self.log.banner(lines, color="\033[35m")
        try:
            self.notice_path.write_text(
                notice_markdown(notice, self.state), encoding="utf-8"
            )
        except OSError:
            pass

    def _write_notice_file(self, notice: dict) -> None:
        try:
            self.notice_path.write_text(
                notice_markdown(notice, self.state), encoding="utf-8"
            )
        except OSError:
            pass

    def plan_notices(self) -> None:
        now = self.clock.now
        for notice in self.state.get("notices", {}).values():
            if notice.get("actions_complete"):
                continue
            if notice.get("no_action"):
                notice["actions_complete"] = True
                continue

            # 1) Blocks / restores.
            for room in notice.get("block_rooms") or []:
                add_block(
                    self.state,
                    room,
                    reason=f"notice {notice['id']}: {notice.get('deadline_text')}",
                    source=f"notice:{notice['id']}",
                    until=None
                    if notice.get("auto_unblock")
                    else as_dt(notice.get("block_until")),
                    auto_unblock=bool(notice.get("auto_unblock")),
                )
            for room in notice.get("restore_rooms") or []:
                remove_block(self.state, room)
                self.log.action("notice restored room", room=room, notice=notice["id"])

            # 2) Repairs.
            for room in notice.get("repair_rooms") or []:
                self.request_repair(
                    room,
                    reason=f"notice {notice['id']}: {notice.get('text', '')[:160]}",
                    source=f"notice:{notice['id']}",
                    deadline=as_dt(notice.get("deadline")),
                )

            # 3) Moves (explicit or severe).  Step-free moves are separate.
            move_rooms = set(notice.get("move_rooms") or [])
            pending = []
            if move_rooms:
                for bid, booking in self.state["bookings"].items():
                    if not _booking_active(booking):
                        continue
                    if room_key(booking.get("room")) in move_rooms:
                        pending.append(booking)
            if notice.get("step_free_move"):
                for bid, booking in self.state["bookings"].items():
                    if not _booking_active(booking):
                        continue
                    if not booking.get("step_free"):
                        continue
                    floor = room_floor(booking.get("room"))
                    if booking.get("room") and floor != 1:
                        pending.append(booking)

            # Deduplicate by booking id.
            seen = set()
            unique_pending = []
            for booking in pending:
                bid = booking.get("booking_id")
                if bid in seen:
                    continue
                seen.add(bid)
                unique_pending.append(booking)

            moves_ok = True
            for booking in unique_pending:
                reason = (
                    "step-free guest moved after lift notice"
                    if booking.get("step_free") and notice.get("step_free_move")
                    else f"moved for notice {notice['id']}"
                )
                if not self.move_booking(booking, reason=reason, exclude=move_rooms):
                    moves_ok = False
                    self._alert_once(
                        f"notice-{notice['id']}-move-{booking.get('booking_id')}",
                        f"cannot move {booking.get('booking_id')} out of room "
                        f"{booking.get('room')} for notice {notice['id']}",
                        cooldown=180,
                    )

            # 4) Cleaning requested by a notice (e.g. deep clean).  The normal
            # cleaner scheduler does the work; here we make sure the room is
            # empty, force a clean even if it looks clean, and wait for the
            # job to be dispatched before completing the notice.
            clean_ok = True
            done_cleans = self.state.setdefault("notice_clean_done", [])
            for room in notice.get("clean_rooms") or []:
                done_key = f"{notice['id']}:{room}"
                if done_key in done_cleans:
                    continue
                r = self.state["rooms"].get(room, {})
                if _occupied(r.get("occupied_by")):
                    clean_ok = False
                    continue
                if r.get("clean") and r.get("notice_clean"):
                    done_cleans.append(done_key)
                    r["notice_clean"] = False
                    continue
                if r.get("clean"):
                    # A deep clean is required even though the room is clean.
                    r["clean"] = False
                    r["dirty_since"] = iso(now)
                r["notice_clean"] = True
                if room in self.state["cleaning"]:
                    # Dispatched; the notice has done its job.
                    continue
                clean_ok = False

            # 5) Completion.
            blocks_ok = all(
                is_blocked(self.state, room)
                for room in notice.get("block_rooms") or []
            )
            # A repair is "handled" as soon as it is queued or dispatched;
            # the notice is about sending the repair person, not waiting for
            # the 45-minute job to finish.
            repairs_ok = all(
                (room in self.state["repairs"])
                or any(
                    job.get("room") == room
                    for job in self.state.get("repair_queue", [])
                )
                for room in notice.get("repair_rooms") or []
            )
            if blocks_ok and repairs_ok and moves_ok and clean_ok and not notice.get("manual_needed"):
                notice["actions_complete"] = True
                self.state["stats"]["notice_actions"] += 1
                self.log.action(
                    "notice actions complete",
                    notice=notice["id"],
                    text=notice.get("text", "")[:120],
                )
                self._write_notice_file(notice)
            else:
                self._write_notice_file(notice)

    # -------------------------------------------------------------- assignment
    def plan_assignments(self) -> None:
        now = self.clock.now
        if now is None:
            return

        # Clean up the waitlist.
        for bid, entry in list(self.state["waitlist"].items()):
            booking = self.state["bookings"].get(bid)
            if (
                not booking
                or not _booking_active(booking)
                or booking.get("room")
            ):
                self.state["waitlist"].pop(bid, None)

        candidates = []
        lookahead = timedelta(minutes=max(0.0, self.cfg.assign_lookahead_minutes))
        for bid, booking in self.state["bookings"].items():
            if not _booking_active(booking) or booking.get("room"):
                continue
            arrival = self._hotel_dt(booking.get("arrival_time"))
            if booking.get("arrived"):
                candidates.append((0, arrival or now, booking))
            elif lookahead.total_seconds() > 0 and arrival is not None:
                delta = arrival - now
                if -timedelta(minutes=self.cfg.max_wait_minutes) <= delta <= lookahead:
                    candidates.append((1, arrival, booking))

        candidates.sort(key=lambda item: (item[0], item[1]))

        for _, _, booking in candidates:
            if not _booking_active(booking) or booking.get("room"):
                continue
            if self.assign_best(booking, reason="arrival"):
                self.log.action(
                    "room assigned",
                    booking_id=booking.get("booking_id"),
                    guest=booking.get("guest"),
                    room=booking.get("room"),
                    room_type=booking.get("room_type"),
                    comment=booking.get("comment") or None,
                    plan=summarize_plan(analyze_comment(booking.get("comment"), booking)),
                )
            elif booking.get("arrived"):
                self._handle_waiting(booking)
            self._save()

    def assign_best(self, booking: dict, reason: str, exclude=None) -> bool:
        exclude = set(exclude or [])
        for key in self.rank_rooms(booking, exclude=exclude):
            if self.do_assign(booking, key, reason=reason):
                return True
        return False

    def rank_rooms(self, booking: dict, exclude=None) -> list[str]:
        exclude = set(exclude or [])
        plan = analyze_comment(booking.get("comment"), booking)
        assigned = self._assigned_rooms()
        bid = str(booking.get("booking_id") or "")
        candidates = []
        for key, room in self.state["rooms"].items():
            if key in exclude:
                continue
            if key in assigned and assigned[key] != bid:
                continue
            if is_blocked(self.state, key):
                continue
            if _occupied(room.get("occupied_by")):
                continue
            if not room.get("clean"):
                continue
            if room.get("cleaner_inside"):
                continue
            if not room_hard_ok(room, booking, plan, relax=False):
                continue
            score = room_score(room, booking, plan) + self._reservation_penalty(
                key, room, booking, plan
            )
            candidates.append((score, key))

        if not candidates:
            # Relax only the soft floor preference (e.g. "ground floor") so a
            # guest still gets a room when the preferred floor is full.
            for key, room in self.state["rooms"].items():
                if key in exclude:
                    continue
                if key in assigned and assigned[key] != bid:
                    continue
                if is_blocked(self.state, key):
                    continue
                if _occupied(room.get("occupied_by")):
                    continue
                if not room.get("clean") or room.get("cleaner_inside"):
                    continue
                if not room_hard_ok(room, booking, plan, relax=True):
                    continue
                score = (
                    room_score(room, booking, plan)
                    - 50
                    + self._reservation_penalty(key, room, booking, plan)
                )
                candidates.append((score, key))

        candidates.sort(key=lambda item: (-item[0], item[1]))
        return [key for _, key in candidates]

    def _future_demand(self) -> tuple[int, int]:
        """Count imminent step-free and family bookings (next 4 hotel hours)."""
        now = self.clock.now
        if now is None:
            return 0, 0
        step_free = 0
        family = 0
        for bid, booking in self.state.get("bookings", {}).items():
            if not _booking_active(booking) or booking.get("room") or booking.get("arrived"):
                continue
            arrival = self._hotel_dt(booking.get("arrival_time"))
            if arrival is None:
                continue
            delta = minutes_between(now, arrival)
            if delta is None or delta < 0 or delta > 240:
                continue
            plan = analyze_comment(booking.get("comment"), booking)
            if booking.get("step_free") or plan.require_floor1:
                step_free += 1
            if required_rank(booking, plan) >= 3:
                family += 1
        return step_free, family

    def _reservation_penalty(self, key: str, room: dict, booking: dict, plan) -> int:
        """Keep scarce floor-1 and family rooms for the guests who need them."""
        step_demand, family_demand = self._future_demand()
        if not step_demand and not family_demand:
            return 0
        free_floor1 = 0
        free_family = 0
        for other_key, other in self.state.get("rooms", {}).items():
            if not other.get("clean") or _occupied(other.get("occupied_by")):
                continue
            if other.get("cleaner_inside") or is_blocked(self.state, other_key):
                continue
            if room_floor(other_key, other.get("floor")) == 1:
                free_floor1 += 1
            if other.get("type_rank") == 3:
                free_family += 1

        penalty = 0
        floor = room_floor(key, room.get("floor"))
        rank = room.get("type_rank") or infer_room_type(key)
        needs_floor1 = bool(booking.get("step_free") or plan.require_floor1)
        if step_demand and not needs_floor1 and floor == 1 and free_floor1 <= step_demand:
            penalty += 250
        if (
            family_demand
            and required_rank(booking, plan) < 3
            and rank == 3
            and free_family <= family_demand
        ):
            penalty += 180
        return penalty

    def _assigned_rooms(self) -> dict[str, str]:
        """Rooms held by active bookings, even if /rooms hasn't caught up."""
        out: dict[str, str] = {}
        for bid, booking in self.state.get("bookings", {}).items():
            if not _booking_active(booking):
                continue
            key = room_key(booking.get("room"))
            if key:
                out[key] = str(bid)
        return out

    def reconcile_room_assignments(self) -> None:
        """Recover an assignment from /rooms after a crash or external move.

        This is what makes a restart safe: if the API shows a room occupied by
        a booking we think is unassigned, adopt that room instead of handing
        the guest a second one.
        """
        bookings = self.state.get("bookings", {})
        for key, room in self.state.get("rooms", {}).items():
            occupied = room.get("occupied_by")
            if not _occupied(occupied):
                continue
            occ = str(occupied).strip()
            match = None
            for bid, booking in bookings.items():
                if not _booking_active(booking):
                    continue
                guest = str(booking.get("guest") or "").strip()
                if occ == str(bid) or (guest and occ.lower() == guest.lower()):
                    match = booking
                    break
            if match is None or match.get("room"):
                continue
            match["room"] = key
            match["assigned_at"] = match.get("assigned_at") or iso(self.clock.now)
            match["assign_reason"] = "reconciled from room snapshot"
            history = match.setdefault("room_history", [])
            if not history or history[-1] != key:
                history.append(key)
            self.log.warn(
                "adopted room assignment from API",
                booking_id=match.get("booking_id"),
                room=key,
            )

    def do_assign(self, booking: dict, room: str, reason: str) -> bool:
        bid = str(booking.get("booking_id"))
        old_room = room_key(booking.get("room"))
        try:
            self.api.assign(bid, room)
        except ApiError as exc:
            self.log.warn(
                "assign rejected",
                booking_id=bid,
                room=room,
                status=exc.status,
                error=str(exc)[:180],
            )
            return False

        now = self.clock.now
        if old_room and old_room != room:
            booking["moved_from"] = old_room
            self.state["stats"]["moves"] += 1
            old = self.state["rooms"].get(old_room)
            if old and not _occupied(old.get("occupied_by")) or (
                old and str(old.get("occupied_by")) == bid
            ):
                old["occupied_by"] = None
        else:
            self.state["stats"]["assignments"] += 1

        booking["room"] = room
        booking["assigned_at"] = iso(now)
        booking["assign_reason"] = reason
        history = booking.setdefault("room_history", [])
        if old_room and old_room != room and old_room not in history:
            history.append(old_room)
        if not history or history[-1] != room:
            history.append(room)
        booking.pop("left_without_room", None)

        r = self.state["rooms"].setdefault(room, self._room_defaults(room))
        r["occupied_by"] = bid
        self.state["waitlist"].pop(bid, None)
        self.log.action(
            "moved guest" if old_room and old_room != room else "assigned room",
            booking_id=bid,
            guest=booking.get("guest"),
            room=room,
            was=old_room or None,
            reason=reason,
        )
        self._save()
        return True

    def move_booking(self, booking: dict, reason: str, exclude=None) -> bool:
        exclude = set(exclude or [])
        old = room_key(booking.get("room"))
        if old:
            exclude.add(old)
        # Never move a guest into a smaller room; rank_rooms enforces type.
        return self.assign_best(booking, reason=reason, exclude=exclude)

    def _handle_waiting(self, booking: dict) -> None:
        now = self.clock.now
        bid = str(booking.get("booking_id"))
        entry = self.state["waitlist"].get(bid)
        if not entry:
            since = (
                self._hotel_dt(booking.get("arrived_at"))
                or self._hotel_dt(booking.get("arrival_time"))
                or now
            )
            deadline = add_minutes(since, self.cfg.max_wait_minutes)
            entry = {"since": iso(since), "deadline": iso(deadline)}
            self.state["waitlist"][bid] = entry
            self.log.warn(
                "no suitable room yet; guest waiting",
                booking_id=bid,
                guest=booking.get("guest"),
                room_type=booking.get("room_type"),
                step_free=booking.get("step_free"),
                deadline=entry["deadline"],
            )
        deadline = as_dt(entry.get("deadline"))
        if deadline is not None and now is not None and now >= deadline:
            booking["left_without_room"] = True
            self.state["waitlist"].pop(bid, None)
            self.state["stats"]["guests_left_waiting"] += 1
            self.log.alert(
                f"guest {booking.get('guest') or bid} waited "
                f"{self.cfg.max_wait_minutes:.0f} hotel minutes without a suitable "
                "room and has left"
            )

    # ------------------------------------------------------------------ cleaning
    def sync_cleaning_jobs(self) -> None:
        now = self.clock.now
        for key in list(self.state["cleaning"].keys()):
            room = self.state["rooms"].get(key)
            job = self.state["cleaning"].get(key, {})
            if room is None:
                self.state["cleaning"].pop(key, None)
                continue
            if room.get("clean") or not _occupied(room.get("occupied_by")):
                if room.get("clean"):
                    self.state["cleaning"].pop(key, None)
                    continue
            started = as_dt(job.get("started"))
            age = minutes_between(started, now)
            if room.get("cleaner_inside"):
                continue
            if age is not None and age > self.cfg.cleaning_duration_minutes + 30:
                # The API lost the cleaning.finished event, or the job never
                # started.  Release the slot so another room can be cleaned.
                self.state["cleaning"].pop(key, None)
                self.log.warn("cleaning job expired", room=key, age_min=round(age))
        for key, room in self.state["rooms"].items():
            if room.get("cleaner_inside") and not room.get("clean"):
                self.state["cleaning"].setdefault(
                    key, {"started": iso(now), "source": "observed"}
                )

    def _active_cleaners(self) -> dict:
        active = {}
        for key, job in self.state["cleaning"].items():
            room = self.state["rooms"].get(key, {})
            if room.get("clean"):
                continue
            active[key] = job
        for key, room in self.state["rooms"].items():
            if room.get("cleaner_inside") and not room.get("clean"):
                active.setdefault(key, {"started": iso(self.clock.now)})
        return active

    def plan_cleaning(self) -> None:
        now = self.clock.now
        if now is None:
            return
        active = self._active_cleaners()
        free_slots = max(0, self.cfg.max_cleaners - len(active))
        if free_slots <= 0:
            return

        dirty = []
        assigned = self._assigned_rooms()
        for key, room in self.state["rooms"].items():
            if room.get("clean") or _occupied(room.get("occupied_by")):
                continue
            if key in assigned:
                continue
            if room.get("cleaner_inside") or key in active:
                continue
            if is_blocked(self.state, key) and not room.get("notice_clean"):
                # Notice deep-cleans are the exception: those rooms must be
                # cleaned even while they are held for an inspection.
                continue
            dirty.append((key, room))
        if not dirty:
            return

        waitlist = list(self.state["waitlist"].keys())
        upcoming = []
        for booking in self.state["bookings"].values():
            if not _booking_active(booking) or booking.get("room") or booking.get("arrived"):
                continue
            arrival = self._hotel_dt(booking.get("arrival_time"))
            if arrival is None:
                continue
            delta = minutes_between(now, arrival)
            if delta is not None and 0 <= delta <= 120:
                upcoming.append(booking)

        scored = []
        for key, room in dirty:
            dirty_since = as_dt(room.get("dirty_since")) or now
            elapsed = max(0.0, minutes_between(dirty_since, now) or 0.0)
            priority = elapsed

            plan_cache = {}
            if waitlist:
                for bid in waitlist:
                    booking = self.state["bookings"].get(bid)
                    if not booking:
                        continue
                    plan = plan_cache.get(bid)
                    if plan is None:
                        plan = analyze_comment(booking.get("comment"), booking)
                        plan_cache[bid] = plan
                    if room_hard_ok(room, booking, plan, relax=True):
                        priority += 10000
                        break
            if upcoming:
                for booking in upcoming:
                    plan = plan_cache.get(id(booking))
                    if plan is None:
                        plan = analyze_comment(booking.get("comment"), booking)
                        plan_cache[id(booking)] = plan
                    if room_hard_ok(room, booking, plan, relax=True):
                        priority += 1200
                        break

            # Slightly prefer family/double rooms when they are scarce.
            if room.get("type_rank") == 3:
                priority += 30
            elif room.get("type_rank") == 2:
                priority += 15
            if room.get("notice_clean"):
                priority += 5000
            scored.append((priority, dirty_since, key))

        scored.sort(key=lambda item: (-item[0], item[1]))
        for _, _, key in scored[:free_slots]:
            room = self.state["rooms"].get(key, {})
            attempts = _as_int(room.get("clean_attempts"))
            if attempts >= 4:
                self._alert_once(
                    f"clean-stuck-{key}",
                    f"room {key} stayed dirty after {attempts} cleanings; not "
                    "wasting more cleaners on it (needs a human check)",
                    cooldown=1800,
                )
                continue
            try:
                self.api.clean(key)
            except ApiError as exc:
                if "already" in str(exc).lower() or exc.status == 409:
                    self.state["cleaning"].setdefault(
                        key, {"started": iso(now), "source": "already"}
                    )
                    self.log.info("room already being cleaned", room=key)
                else:
                    self.log.warn(
                        "clean request rejected", room=key, status=exc.status, error=str(exc)[:160]
                    )
                continue
            self.state["cleaning"][key] = {
                "started": iso(now),
                "expected_end": iso(add_minutes(now, self.cfg.cleaning_duration_minutes)),
                "source": "agent",
            }
            self.state["rooms"][key]["cleaner_inside"] = True
            self.state["rooms"][key]["clean_attempts"] = attempts + 1
            self.state["stats"]["cleanings_started"] += 1
            self.log.action("cleaner dispatched", room=key)

    # ------------------------------------------------------------------- repair
    def request_repair(self, room: str, reason: str, source: str, deadline=None) -> None:
        key = room_key(room)
        if not key:
            return
        if key in self.state["repairs"]:
            return
        for job in self.state["repair_queue"]:
            if job.get("room") != key:
                continue
            if job.get("source") == source:
                # This exact request (message or notice) was already queued.
                # Do not re-queue it after the repair person finishes.
                return
            if not job.get("done"):
                job["reason"] = reason
                job["source"] = source
                if deadline and (
                    not job.get("deadline")
                    or as_dt(deadline) < as_dt(job.get("deadline"))
                ):
                    job["deadline"] = iso(deadline)
                return
        self.state["repair_queue"].append(
            {
                "room": key,
                "reason": reason,
                "source": source,
                "requested_at": iso(self.clock.now),
                "deadline": iso(deadline),
                "done": False,
            }
        )
        self.log.action(
            "repair requested",
            room=key,
            reason=reason[:120],
            deadline=iso(deadline),
        )

    def plan_repairs(self) -> None:
        now = self.clock.now
        if now is None:
            return
        # Expire jobs only if the API never reported completion.
        for key, job in list(self.state["repairs"].items()):
            started = as_dt(job.get("started"))
            age = minutes_between(started, now)
            if age is not None and age > self.cfg.repair_duration_minutes + 45:
                self.state["repairs"].pop(key, None)
                self.log.warn("repair job expired without completion event", room=key)

        active = len(self.state["repairs"])
        free_slots = max(0, self.cfg.max_repairers - active)
        if free_slots <= 0:
            return
        pending = [job for job in self.state["repair_queue"] if not job.get("done")]
        if not pending:
            return
        pending.sort(
            key=lambda job: (
                as_dt(job.get("deadline")) or now,
                as_dt(job.get("requested_at")) or now,
            )
        )
        for job in pending[:free_slots]:
            key = job["room"]
            if key in self.state["repairs"]:
                job["done"] = True
                continue
            try:
                self.api.repair(key)
            except ApiError as exc:
                if "already" in str(exc).lower() or exc.status == 409:
                    pass
                else:
                    self.log.warn(
                        "repair request rejected",
                        room=key,
                        status=exc.status,
                        error=str(exc)[:160],
                    )
                    continue
            self.state["repairs"][key] = {
                "started": iso(now),
                "expected_end": iso(add_minutes(now, self.cfg.repair_duration_minutes)),
                "reason": job.get("reason"),
                "source": job.get("source"),
                "deadline": job.get("deadline"),
            }
            job["done"] = True
            self.state["stats"]["repairs_started"] += 1
            self.log.action(
                "repair person dispatched", room=key, reason=str(job.get("reason"))[:120]
            )

    # ------------------------------------------------------------------ replies
    def try_reply(self, mid: str) -> bool:
        msg = self.state["messages"].get(mid)
        if not msg or msg.get("replied"):
            return True
        if time.time() < float(msg.get("next_attempt") or 0):
            return False

        booking = self.state["bookings"].get(str(msg.get("booking_id") or ""), {})
        room = msg.get("room") or booking.get("room")
        text = build_reply(
            msg.get("topics") or ["question"],
            bool(msg.get("escalate")),
            room=room,
            guest=booking.get("guest"),
            text=msg.get("text"),
        )
        try:
            self.api.reply(
                mid,
                text,
                msg.get("topics") or ["question"],
                bool(msg.get("escalate")),
            )
        except ApiError as exc:
            body = str(exc).lower()
            if exc.status in (400, 404, 409) and (
                "already" in body or "replied" in body or "duplicate" in body
            ):
                msg["replied"] = True
                msg["reply_text"] = text
                msg["replied_at"] = iso(self.clock.now)
                msg["note"] = "already replied according to API"
                self.log.info("message was already replied", message_id=mid)
                return True
            msg["attempts"] = int(msg.get("attempts") or 0) + 1
            backoff = 2 if msg.get("urgent") else 5
            msg["next_attempt"] = time.time() + min(backoff * msg["attempts"], 30)
            self.log.warn(
                "reply failed; will retry",
                message_id=mid,
                status=exc.status,
                error=str(exc)[:160],
                attempt=msg["attempts"],
            )
            return False

        msg["replied"] = True
        msg["reply_text"] = text
        msg["replied_at"] = iso(self.clock.now)
        msg["next_attempt"] = 0
        self.state["stats"]["replies"] += 1
        self.log.action(
            "reply sent",
            message_id=mid,
            booking_id=msg.get("booking_id"),
            topics=",".join(msg.get("topics") or []),
            escalate=bool(msg.get("escalate")),
            text=text[:200],
        )
        self._save()
        return True

    def retry_replies(self) -> None:
        unresolved = [
            (mid, msg)
            for mid, msg in self.state["messages"].items()
            if not msg.get("replied")
        ]
        unresolved.sort(key=lambda item: (not item[1].get("urgent"), item[1].get("received_at")))
        for mid, _ in unresolved[:5]:
            self.try_reply(mid)

    # ---------------------------------------------------------------- deadlines
    def check_deadlines(self) -> None:
        now = self.clock.now
        if now is None:
            return

        # Guest messages.
        for mid, msg in self.state["messages"].items():
            if msg.get("replied"):
                continue
            deadline = as_dt(msg.get("deadline"))
            left = minutes_between(now, deadline)
            if left is None:
                continue
            if left <= 0:
                self._alert_once(
                    f"msg-late-{mid}",
                    f"message {mid} missed its reply deadline "
                    f"({msg.get('topics')}, {msg.get('text', '')[:100]})",
                    cooldown=300,
                )
            elif left <= 10:
                self._alert_once(
                    f"msg-soon-{mid}",
                    f"message {mid} reply due in {left:.0f} hotel min",
                    cooldown=120,
                )

        # Cleaning deadlines.
        for key, room in self.state["rooms"].items():
            if room.get("clean") or _occupied(room.get("occupied_by")):
                continue
            if is_blocked(self.state, key):
                # Out-of-service rooms are deliberately not cleaned.
                continue
            dirty_since = as_dt(room.get("dirty_since"))
            if dirty_since is None:
                continue
            deadline = add_minutes(dirty_since, self.cfg.clean_deadline_minutes)
            left = minutes_between(now, deadline)
            if left is None:
                continue
            if left <= 0:
                self._alert_once(
                    f"clean-late-{key}",
                    f"room {key} has been dirty for more than "
                    f"{self.cfg.clean_deadline_minutes:.0f} hotel minutes",
                    cooldown=300,
                )
            elif left <= 45:
                self.log.warn(
                    "cleaning deadline approaching",
                    room=key,
                    minutes_left=round(left),
                )

        # Repair deadlines.
        for job in self.state["repair_queue"]:
            if job.get("done"):
                continue
            deadline = as_dt(job.get("deadline"))
            left = minutes_between(now, deadline)
            if left is not None and left <= 0:
                self._alert_once(
                    f"repair-late-{job.get('room')}",
                    f"repair for room {job.get('room')} missed its deadline",
                    cooldown=300,
                )

        # Waiting guests.
        for bid, entry in self.state["waitlist"].items():
            deadline = as_dt(entry.get("deadline"))
            left = minutes_between(now, deadline)
            if left is not None and left <= 5:
                self.log.warn(
                    "waiting guest is close to leaving",
                    booking_id=bid,
                    minutes_left=round(left),
                )

        # Notices.
        for notice in self.state.get("notices", {}).values():
            deadline = as_dt(notice.get("deadline"))
            left = minutes_between(now, deadline)
            if notice.get("actions_complete"):
                continue
            if left is None:
                continue
            if left <= 0:
                self._alert_once(
                    f"notice-late-{notice['id']}",
                    f"notice {notice['id']} missed its deadline: "
                    f"{notice.get('text', '')[:140]}",
                    cooldown=300,
                )
            elif left <= 30:
                self.log.warn(
                    "notice deadline approaching",
                    notice=notice["id"],
                    minutes_left=round(left),
                )

    def _alert_once(self, key: str, message: str, cooldown: float = 120) -> None:
        now = time.time()
        last = self._alert_times.get(key, 0)
        if now - last < cooldown:
            return
        self._alert_times[key] = now
        self.log.alert(message)

    # ------------------------------------------------------------------ control
    def apply_control(self) -> None:
        if not self.control_path.exists():
            return
        try:
            raw = json.loads(self.control_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        commands = raw.get("commands") if isinstance(raw, dict) else raw
        if not isinstance(commands, list):
            return
        changed = False
        for command in commands:
            if not isinstance(command, dict):
                continue
            cid = str(command.get("id") or "")
            if not cid:
                cid = f"auto-{abs(hash(json.dumps(command, sort_keys=True)))}"
                command["id"] = cid
            if cid in self.state.get("applied_commands", []):
                continue
            created = float(command.get("created_at") or 0)
            run_started = float(self.state.get("run_started_real") or 0)
            if created and run_started and created < run_started - 5:
                continue
            self._apply_command(command)
            self.state.setdefault("applied_commands", []).append(cid)
            changed = True
        if changed:
            self._save()

    def _apply_command(self, command: dict) -> None:
        op = str(command.get("op") or "").lower()
        self.log.action("manual command", op=op, command=str(command)[:220])
        if op == "assign":
            booking = self.state["bookings"].get(str(command.get("booking_id")))
            if booking:
                self.do_assign(booking, room_key(command.get("room")), "manual")
        elif op == "move":
            booking = self.state["bookings"].get(str(command.get("booking_id")))
            if booking:
                self.move_booking(
                    booking,
                    reason=command.get("reason") or "manual move",
                    exclude=set(command.get("exclude") or []),
                )
        elif op == "clean":
            key = room_key(command.get("room"))
            try:
                self.api.clean(key)
                self.state["cleaning"][key] = {
                    "started": iso(self.clock.now),
                    "source": "manual",
                }
                self.state["rooms"].setdefault(key, self._room_defaults(key))[
                    "cleaner_inside"
                ] = True
                self.state["stats"]["cleanings_started"] += 1
            except ApiError as exc:
                self.log.warn("manual clean failed", room=key, error=str(exc)[:140])
        elif op == "repair":
            self.request_repair(
                command.get("room"),
                reason=command.get("reason") or "manual",
                source="manual",
                deadline=as_dt(command.get("deadline")),
            )
        elif op == "reply":
            mid = str(command.get("message_id"))
            topics = command.get("topics") or ["question"]
            try:
                self.api.reply(
                    mid,
                    command.get("text") or "Thank you for your message. — Front Desk",
                    topics,
                    bool(command.get("escalate")),
                )
                if mid in self.state["messages"]:
                    msg = self.state["messages"][mid]
                    msg["replied"] = True
                    msg["reply_text"] = command.get("text")
                    msg["replied_at"] = iso(self.clock.now)
                self.state["stats"]["replies"] += 1
            except ApiError as exc:
                self.log.warn("manual reply failed", message_id=mid, error=str(exc)[:140])
        elif op == "block":
            add_block(
                self.state,
                command.get("room"),
                reason=command.get("reason") or "manual block",
                source="manual",
                until=as_dt(command.get("until")),
                auto_unblock=bool(command.get("auto_unblock")),
            )
        elif op == "unblock":
            key = room_key(command.get("room"))
            source = command.get("source")
            remove_block(self.state, key, source)
        elif op == "notice":
            text = str(command.get("text") or "")
            if text:
                self.handle_notice(text)
        elif op == "notice_done":
            nid = str(command.get("notice_id") or "")
            notice = self.state.get("notices", {}).get(nid)
            if notice:
                notice["actions_complete"] = True
                notice["manual_completion"] = True
                self.log.action("notice marked done manually", notice=nid)
                self._write_notice_file(notice)
        elif op == "replan_notice":
            nid = str(command.get("notice_id") or "")
            notice = self.state.get("notices", {}).get(nid)
            if not notice:
                self.log.warn("cannot re-plan: notice not found", notice=nid)
            else:
                for key in list(self.state.get("blocks", {})):
                    remove_block(self.state, key, f"notice:{nid}")
                received = as_dt(notice.get("received_at")) or self.clock.now
                fresh = parse_notice(
                    notice.get("text", ""),
                    received,
                    list(self.state["rooms"].values()),
                )
                fresh["id"] = nid
                fresh["actions_complete"] = False
                fresh["replanned"] = True
                self.state["notices"][nid] = fresh
                self.log.action(
                    "notice re-planned with current rules",
                    notice=nid,
                    plan=f"block={fresh.get('block_rooms')} move={fresh.get('move_rooms')} "
                    f"repair={fresh.get('repair_rooms')} clean={fresh.get('clean_rooms')}",
                )
                self.plan_notices()
                self._write_notice_file(fresh)
        elif op == "stop":
            self._stop = True
        elif op == "ping":
            self.log.info("manual ping received")

    # ------------------------------------------------------------------ helpers
    def _room_defaults(self, key: str) -> dict:
        rank = infer_room_type(key)
        return {
            "room": key,
            "floor": room_floor(key),
            "type": {1: "single", 2: "double", 3: "family"}[rank],
            "type_rank": rank,
            "occupied_by": None,
            "clean": True,
            "cleaner_inside": False,
            "dirty_since": None,
        }

    def room_counts(self) -> dict:
        rooms = self.state.get("rooms", {})
        free_clean = 0
        dirty = 0
        blocked = 0
        occupied = 0
        for key, room in rooms.items():
            if is_blocked(self.state, key):
                blocked += 1
            if _occupied(room.get("occupied_by")):
                occupied += 1
            elif not room.get("clean"):
                dirty += 1
            elif not is_blocked(self.state, key):
                free_clean += 1
        return {
            "total": len(rooms),
            "free_clean": free_clean,
            "dirty": dirty,
            "blocked": blocked,
            "occupied": occupied,
        }

    def heartbeat(self) -> None:
        now_real = time.monotonic()
        if now_real - self._last_heartbeat < 30:
            return
        self._last_heartbeat = now_real
        counts = self.room_counts()
        pending_msgs = sum(
            1 for m in self.state["messages"].values() if not m.get("replied")
        )
        open_notices = sum(
            1
            for n in self.state.get("notices", {}).values()
            if not n.get("actions_complete")
        )
        self.log.info(
            "heartbeat",
            hotel_time=fmt_hotel(self.clock.now),
            free_clean=counts["free_clean"],
            dirty=counts["dirty"],
            occupied=counts["occupied"],
            blocked=counts["blocked"],
            waiting=len(self.state.get("waitlist", {})),
            cleaning=len(self.state.get("cleaning", {})),
            repairs=len(self.state.get("repairs", {})),
            pending_msgs=pending_msgs,
            open_notices=open_notices,
            requests=self.api.request_count,
        )

    def summary(self) -> None:
        stats = self.state.get("stats", {})
        counts = self.room_counts()
        self.log.banner(
            [
                "HOTEL DAY SUMMARY",
                f"Hotel time: {fmt_hotel(self.clock.now)}",
                f"Rooms: {counts['total']} total, {counts['occupied']} occupied, "
                f"{counts['free_clean']} free+clean, {counts['dirty']} dirty, "
                f"{counts['blocked']} blocked",
                f"Assignments: {stats.get('assignments', 0)} "
                f"(moves: {stats.get('moves', 0)})",
                f"Guests who left waiting: {stats.get('guests_left_waiting', 0)}",
                f"Cleanings: {stats.get('cleanings_started', 0)} started, "
                f"{stats.get('cleanings_finished', 0)} finished",
                f"Repairs: {stats.get('repairs_started', 0)} started, "
                f"{stats.get('repairs_finished', 0)} finished",
                f"Messages: {stats.get('messages', 0)} received, "
                f"{stats.get('replies', 0)} replied, "
                f"{stats.get('escalations', 0)} escalated",
                f"Notices: {stats.get('notices', 0)} received, "
                f"{stats.get('notice_actions', 0)} action sets completed",
                f"API requests: {self.api.request_count}",
            ],
            color="\033[36m",
        )
        for notice in self.state.get("notices", {}).values():
            self.log.info(
                "notice outcome",
                notice=notice.get("id"),
                complete=notice.get("actions_complete"),
                text=str(notice.get("text", ""))[:140],
            )


def _booking_active(booking: dict) -> bool:
    if not booking:
        return False
    if booking.get("cancelled") or booking.get("checked_out"):
        return False
    if booking.get("left_without_room"):
        return False
    status = str(booking.get("status") or "").lower()
    status = status.replace("-", "_").replace(" ", "_")
    return status not in {
        "cancelled",
        "canceled",
        "checked_out",
        "checkedout",
        "departed",
        "no_show",
        "noshow",
    }


def _event_booking_id(data: dict) -> str:
    """Extract a booking id from flat or nested event data."""
    if not isinstance(data, dict):
        return ""
    value = data.get("booking_id") or data.get("id")
    if value is None and isinstance(data.get("booking"), dict):
        value = data["booking"].get("booking_id") or data["booking"].get("id")
    if isinstance(value, dict):
        value = value.get("booking_id") or value.get("id")
    return str(value or "").strip()
