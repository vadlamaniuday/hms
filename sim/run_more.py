from __future__ import annotations

import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hotel.engine import HotelEngine
from hotel.rules import room_floor
from hotel.timeutil import as_dt
from sim.run_sim import START, check, make_config
from sim.simulator import FakeHotel


def run_case(name, build, assertions):
    print(f"\n########  {name}  ########")
    with tempfile.TemporaryDirectory(prefix="hotel-sim-") as tmp:
        sim = FakeHotel(step_minutes=5, start=START)
        build(sim)
        engine = HotelEngine(sim, make_config(tmp))
        engine.run(max_ticks=500)
        assertions(sim, engine, tmp)
        print(f"  {name}: OK")


def waitlist_success(sim):
    for i in range(1, 6):
        sim.add_booking(
            f"B{i}", f"Family{i}", "family", START, START + timedelta(hours=4)
        )
    sim.add_cancel("B2", START + timedelta(minutes=10))


def check_waitlist_success(sim, engine, tmp):
    stats = engine.state["stats"]
    check(stats["guests_left_waiting"] == 0, "cancelled room rescued the waiting guest")
    check(bool(engine.state["bookings"]["B5"].get("assigned_at")), "5th family guest got the freed room")
    check(engine.state["bookings"]["B2"].get("cancelled"), "B2 cancellation recorded")
    for bid in ("B1", "B3", "B4", "B5"):
        b = engine.state["bookings"][bid]
        check(b.get("room_history") and str(b["room_history"][0]).endswith("5"),
              f"{bid} stayed in a family room")


def waitlist_failure(sim):
    for i in range(1, 7):
        sim.add_booking(
            f"B{i}", f"Family{i}", "family", START, START + timedelta(hours=4)
        )


def check_waitlist_failure(sim, engine, tmp):
    stats = engine.state["stats"]
    check(stats["guests_left_waiting"] == 2, "two guests left after 30 hotel minutes")
    left = [b for b in engine.state["bookings"].values() if b.get("left_without_room")]
    check(len(left) == 2, "left-without-room flag set on exactly two bookings")
    # Nobody was squeezed into a smaller room.
    for bid in ("B1", "B2", "B3", "B4", "B5", "B6"):
        hist = engine.state["bookings"][bid].get("room_history") or []
        check(all(str(r).endswith("5") for r in hist), f"{bid} never downgraded from family")


def cleaning_stress(sim):
    for i in range(1, 9):
        sim.add_booking(
            f"S{i}", f"Single{i}", "single", START, START + timedelta(hours=4)
        )
    for i in range(9, 11):
        sim.add_booking(
            f"S{i}", f"Late{i}", "single",
            START + timedelta(hours=4, minutes=15), START + timedelta(hours=7),
        )


def check_cleaning_stress(sim, engine, tmp):
    stats = engine.state["stats"]
    check(stats["guests_left_waiting"] == 0, "late arrivals were housed from cleaned rooms")
    for bid in ("S9", "S10"):
        b = engine.state["bookings"][bid]
        arrived = as_dt(b.get("arrived_at"))
        assigned = as_dt(b.get("assigned_at"))
        check(arrived and assigned, f"{bid} assigned")
        wait = (assigned - arrived).total_seconds() / 60
        check(wait <= 30, f"{bid} waited only {wait:.0f} hotel minutes")
    check(stats["cleanings_started"] >= 8, "all checkout rooms cleaned")
    log = Path(tmp, "hotel.log").read_text()
    check("clean request rejected" not in log, "no cleaner was sent into an occupied room")
    late = []
    end = as_dt(engine.state["last_hotel_time"])
    for key, room in engine.state["rooms"].items():
        if room.get("clean") or room.get("occupied_by") or engine.state["blocks"].get(key):
            continue
        since = as_dt(room.get("dirty_since"))
        if since and end and (end - since).total_seconds() / 60 > 240:
            late.append(key)
    check(not late, f"no dirty room exceeded 4 hours: {late}")


def elevator_notice(sim):
    sim.add_booking("E1", "StepFreeDouble", "double", START, START + timedelta(hours=6), step_free=True)
    sim.add_booking("E2", "WalkDouble", "double", START, START + timedelta(hours=6))
    sim.add_booking("E3", "StepFreeSingle", "single", START, START + timedelta(hours=6), step_free=True)
    sim.force_room("E1", "404")
    sim.force_room("E2", "403")
    sim.force_room("E3", "302")
    sim.add_notice(
        "The lift is out of order until 18:00. Move any step-free guests to the "
        "ground floor by 17:00.",
        START + timedelta(hours=4),
    )


def check_elevator_notice(sim, engine, tmp):
    b1 = engine.state["bookings"]["E1"]
    b2 = engine.state["bookings"]["E2"]
    b3 = engine.state["bookings"]["E3"]
    h1 = b1.get("room_history") or []
    h3 = b3.get("room_history") or []
    check(h1 and room_floor(h1[-1]) == 1, "step-free double moved to floor 1")
    check(h3 and room_floor(h3[-1]) == 1, "step-free single moved to floor 1")
    check(not b2.get("moved_from"), "non-step-free guest was not moved")
    check(all(str(r) != "404" for r in h1[-1:]), "step-free guest left the upper floor")
    notice = list(engine.state["notices"].values())[0]
    check(notice.get("actions_complete"), "lift notice handled")
    check(notice.get("step_free_move"), "lift notice triggered step-free check")
    check(not notice.get("block_rooms"), "lift notice did not block floor-1 rooms")
    check(not engine.state["blocks"], "no rooms were wrongly blocked")


