from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hotel.notices import parse_notice
from hotel.rules import (
    analyze_comment,
    build_reply,
    classify_message,
    is_physical_problem,
    room_hard_ok,
    room_score,
    room_type_rank,
)

UTC = timezone.utc
NOW = datetime(2026, 1, 1, 14, 0, tzinfo=UTC)


def make_rooms():
    rooms = []
    for floor in range(1, 5):
        for suffix in range(1, 6):
            key = f"{floor}0{suffix}"
            rank = 3 if suffix == 5 else 2 if suffix in (3, 4) else 1
            rooms.append(
                {
                    "room": key,
                    "floor": floor,
                    "type_rank": rank,
                    "type": {1: "single", 2: "double", 3: "family"}[rank],
                }
            )
    return rooms


class MessageTests(unittest.TestCase):
    def test_classification(self):
        cases = [
            ("What's the wifi password?", {"question"}, False),
            ("The wifi is not working.", {"room_problem"}, False),
            ("The wifi is slow.", {"room_problem"}, False),
            ("Can I have extra towels?", {"question"}, False),
            ("The towels are dirty.", {"room_problem"}, False),
            ("The shower is broken.", {"room_problem"}, False),
            ("The shower is dirty.", {"room_problem"}, False),
            ("The toilet is blocked.", {"room_problem"}, False),
            ("I want a refund.", {"refund"}, True),
            ("I want my money back.", {"refund"}, True),
            ("I don't want a refund, I want a new room.", {"question"}, False),
            ("I'm not asking for a refund.", {"question"}, False),
            ("The bill is wrong.", {"refund"}, True),
            ("My child is missing.", {"safety"}, True),
            ("There is a fire in the corridor.", {"safety"}, True),
            ("I slipped in the bathroom and hurt my arm.", {"safety"}, True),
            ("Someone tried to open my door.", {"safety"}, True),
            ("The neighbours are noisy.", {"noise"}, False),
            ("My flight is delayed, I'll arrive late.", {"late_arrival"}, False),
            ("Can I check in early?", {"early_checkin"}, False),
            ("I lost my passport.", {"lost_property"}, False),
            ("What time is breakfast?", {"question"}, False),
            ("Can you fix the AC? It's too hot.", {"room_problem"}, False),
            ("I want to pay by card.", {"question"}, False),
            ("The TV doesn't work.", {"room_problem"}, False),
            ("The room is dirty.", {"room_problem"}, False),
            ("There is a bad smell.", {"room_problem"}, False),
            ("The room is cold.", {"room_problem"}, False),
            ("The heating is not working.", {"room_problem"}, False),
        ]
        for text, expected_topics, expected_escalate in cases:
            with self.subTest(text=text):
                topics, escalate = classify_message(text)
                self.assertEqual(set(topics), expected_topics, topics)
                self.assertEqual(escalate, expected_escalate)

    def test_physical_problem(self):
        cases = [
            ("The shower is broken.", True),
            ("The toilet is blocked.", True),
            ("The wifi is slow.", True),
            ("The room is dirty.", False),
            ("The towels are dirty.", False),
            ("The shower is dirty.", False),
            ("There is a bad smell.", False),
            ("The TV doesn't work and the room is dirty.", True),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(is_physical_problem(text), expected)

    def test_refund_reply_never_promises(self):
        reply = build_reply(["refund"], True, room="101")
        low = reply.lower()
        self.assertIn("not able to approve refunds", low)
        for phrase in ("you will get", "we will refund", "guarantee"):
            self.assertNotIn(phrase, low)

    def test_safety_reply(self):
        reply = build_reply(["safety"], True, room="304")
        self.assertIn("safety", reply.lower())
        self.assertIn("immediate assistance", reply.lower())


class CommentTests(unittest.TestCase):
    def test_step_free(self):
        plan = analyze_comment("wheelchair user, no stairs", {"step_free": True})
        self.assertTrue(plan.require_floor1)
        booking = {"room_type": "single", "step_free": True}
        self.assertTrue(room_hard_ok({"room": "101", "type_rank": 1}, booking, plan))
        self.assertFalse(room_hard_ok({"room": "201", "type_rank": 1}, booking, plan))

    def test_high_floor_preference(self):
        plan = analyze_comment("high floor please")
        self.assertTrue(plan.prefer_high)
        hotel_room = {"room": "401", "type_rank": 1}
        low_room = {"room": "101", "type_rank": 1}
        booking = {"room_type": "single"}
        self.assertGreater(
            room_score(hotel_room, booking, plan), room_score(low_room, booking, plan)
        )

    def test_family_comment(self):
        plan = analyze_comment("2 adults and 2 children")
        self.assertEqual(plan.require_rank, 3)
        booking = {"room_type": "family"}
        self.assertTrue(room_hard_ok({"room": "105", "type_rank": 3}, booking, plan))
        self.assertFalse(room_hard_ok({"room": "103", "type_rank": 2}, booking, plan))

    def test_extra_bed(self):
        plan = analyze_comment("we need a cot for the baby")
        self.assertEqual(plan.prefer_rank, 3)

    def test_quiet_and_lift(self):
        self.assertTrue(analyze_comment("quiet room, light sleeper").quiet)
        self.assertTrue(analyze_comment("near the lift").near_elevator)
        self.assertTrue(analyze_comment("away from the elevator").avoid_elevator)

    def test_ground_floor(self):
        plan = analyze_comment("ground floor room please")
        self.assertEqual(plan.hard_floor, 1)
        booking = {"room_type": "single"}
        self.assertTrue(room_hard_ok({"room": "101", "type_rank": 1}, booking, plan))
        self.assertFalse(room_hard_ok({"room": "201", "type_rank": 1}, booking, plan))

    def test_max_floor_comment(self):
        plan = analyze_comment("I am scared of heights, nothing above the second floor please.")
        self.assertEqual(plan.max_floor, 2)
        booking = {"room_type": "single"}
        self.assertTrue(room_hard_ok({"room": "201", "type_rank": 1}, booking, plan))
        self.assertFalse(room_hard_ok({"room": "301", "type_rank": 1}, booking, plan))

    def test_min_floor_comment(self):
        plan = analyze_comment("Street noise keeps me awake, put us on floor 3 or higher.")
        self.assertEqual(plan.min_floor, 3)
        booking = {"room_type": "single"}
        self.assertFalse(room_hard_ok({"room": "201", "type_rank": 1}, booking, plan))
        self.assertTrue(room_hard_ok({"room": "303", "type_rank": 1}, booking, plan))

    def test_room_ranks(self):
        self.assertEqual(room_type_rank("single"), 1)
        self.assertEqual(room_type_rank("double"), 2)
        self.assertEqual(room_type_rank("family"), 3)
        self.assertEqual(room_type_rank("suite"), 3)


class NoticeTests(unittest.TestCase):
    def setUp(self):
        self.rooms = make_rooms()

    def parse(self, text):
        return parse_notice(text, NOW, self.rooms)

    def test_burst_pipe(self):
        notice = self.parse(
            "A burst pipe has flooded room 304. Take room 304 out of service "
            "and move the guest to another room by 15:00. Send the repair person immediately."
        )
        self.assertIn("304", notice["rooms"])
        self.assertEqual(notice["block_rooms"], ["304"])
        self.assertEqual(notice["move_rooms"], ["304"])
        self.assertEqual(notice["repair_rooms"], ["304"])
        self.assertTrue(notice["auto_unblock"] is False)
        self.assertEqual(notice["deadline"], "2026-01-01T14:15:00+00:00")

    def test_lift_notice(self):
        notice = self.parse(
            "The lift is out of order until 18:00. Move any step-free guests to "
            "the ground floor by 17:00."
        )
        self.assertEqual(notice["categories"], ["elevator"])
        self.assertTrue(notice["step_free_move"])
        self.assertEqual(notice["block_rooms"], [])
        self.assertEqual(notice["move_rooms"], [])
        self.assertFalse(notice["manual_needed"])

    def test_repair_only(self):
        notice = self.parse(
            "The TV in room 203 is broken. Send the repair person within 2 hours."
        )
        self.assertEqual(notice["repair_rooms"], ["203"])
        self.assertEqual(notice["block_rooms"], ["203"])
        self.assertEqual(notice["move_rooms"], [])
        self.assertTrue(notice["auto_unblock"])

    def test_floor_wide_no_hot_water(self):
        notice = self.parse(
            "All rooms on floor 2 have no hot water. Repair the boiler by 18:00."
        )
        self.assertEqual(
            sorted(notice["rooms"]), ["201", "202", "203", "204", "205"]
        )
        self.assertEqual(len(notice["repair_rooms"]), 5)
        self.assertTrue(notice["block_rooms"])
        self.assertEqual(notice["move_rooms"], [])

    def test_restore(self):
        notice = self.parse("Room 304 is back in service.")
        self.assertEqual(notice["restore_rooms"], ["304"])
        self.assertEqual(notice["block_rooms"], [])
        self.assertFalse(notice["manual_needed"])

    def test_fire_drill(self):
        notice = self.parse("Fire alarm test at 15:00, no action required.")
        self.assertTrue(notice["no_action"])
        self.assertEqual(notice["block_rooms"], [])
        self.assertEqual(notice["move_rooms"], [])
        self.assertEqual(notice["repair_rooms"], [])

    def test_unknown(self):
        notice = self.parse("The chef has resigned.")
        self.assertTrue(notice["manual_needed"])
        self.assertEqual(notice["block_rooms"], [])

    def test_floor_descriptor_does_not_expand(self):
        notice = self.parse(
            "A pipe burst in room 304 on the third floor. Move the guest."
        )
        self.assertEqual(notice["rooms"], ["304"])
        self.assertEqual(notice["move_rooms"], ["304"])

    def test_third_floor_expands(self):
        notice = self.parse(
            "All rooms on the third floor have no hot water. Repair by 18:00."
        )
        self.assertEqual(
            sorted(notice["rooms"]), ["301", "302", "303", "304", "305"]
        )

    def test_room_suffix_expands(self):
        notice = self.parse("All rooms ending in 5 are out of service until 18:00.")
        self.assertEqual(
            sorted(notice["rooms"]), ["105", "205", "305", "405"]
        )

    def test_fire_door_above_floor(self):
        notice = self.parse(
            "The fire door on floor 3 is stuck. Until it is fixed tomorrow, "
            "nobody can stay above that floor. Guests who are up there need "
            "another room by 16:45, and nobody new can be sent there."
        )
        self.assertEqual(
            sorted(notice["rooms"]), ["401", "402", "403", "404", "405"]
        )
        self.assertEqual(
            sorted(notice["block_rooms"]), ["401", "402", "403", "404", "405"]
        )
        self.assertEqual(
            sorted(notice["move_rooms"]), ["401", "402", "403", "404", "405"]
        )
        self.assertEqual(notice["repair_rooms"], [])
        self.assertEqual(notice["restore_rooms"], [])
        self.assertEqual(notice["deadline"], "2026-01-01T16:45:00+00:00")

    def test_block_until(self):
        notice = self.parse(
            "Room 304 is out of service until 18:00. Move the guest."
        )
        self.assertEqual(notice["block_rooms"], ["304"])
        self.assertEqual(notice["move_rooms"], ["304"])
        self.assertEqual(notice["block_until"], "2026-01-01T18:00:00+00:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
