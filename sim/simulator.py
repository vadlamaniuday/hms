from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from hotel.api import ApiError
from hotel.rules import room_floor, room_type_rank
from hotel.timeutil import as_dt, iso

UTC = timezone.utc


class FakeHotel:
    """A small in-memory clone of the candidate API.

    It advances the hotel clock on every /status call, materialises scheduled
    events, enforces the two-cleaner / one-repairer limits, and models the
    waiting-room rule.  It is deliberately a bit stricter than the real API
    (it rejects cleaning an occupied room) so the agent's discipline is tested.
    """

    def __init__(self, step_minutes: float = 5, start=None, end=None):
        self.step = timedelta(minutes=step_minutes)
        self.start = start or datetime(2026, 1, 1, 6, 0, tzinfo=UTC)
        self.end = end or self.start.replace(hour=22, minute=0)
        self.now = self.start
        self.room_state = {}
        for floor in range(1, 5):
            for suffix in range(1, 6):
                key = f"{floor}0{suffix}"
                rank = 3 if suffix == 5 else 2 if suffix in (3, 4) else 1
                self.room_state[key] = {
                    "room": int(key),
                    "floor": floor,
                    "type": {1: "single", 2: "double", 3: "family"}[rank],
                    "type_rank": rank,
                    "occupied_by": None,
                    "clean": True,
                    "cleaner_inside": False,
                    "dirty_since": None,
                }
        self.booking_state = {}
        self.scheduled = []
        self.event_log = []
        self.event_id = 0
        self.cleaners = []
        self.repairs = []
        self.replies = {}
        self.request_count = 0
        self.last_hotel_time = iso(self.now)
        self.left_waiting = set()
        self.started = False
        self._msg_seq = 0
        self.stale_snapshots = []

    # -------------------------------------------------------------- scenario
    def add_booking(
        self,
        bid,
        guest,
        room_type,
        arrival,
        checkout,
        comment="",
        children=0,
        step_free=False,
        nights=1,
    ):
        b = {
            "booking_id": str(bid),
            "guest": guest,
            "room_type": room_type,
            "children": children,
            "step_free": bool(step_free),
            "nights": nights,
            "status": "booked",
            "room": None,
            "comment": comment,
            "arrival_time": iso(arrival),
            "checkout_due": iso(checkout),
            "room_history": [],
        }
        self.booking_state[str(bid)] = b
        self._schedule(self.start - timedelta(minutes=10), "booking.created", copy.deepcopy(b))
        self._schedule(arrival, "guest.arrived", {"booking_id": str(bid)})
        self._schedule(checkout, "guest.checked_out", {"booking_id": str(bid)})
        return b

    def add_message(self, bid, text, at):
        self._msg_seq += 1
        mid = f"m{self._msg_seq}"
        self._schedule(
            at,
            "message.received",
            {"message_id": mid, "booking_id": str(bid), "text": text},
        )
        return mid

    def add_notice(self, text, at):
        self._schedule(at, "notice", {"text": text})

    def add_cancel(self, bid, at):
        self._schedule(at, "booking.cancelled", {"booking_id": str(bid)})

    def force_room(self, bid, room):
        """Pre-assign a room outside the agent (to set up a notice scenario)."""
        key = str(room)
        b = self.booking_state[str(bid)]
        b["room"] = key
        self.room_state[key]["occupied_by"] = str(bid)

    def _schedule(self, at, event_type, data):
        self.scheduled.append(
            {
                "at": at,
                "type": event_type,
                "data": data,
                "done": False,
            }
        )

    def _emit(self, event_type, data, at):
        self.event_id += 1
        self.event_log.append(
            {
                "event_id": self.event_id,
                "type": event_type,
                "occurred_at": iso(at),
                "data": data,
            }
        )

    # ----------------------------------------------------------------- clock
    def _advance(self):
        target = min(self.now + self.step, self.end)
        while True:
            due = []
            for item in self.scheduled:
                if not item["done"] and item["at"] <= target:
                    due.append((item["at"], 0, item))
            for item in self.cleaners:
                if not item["done"] and item["finish"] <= target:
                    due.append((item["finish"], 1, item))
            for item in self.repairs:
                if not item["done"] and item["finish"] <= target:
                    due.append((item["finish"], 2, item))
            if not due:
                break
            due.sort(key=lambda x: (x[0], x[1]))
            at, kind, item = due[0]
            if at < self.now:
                at = self.now
            self.now = at
            if kind == 0:
                item["done"] = True
                self._apply_scheduled(item)
            elif kind == 1:
                item["done"] = True
                room = self.room_state.get(item["room"])
                if room:
                    # A snapshot produced a moment before the finish event:
                    # still dirty, cleaner already gone.  Served once.
                    stale = dict(room)
                    stale["clean"] = False
                    stale["cleaner_inside"] = False
                    stale["occupied_by"] = None
                    self.stale_snapshots.append(stale)
                    room["clean"] = True
                    room["cleaner_inside"] = False
                    room["dirty_since"] = None
                self._emit("cleaning.finished", {"room": int(item["room"])}, at)
            else:
                item["done"] = True
                self._emit("repair.finished", {"room": int(item["room"])}, at)
        self.now = target
        self._check_waiting()

    def _apply_scheduled(self, item):
        etype = item["type"]
        data = item["data"]
        at = item["at"]
        if etype == "booking.created":
            self._emit(etype, data, at)
        elif etype == "guest.arrived":
            bid = data["booking_id"]
            b = self.booking_state.get(bid)
            if not b or b.get("status") in {"cancelled", "canceled"}:
                return
            b["arrived"] = True
            b["arrived_at"] = iso(at)
            if b.get("room"):
                b["status"] = "checked_in"
            else:
                b["status"] = "arrived"
                b["wait_start"] = at
            self._emit(etype, data, at)
        elif etype == "guest.checked_out":
            bid = data["booking_id"]
            b = self.booking_state.get(bid)
            if not b or b.get("status") in {"cancelled", "canceled"}:
                return
            room = b.get("room")
            if room:
                r = self.room_state.get(str(room))
                if r:
                    r["occupied_by"] = None
                    r["clean"] = False
                    r["dirty_since"] = iso(at)
                b["room"] = None
            b["status"] = "checked_out"
            self._emit(etype, {"booking_id": bid, "room": int(room) if room else None}, at)
        elif etype == "booking.cancelled":
            bid = data["booking_id"]
            b = self.booking_state.get(bid)
            if not b:
                return
            room = b.get("room")
            if room:
                r = self.room_state.get(str(room))
                if r and r.get("occupied_by") == bid:
                    r["occupied_by"] = None
                b["room"] = None
            b["status"] = "cancelled"
            self._emit(etype, data, at)
        else:
            self._emit(etype, data, at)

    def _check_waiting(self):
        for bid, b in self.booking_state.items():
            if b.get("arrived") and not b.get("room") and b.get("wait_start"):
                if self.now - b["wait_start"] > timedelta(minutes=30):
                    self.left_waiting.add(bid)
                    b["status"] = "left"
                    b["wait_start"] = None

    # -------------------------------------------------------------- endpoints
    def status(self):
        self.request_count += 1
        self._advance()
        self.last_hotel_time = iso(self.now)
        return {
            "hotel_time": self.last_hotel_time,
            "finished": self.now >= self.end,
        }

    def rooms(self):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        stale = {str(r["room"]): r for r in self.stale_snapshots}
        self.stale_snapshots = []
        out = []
        for key, r in self.room_state.items():
            item = dict(r)
            item["room"] = int(key)
            if key in stale:
                item = stale[key]
                item["room"] = int(key)
            out.append(item)
        return out

    def bookings(self):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        out = []
        for b in self.booking_state.values():
            item = copy.deepcopy(b)
            item.pop("wait_start", None)
            out.append(item)
        return out

    def events(self, after):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        try:
            after_id = int(after or 0)
        except (TypeError, ValueError):
            after_id = 0
        available = [e for e in self.event_log if int(e["event_id"]) > after_id]
        batch = available[:50]
        next_after = batch[-1]["event_id"] if batch else after
        return batch, next_after

    def assign(self, booking_id, room):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        bid = str(booking_id)
        key = str(room)
        b = self.booking_state.get(bid)
        if not b:
            raise ApiError(404, "booking not found")
        if key not in self.room_state:
            raise ApiError(400, "room not found")
        r = self.room_state[key]
        if r["occupied_by"] not in (None, "", bid):
            raise ApiError(409, "room occupied")
        old = b.get("room")
        if old and str(old) != key:
            oldr = self.room_state.get(str(old))
            if oldr and oldr.get("occupied_by") == bid:
                oldr["occupied_by"] = None
        b["room"] = key
        b.setdefault("room_history", []).append(key)
        b["status"] = "checked_in" if b.get("arrived") else "booked"
        b.pop("wait_start", None)
        r["occupied_by"] = bid
        r["clean"] = True
        return {"ok": True, "hotel_time": self.last_hotel_time}

    def clean(self, room):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        key = str(room)
        r = self.room_state.get(key)
        if not r:
            raise ApiError(400, "room not found")
        if r.get("occupied_by"):
            raise ApiError(409, "room is occupied")
        if any(c["room"] == key and not c["done"] for c in self.cleaners):
            raise ApiError(409, "already being cleaned")
        active = [c for c in self.cleaners if not c["done"]]
        if len(active) >= 2:
            raise ApiError(409, "no cleaners available")
        r["cleaner_inside"] = True
        r["clean"] = False
        if not r.get("dirty_since"):
            r["dirty_since"] = iso(self.now)
        self.cleaners.append(
            {"room": key, "finish": self.now + timedelta(minutes=30), "done": False}
        )
        return {"ok": True, "hotel_time": self.last_hotel_time}

    def repair(self, room):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        key = str(room)
        if key not in self.room_state:
            raise ApiError(400, "room not found")
        active = [r for r in self.repairs if not r["done"]]
        if len(active) >= 1:
            raise ApiError(409, "no repair person available")
        if any(r["room"] == key for r in active):
            raise ApiError(409, "already being repaired")
        self.repairs.append(
            {"room": key, "finish": self.now + timedelta(minutes=45), "done": False}
        )
        return {"ok": True, "hotel_time": self.last_hotel_time}

    def reply(self, message_id, text, topics, escalate):
        self.request_count += 1
        self.last_hotel_time = iso(self.now)
        mid = str(message_id)
        if mid in self.replies:
            raise ApiError(409, "already replied")
        self.replies[mid] = {
            "text": text,
            "topics": list(topics),
            "escalate": bool(escalate),
            "at": iso(self.now),
        }
        return {"ok": True, "hotel_time": self.last_hotel_time}