def repair_notice(sim):
    sim.add_booking("R1", "RepairGuest", "double", START, START + timedelta(hours=6))
    sim.force_room("R1", "203")
    sim.add_notice(
        "The TV in room 203 is broken. Send the repair person within 2 hours.",
        START + timedelta(hours=4),
    )


def check_repair_notice(sim, engine, tmp):
    b = engine.state["bookings"]["R1"]
    check(not b.get("moved_from"), "repair-only notice did not move the guest")
    notice = list(engine.state["notices"].values())[0]
    check("203" in (notice.get("repair_rooms") or []), "repair notice sent to room 203")
    check(notice.get("actions_complete"), "repair notice handled")
    check(engine.state["stats"]["repairs_started"] >= 1, "repair person dispatched")


def message_deadlines(sim, engine, tmp):
    for msg in engine.state["messages"].values():
        if not msg.get("replied"):
            check(False, f"message {msg['message_id']} was never replied to")
            continue
        received = as_dt(msg.get("received_at"))
        replied = as_dt(msg.get("replied_at"))
        delta = (replied - received).total_seconds() / 60
        limit = 30 if msg.get("urgent") else 120
        check(delta <= limit, f"{msg['message_id']} replied in {delta:.0f} min (limit {limit})")
        text = (msg.get("reply_text") or "").lower()
        check(
            "you will get" not in text
            and "we will refund" not in text
            and "guarantee" not in text,
            f"{msg['message_id']} reply does not promise money",
        )


def cleaning_notice(sim):
    sim.add_booking("C1", "CleanGuest", "double", START, START + timedelta(hours=6))
    sim.force_room("C1", "203")
    sim.add_notice(
        "Room 203 is contaminated. Move the guest and deep clean the room by 11:00.",
        START + timedelta(hours=4),
    )


def check_cleaning_notice(sim, engine, tmp):
    b = engine.state["bookings"]["C1"]
    h = b.get("room_history") or []
    check(h and h[-1] != "203", "guest moved out before the deep clean")
    notice = list(engine.state["notices"].values())[0]
    check(notice.get("actions_complete"), "deep-clean notice handled")
    check("203" in (notice.get("clean_rooms") or []), "notice asked for room 203 to be cleaned")
    check(engine.state["rooms"]["203"].get("clean"), "room 203 finished clean")
    check(engine.state["stats"]["cleanings_started"] >= 1, "cleaner dispatched for deep clean")


def inspector_notice(sim):
    sim.add_booking("I1", "InspectorGuest1", "double", START, START + timedelta(hours=12))
    sim.add_booking("I2", "InspectorGuest2", "double", START, START + timedelta(hours=12))
    sim.force_room("I1", "205")
    sim.force_room("I2", "305")
    sim.add_notice(
        "A safety inspector is coming. Rooms 205 and 305 must be empty and clean "
        "at 17:09 and stay that way for one hour. Guests in those rooms need to "
        "be moved to other rooms.",
        START + timedelta(hours=6),
    )


def check_inspector_notice(sim, engine, tmp):
    for bid, old in (("I1", "205"), ("I2", "305")):
        b = engine.state["bookings"][bid]
        history = b.get("room_history") or []
        check(history and history[-1] != old, f"{bid} moved out of {old}")
    for room in ("205", "305"):
        check(bool(engine.state["blocks"].get(room)), f"room {room} blocked for the inspection")
        check(engine.state["rooms"][room].get("clean"), f"room {room} cleaned")
    notice = list(engine.state["notices"].values())[0]
    check("prepare" in (notice.get("categories") or []), "notice understood as room preparation")
    check(not (notice.get("repair_rooms") or []), "no repair person sent for an inspection notice")
    check(notice.get("actions_complete"), "inspector notice handled")


def stale_snapshot(sim):
    sim.add_booking("T1", "OneNight", "single", START, START + timedelta(hours=3))


def check_stale_snapshot(sim, engine, tmp):
    stats = engine.state["stats"]
    check(
        stats["cleanings_started"] == 1,
        f"stale snapshot did not trigger repeat cleaning (started {stats['cleanings_started']})",
    )
    room = engine.state["rooms"]["101"] if "101" in engine.state["rooms"] else None
    cleaned = [k for k, r in engine.state["rooms"].items() if r.get("clean_attempts") == 0]
    check(bool(cleaned), "a cleaned room was left alone")


def main() -> int:
    run_case("waitlist rescued by cancellation", waitlist_success, check_waitlist_success)
    run_case("waitlist gives up after 30 minutes", waitlist_failure, check_waitlist_failure)
    run_case("cleaning stress with two cleaners", cleaning_stress, check_cleaning_stress)
    run_case("lift notice moves step-free guests", elevator_notice, check_elevator_notice)
    run_case("repair-only notice", repair_notice, check_repair_notice)
    run_case("deep-clean notice", cleaning_notice, check_cleaning_notice)
    run_case("inspector notice", inspector_notice, check_inspector_notice)
    run_case("stale room snapshot after cleaning", stale_snapshot, check_stale_snapshot)
    print("\nALL EXTRA CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
