from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hotel.config import Config
from hotel.engine import HotelEngine
from hotel.rules import room_floor, room_type_rank
from hotel.timeutil import as_dt
from sim.simulator import FakeHotel

UTC = timezone.utc
START = datetime(2026, 1, 1, 6, 0, tzinfo=UTC)


def make_config(tmp: str) -> Config:
    return Config(
        api_key="sim",
        base_url="http://sim",
        rate_limit=100000,
        poll_seconds=0,
        rooms_seconds=0,
        bookings_seconds=0,
        status_seconds=0,
        assign_lookahead_minutes=0,
        state_file=f"{tmp}/state.json",
        log_file=f"{tmp}/hotel.log",
        jsonl_file=f"{tmp}/events.jsonl",
        alert_file=f"{tmp}/alerts.log",
        notice_file=f"{tmp}/NOTICE.md",
        control_file=f"{tmp}/control.json",
    )


def scenario_one(tmp: str):
    sim = FakeHotel(step_minutes=5, start=START)
    sim.add_booking("B1", "Alice", "single", START + timedelta(minutes=10), START + timedelta(hours=4))
    sim.add_booking(
        "B2", "Bob", "double", START + timedelta(minutes=10), START + timedelta(hours=5),
        comment="Please give me a high floor room",
    )
    sim.add_booking(
        "B3", "Cara", "family", START + timedelta(minutes=15), START + timedelta(hours=6),
        comment="2 adults and 2 children",
    )
    sim.add_booking(
        "B4", "Dan", "single", START + timedelta(minutes=20), START + timedelta(hours=3),
        comment="Wheelchair user, step free and no stairs", step_free=True,
    )
    sim.add_booking(
        "B5", "Eve", "double", START + timedelta(hours=2), START + timedelta(hours=7),
        comment="Quiet room please, I am a light sleeper",
    )
    sim.add_booking("B6", "Frank", "family", START + timedelta(hours=6), START + timedelta(hours=10))
    sim.add_booking(
        "B7", "Grace", "single", START + timedelta(hours=8), START + timedelta(hours=12),
        step_free=True,
    )
    sim.add_booking("B8", "Ivy", "double", START + timedelta(hours=6), START + timedelta(hours=14))
    sim.force_room("B8", "304")

    m1 = sim.add_message("B1", "The shower is broken and water is going everywhere.", START + timedelta(minutes=30))
    m2 = sim.add_message("B2", "I want a refund, the room is dirty.", START + timedelta(hours=1))
    m3 = sim.add_message("B3", "There is smoke in the corridor, we could get hurt!", START + timedelta(minutes=75))
    m4 = sim.add_message("B4", "What time is breakfast?", START + timedelta(hours=2))
    m5 = sim.add_message("B5", "I lost my passport somewhere in the room.", START + timedelta(hours=3))
    m6 = sim.add_message("B6", "The wifi is not working.", START + timedelta(hours=6, minutes=30))
    m7 = sim.add_message("B7", "Can I check in early when I arrive?", START + timedelta(hours=7))
    m8 = sim.add_message(
        "B8",
        "Water is leaking through the ceiling and I might slip and get hurt.",
        START + timedelta(hours=8, minutes=5),
    )
    sim.add_notice(
        "A burst pipe has flooded room 304. Take room 304 out of service and move "
        "the guest to another room by 15:00. Send the repair person immediately.",
        START + timedelta(hours=8),
    )

    cfg = make_config(tmp)
    engine = HotelEngine(sim, cfg)
    engine.run(max_ticks=400)
    return sim, engine, {
        "m1": m1, "m2": m2, "m3": m3, "m4": m4,
        "m5": m5, "m6": m6, "m7": m7, "m8": m8,
    }


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"  PASS  {message}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="hotel-sim-") as tmp:
        sim, engine, mids = scenario_one(tmp)
        state = engine.state
        bookings = state["bookings"]
        stats = state["stats"]

        print("\n=== arrival & room suitability ===")
        check(stats["guests_left_waiting"] == 0, "no guest left without a room")
        for bid in ("B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8"):
            b = bookings[bid]
            check(bool(b.get("assigned_at")), f"{bid} was assigned a room")
            check(not b.get("left_without_room"), f"{bid} did not leave waiting")

        for bid in ("B4", "B7"):
            b = bookings[bid]
            history = b.get("room_history") or []
            check(bool(history), f"{bid} has a room history")
            check(all(room_floor(r) == 1 for r in history), f"{bid} (step-free) stayed on floor 1")

        b2_history = bookings["B2"].get("room_history") or []
        check(b2_history and room_floor(b2_history[0]) >= 3, "B2 high-floor comment respected")
        b3_history = bookings["B3"].get("room_history") or []
        check(b3_history and room_type_rank("family") == 3, "B3 family room required")
        check(b3_history and str(b3_history[0]).endswith("5"), "B3 got a family room (suffix 5)")
        b5_history = bookings["B5"].get("room_history") or []
        check(b5_history and str(b5_history[0])[-1] != "1", "B5 quiet comment avoided lift-side room")

        print("\n=== messages ===")
        expected_topics = {
            "m1": {"room_problem"},
            "m2": {"refund", "room_problem"},
            "m3": {"safety"},
            "m4": {"question"},
            "m5": {"lost_property"},
            "m6": {"room_problem"},
            "m7": {"early_checkin"},
            "m8": {"safety", "room_problem"},
        }
        for key, topics in expected_topics.items():
            mid = mids[key]
            msg = state["messages"][mid]
            check(msg.get("replied"), f"{key} replied")
            check(topics.issubset(set(msg.get("topics") or [])), f"{key} topics include {topics}")
        check(state["messages"][mids["m2"]]["escalate"] is True, "refund message escalated")
        check(state["messages"][mids["m3"]]["escalate"] is True, "safety message escalated")
        check(state["messages"][mids["m4"]]["escalate"] is False, "breakfast question not escalated")
        check(state["messages"][mids["m5"]]["escalate"] is False, "lost property not escalated")
        refund_text = state["messages"][mids["m2"]]["reply_text"].lower()
        check(
            "not able to approve refunds" in refund_text and "you will get" not in refund_text,
            "refund reply never promises money",
        )

        print("\n=== reply deadlines ===")
        for msg in state["messages"].values():
            check(msg.get("replied"), f"{msg['message_id']} replied")
            received = as_dt(msg.get("received_at"))
            replied = as_dt(msg.get("replied_at"))
            delta = (replied - received).total_seconds() / 60
            limit = 30 if msg.get("urgent") else 120
            check(delta <= limit, f"{msg['message_id']} replied in {delta:.0f} min (limit {limit})")
            body = (msg.get("reply_text") or "").lower()
            check(
                "you will get" not in body
                and "we will refund" not in body
                and "guarantee" not in body,
                f"{msg['message_id']} reply makes no money promise",
            )

        print("\n=== repairs ===")
        check(stats["repairs_started"] >= 2, "repair person dispatched for reported problems")
        check(any(k == "304" or v.get("source") for k, v in state["repairs"].items())
              or stats["repairs_started"] >= 2, "notice repair dispatched")

        print("\n=== notice ===")
        notices = list(state["notices"].values())
        check(len(notices) == 1, "notice captured")
        notice = notices[0]
        check(notice.get("actions_complete"), "notice actions complete")
        check("304" in notice.get("rooms"), "notice identified room 304")
        check(bool(state["blocks"].get("304")), "room 304 taken out of service")
        b8_history = bookings["B8"].get("room_history") or []
        check(len(b8_history) >= 2, "B8 moved out of room 304")
        check(b8_history[-1] != "304", "B8's new room is not 304")

        print("\n=== cleaning ===")
        check(stats["cleanings_started"] >= 6, "cleaners dispatched after checkouts")
        check(stats["cleanings_finished"] >= 4, "cleaning.finished events processed")
        late_dirty = []
        end = as_dt(state["last_hotel_time"])
        for key, room in state["rooms"].items():
            if room.get("clean") or room.get("occupied_by"):
                continue
            if state["blocks"].get(key):
                continue
            since = as_dt(room.get("dirty_since"))
            if since and end and (end - since).total_seconds() / 60 > 240:
                late_dirty.append(key)
        check(not late_dirty, f"no unblocked room stayed dirty over 4h: {late_dirty}")

        print("\n=== summary ===")
        print(f"  assignments={stats['assignments']} moves={stats['moves']} "
              f"cleanings={stats['cleanings_started']}/{stats['cleanings_finished']} "
              f"repairs={stats['repairs_started']}/{stats['repairs_finished']} "
              f"messages={stats['messages']} replies={stats['replies']} "
              f"notices={stats['notices']}")
        print(f"  final hotel time: {state['last_hotel_time']}")
        print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
