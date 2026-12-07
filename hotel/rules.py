from __future__ import annotations

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Rooms and booking suitability
# --------------------------------------------------------------------------

VALID_ROOMS = {
    f"{floor}0{suffix}" for floor in range(1, 5) for suffix in range(1, 6)
}

TYPE_RANK = {"single": 1, "double": 2, "family": 3}
RANK_TYPE = {1: "single", 2: "double", 3: "family"}

TOPIC_ORDER = [
    "safety",
    "refund",
    "room_problem",
    "noise",
    "late_arrival",
    "early_checkin",
    "lost_property",
    "question",
]


def room_key(room) -> str:
    if room is None:
        return ""
    if isinstance(room, float) and room.is_integer():
        return str(int(room))
    return str(room).strip()


def room_number(room) -> int | None:
    key = room_key(room)
    return int(key) if key.isdigit() else None


def room_floor(room, explicit=None) -> int | None:
    if explicit is not None:
        try:
            return int(explicit)
        except (TypeError, ValueError):
            pass
    num = room_number(room)
    return num // 100 if num else None


def room_suffix(room) -> int | None:
    num = room_number(room)
    return num % 10 if num else None


def room_type_rank(room_type) -> int:
    value = str(room_type or "").strip().lower()
    if not value:
        return 1
    if "family" in value or "suite" in value or "apartment" in value:
        return 3
    if any(word in value for word in ("double", "twin", "queen", "king", "deluxe")):
        return 2
    if "single" in value:
        return 1
    return 1


def infer_room_type(room) -> int:
    suffix = room_suffix(room)
    if suffix == 5:
        return 3
    if suffix in (3, 4):
        return 2
    return 1


@dataclass
class CommentPlan:
    """What a booking's free-text comment asks of the room assignment."""

    require_floor1: bool = False
    hard_floor: int | None = None
    min_floor: int | None = None
    max_floor: int | None = None
    prefer_high: bool = False
    prefer_low: bool = False
    quiet: bool = False
    near_elevator: bool = False
    avoid_elevator: bool = False
    view: bool = False
    require_rank: int | None = None
    prefer_rank: int | None = None
    connecting: bool = False
    notes: list[str] = field(default_factory=list)

    def merge(self, other: "CommentPlan") -> None:
        self.require_floor1 = self.require_floor1 or other.require_floor1
        if other.hard_floor is not None:
            self.hard_floor = other.hard_floor
        if other.min_floor is not None:
            self.min_floor = max(self.min_floor or 1, other.min_floor)
        if other.max_floor is not None:
            self.max_floor = min(self.max_floor or 4, other.max_floor)
        self.prefer_high = self.prefer_high or other.prefer_high
        self.prefer_low = self.prefer_low or other.prefer_low
        self.quiet = self.quiet or other.quiet
        self.near_elevator = self.near_elevator or other.near_elevator
        self.avoid_elevator = self.avoid_elevator or other.avoid_elevator
        self.view = self.view or other.view
        if other.require_rank is not None:
            self.require_rank = max(self.require_rank or 0, other.require_rank)
        if other.prefer_rank is not None:
            self.prefer_rank = max(self.prefer_rank or 0, other.prefer_rank)
        self.connecting = self.connecting or other.connecting
        for note in other.notes:
            if note not in self.notes:
                self.notes.append(note)


ACCESSIBLE_RE = re.compile(
    r"step[\s-]?free|wheelchair|mobility|no stairs|can't climb|"
    r"cannot climb|disabled|handicap|accessible|walking frame|crutches|"
    r"can't use (?:the )?(?:lift|elevator)|cannot use (?:the )?(?:lift|elevator)|"
    r"no (?:lift|elevator)|avoid (?:the )?(?:lift|elevator)|"
    r"can't manage steps|cannot manage steps|need (?:a )?ground[\s-]?floor",
    re.I,
)
GROUND_RE = re.compile(r"ground[\s-]?floor|first floor|floor 1\b|street level", re.I)
HIGH_RE = re.compile(r"high[\s-]?floor|upper[\s-]?floor|top[\s-]?floor|higher floor", re.I)
LOW_RE = re.compile(r"low[\s-]?floor|lower floor", re.I)
QUIET_RE = re.compile(
    r"quiet|peaceful|light sleeper|no noise|silence|"
    r"keeps? me awake|can'?t sleep|cannot sleep|hard to sleep|"
    r"street noise|traffic noise|noisy (?:street|road)",
    re.I,
)
NEAR_LIFT_RE = re.compile(r"near (?:the )?(?:lift|elevator)|close to (?:the )?(?:lift|elevator)", re.I)
FAR_LIFT_RE = re.compile(r"far from (?:the )?(?:lift|elevator)|away from (?:the )?(?:lift|elevator)", re.I)
VIEW_RE = re.compile(r"sea view|ocean view|garden view|balcony|terrace|view", re.I)
HEIGHTS_RE = re.compile(r"scared of heights|afraid of heights|fear of heights|vertigo|acrophob", re.I)
EXTRA_BED_RE = re.compile(r"extra bed|rollaway|cot\b|crib|baby bed|travel cot", re.I)
FAMILY_ROOM_RE = re.compile(r"family room|family suite|room for (?:four|4|five|5)", re.I)
DOUBLE_RE = re.compile(
    r"double room|twin room|two beds|2 beds|two separate beds|queen|king", re.I
)
CONNECTING_RE = re.compile(r"connecting|adjoining|next to each other|same floor", re.I)
CHILD_RE = re.compile(r"child|children|kid|kids|baby|infant|toddler", re.I)

FLOOR_WORDS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "ground": 1,
    "top": 4,
}

MAX_FLOOR_RE = re.compile(
    r"(?:no(?:thing)?|not|never)\s+(?:above|higher than|over)\s+(?:the\s+)?"
    r"(?:(\d)(?:st|nd|rd|th)|(first|second|third|fourth))\s+floor|"
    r"no higher than\s+(?:floor\s+)?(\d)|"
    r"(?:at most|maximum|max\.?)\s+(?:floor\s+)?(\d)",
    re.I,
)
MIN_FLOOR_RE = re.compile(
    r"(?:floor\s+)?(\d)(?:st|nd|rd|th)?\s*floor?\s+or\s+(?:higher|above|up)|"
    r"(\d)(?:st|nd|rd|th)\s+floor\s+or\s+(?:higher|above|up)|"
    r"at least\s+(?:floor\s+)?(\d)|"
    r"(?:floor\s+)?(\d)\s+or\s+(?:higher|above)",
    re.I,
)


def _floor_from_match(match: re.Match) -> int | None:
    for group in match.groups():
        if not group:
            continue
        if group.isdigit():
            value = int(group)
            if 1 <= value <= 4:
                return value
        elif group.lower() in FLOOR_WORDS:
            return FLOOR_WORDS[group.lower()]
    return None


def analyze_comment(comment: str | None, booking: dict | None = None) -> CommentPlan:
    """Translate a free-text booking comment into hard/soft room constraints.

    Hard constraints are things the brief explicitly says to follow (access,
    room size).  Preferences (high floor, quiet, view) are scored but relaxed
    if honouring them would leave a guest with no room at all.
    """
    plan = CommentPlan()
    text = str(comment or "")
    booking = booking or {}
    if not text.strip():
        return plan
    low = text.lower()

    if ACCESSIBLE_RE.search(text):
        plan.require_floor1 = True
        plan.notes.append("accessible/step-free")
    if GROUND_RE.search(text):
        # Floor 1 is the hotel's ground level; "first floor" is treated the
        # same way because the API numbers the ground floor as floor 1.
        plan.hard_floor = 1
        plan.notes.append("ground floor")
    if HIGH_RE.search(text):
        plan.prefer_high = True
        plan.notes.append("high floor")
    if LOW_RE.search(text):
        plan.prefer_low = True
        plan.notes.append("low floor")

    max_match = MAX_FLOOR_RE.search(text)
    if max_match:
        floor = _floor_from_match(max_match)
        if floor:
            plan.max_floor = floor
            plan.notes.append(f"max floor {floor}")
    min_match = MIN_FLOOR_RE.search(text)
    if min_match:
        floor = _floor_from_match(min_match)
        if floor:
            plan.min_floor = floor
            plan.notes.append(f"min floor {floor}")
    if HEIGHTS_RE.search(text):
        plan.prefer_low = True
        if plan.max_floor is None:
            plan.max_floor = 3
        plan.notes.append("fear of heights")
    if QUIET_RE.search(text):
        plan.quiet = True
        plan.notes.append("quiet")
    if NEAR_LIFT_RE.search(text):
        plan.near_elevator = True
        plan.notes.append("near lift")
    if FAR_LIFT_RE.search(text):
        plan.avoid_elevator = True
        plan.notes.append("away from lift")
    if VIEW_RE.search(text):
        plan.view = True
        plan.notes.append("view")
    if EXTRA_BED_RE.search(text):
        plan.prefer_rank = max(plan.prefer_rank or 0, 3)
        plan.notes.append("extra bed/cot")
    if FAMILY_ROOM_RE.search(text):
        plan.require_rank = max(plan.require_rank or 0, 3)
        plan.notes.append("family room")
    elif DOUBLE_RE.search(text):
        plan.require_rank = max(plan.require_rank or 0, 2)
    if CONNECTING_RE.search(text):
        plan.connecting = True
        plan.notes.append("connecting/adjacent")

    # Party size mentioned in the comment.  Room type is already the booked
    # minimum; this only raises it when the text clearly needs more space.
    people = _party_size(low)
    if people is not None:
        needed = 1 if people <= 1 else 2 if people <= 2 else 3 if people >= 3 else 1
        # Three people can fit a double with an extra bed; four need family.
        needed = 1 if people <= 1 else 2 if people <= 3 else 3
        plan.require_rank = max(plan.require_rank or 0, needed)
        plan.notes.append(f"party size {people}")

    children = _as_int(booking.get("children"))
    if children:
        plan.prefer_rank = max(plan.prefer_rank or 0, 3 if children >= 2 else 2)
        plan.notes.append(f"{children} child(ren)")

    if CHILD_RE.search(text):
        plan.prefer_rank = max(plan.prefer_rank or 0, 2)
    return plan


def _as_int(value, default=0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (list, tuple, dict, set)):
        return len(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _party_size(low: str) -> int | None:
    total = 0
    found = False
    for match in re.finditer(r"(\d+)\s*(adults?|people|persons?|guests?|children|kids?)", low):
        n = int(match.group(1))
        unit = match.group(2)
        total += n
        found = True
    if found and total > 0:
        return total
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
    for word, n in words.items():
        if re.search(rf"\b{word}\s+(adults?|people|persons?|guests?)\b", low):
            return n
    return None


def required_rank(booking: dict, plan: CommentPlan) -> int:
    booked = room_type_rank(booking.get("room_type"))
    return max(booked, plan.require_rank or 0)


def room_hard_ok(room: dict, booking: dict, plan: CommentPlan, relax: bool = False) -> bool:
    key = room_key(room.get("room"))
    if not key:
        return False
    rank = room.get("type_rank")
    if rank is None:
        rank = room_type_rank(room.get("type")) if room.get("type") else infer_room_type(key)
    if rank < required_rank(booking, plan):
        return False
    floor = room_floor(key, room.get("floor"))
    if booking.get("step_free") or plan.require_floor1:
        if floor != 1:
            return False
    if plan.hard_floor is not None and not relax:
        if floor != plan.hard_floor:
            return False
    ok_min = plan.min_floor is None or floor >= plan.min_floor
    ok_max = plan.max_floor is None or floor <= plan.max_floor
    if not relax and not (ok_min and ok_max):
        return False
    return True


def room_score(room: dict, booking: dict, plan: CommentPlan) -> int:
    key = room_key(room.get("room"))
    floor = room_floor(key, room.get("floor")) or 1
    suffix = room_suffix(key) or 0
    rank = room.get("type_rank")
    if rank is None:
        rank = room_type_rank(room.get("type")) if room.get("type") else infer_room_type(key)
    req = required_rank(booking, plan)

    score = 0
    if rank == req:
        score += 60
    else:
        score += 40 - 8 * (rank - req)  # upgrades are fine, just less preferred

    if plan.prefer_rank and rank >= plan.prefer_rank:
        score += 12
    elif plan.prefer_rank:
        score -= 8 * (plan.prefer_rank - rank)

    if plan.prefer_high:
        score += floor * 14
    if plan.prefer_low:
        score += (5 - floor) * 14
    if plan.min_floor is not None:
        score += 20 if floor >= plan.min_floor else -20 * (plan.min_floor - floor)
    if plan.max_floor is not None:
        score += 20 if floor <= plan.max_floor else -20 * (floor - plan.max_floor)
    if plan.hard_floor == floor:
        score += 25
    if plan.quiet:
        score += (floor - 1) * 8
        # Rooms ending in 1 are assumed to sit nearest the lift/stair core.
        if suffix == 1:
            score -= 12
        else:
            score += 6
    if plan.near_elevator:
        score += 22 if suffix == 1 else 0
    if plan.avoid_elevator:
        score += 12 if suffix != 1 else 0
    if plan.view:
        score += floor * 5
    if plan.connecting:
        score += 4

    # Small deterministic tie-break: lower room number first.
    score += max(0, 5 - (room_number(key) or 999) % 10)
    return score


# --------------------------------------------------------------------------
# Guest messages
# --------------------------------------------------------------------------

SAFETY_RE = re.compile(
    r"\bhurt\b|\binjur|\bbleed|\bblood\b|\bfire\b|\bsmoke\b|\bgas\b|"
    r"carbon monoxide|\belectrocut|\belectric shock|\bshock(?:ed)? by the (?:socket|wire|light)|"
    r"\bfell\b|\bfall(?:ing)?\b|\bslipped\b|\bslip(?:pery)?\b|\bdizzy\b|faint|"
    r"chest pain|can't breathe|cannot breathe|breathing|allergic reaction|"
    r"emergency|\bdanger(?:ous)?\b|unsafe|\bhazard|broken glass|"
    r"railing|balcony.*(?:loose|broken|unsafe)|lock.*(?:broken|jammed)|"
    r"broken lock|lost key|no way to lock|intruder|"
    r"stranger.*(?:room|door)|someone.*(?:in|entered).*room|"
    r"someone.*(?:open|opening|tried|trying).*(?:door|room)|"
    r"tried to (?:open|enter).*(?:door|room)|"
    r"threaten|attack|assault|robbed|robbery|theft|stolen|"
    r"missing child|child.*missing|missing person|"
    r"medical|ambulance|hospital|doctor|"
    r"feel(?:ing)? sick|vomit|food poisoning|unwell|fever|"
    r"police|call the police",
    re.I,
)
REFUND_RE = re.compile(
    r"refund|money back|reimburse|compensat|discount|free night|"
    r"overcharg|charged twice|wrong charge|credit(?:ed)? back|"
    r"bill is wrong|reduce the (?:price|rate)|"
    r"shouldn'?t have to pay|should not have to pay|won'?t pay|not paying|"
    r"don'?t think .{0,25}should (?:have to )?pay|should not pay|shouldn'?t pay|"
    r"take (?:it )?off the bill|remove .{0,20}bill|off (?:the|my) bill|"
    r"free of charge|complementary|complimentary|comp(?:ed)?\b|waive|"
    r"amount will be returned|money returned|returned to (?:my|the) card",
    re.I,
)
REFUND_SETTLED_RE = re.compile(
    r"refund (?:from|at) (?:my|the) last|refund (?:came|has come|went) through|"
    r"already (?:got|received) (?:it|the refund)|not a complaint",
    re.I,
)
REFUND_NEGATION_RE = re.compile(
    r"(?:don't|do not|not|no)\s+(?:want|need|asking for|after)\s+(?:a\s+)?"
    r"(?:refund|money back|compensation)",
    re.I,
)
NOISE_RE = re.compile(
    r"noise|noisy|\bloud\b|party|\bmusic\b|shouting|construction|drilling|"
    r"barking|traffic|thin walls|neighbours?|"
    r"\bbass\b|thump|stomp|footsteps|screaming|yelling|karaoke|"
    r"hoover|vacuum|renovation|hammering|sawing|alarm going off|"
    r"woken|woke|keeps? me awake",
    re.I,
)
LATE_RE = re.compile(
    r"late arrival|arriving late|will be late|delayed|delay|"
    r"flight.*(?:late|cancel|delay)|train.*(?:late|cancel|delay)|"
    r"traffic|can't make (?:it|check.?in)|miss(?:ed)? (?:my )?check.?in|"
    r"arriv(?:e|ing) (?:after|around) (?:10|11|22|23|midnight)|"
    r"later than (?:we|i) (?:said|planned)|running late|be (?:a bit |slightly )?late|"
    r"may be late|might be late|might arrive late|motorway|highway|freeway|"
    r"don'?t give (?:our|my) room away|keep (?:our|my) room",
    re.I,
)
EARLY_RE = re.compile(
    r"early check.?in|check.?in early|arriving early|arrive early|"
    r"before check.?in|earlier than check.?in|can i check.?in now|"
    r"arriv(?:e|ing) (?:before|around) (?:12|13|14)|"
    r"sooner than planned|earlier than planned|already in town|"
    r"check.?in sooner|get into the room sooner|arrive sooner",
    re.I,
)
LOST_RE = re.compile(
    r"\blost\b|\bleft (?:my|behind|it)\b|\bforgot\b|can't find|"
    r"wallet|passport|\bphone\b|charger|luggage|suitcase|\bbag\b|jewell?ery|"
    r"headphones|laptop|\bkeys?\b(?!\s*card)",
    re.I,
)
INFO_RE = re.compile(
    r"breakfast|parking|check.?out time|pool|gym|restaurant|\bbar\b|"
    r"taxi|airport|directions|luggage storage|late check.?out|"
    r"how do i|where is|what time|is there",
    re.I,
)

# A fault that is a genuine problem even without context ("the shower is
# broken").  These are the cases that should be tagged room_problem.
PROBLEM_STRONG_RE = re.compile(
    r"broken|not working|doesn't work|does not work|out of order|faulty|damaged|"
    r"leak|leaking|drip|no hot water|no water|water pressure|"
    r"not clean|no heating|heating (?:is )?(?:off|broken|not working)|"
    r"heater|radiator|"
    r"dirty|filthy|\bstain(?:s|ed)?\b|smell|smelly|mould|mold|"
    r"cockroach|insect|\bbug\b|\bants?\b|mouse|mice|\brat\b|bed bug|"
    r"blocked|clogged|won't flush|wont flush|not flushing|"
    r"no power|power cut|power outage|"
    r"too cold|too hot|freezing|boiling|room is cold|room is hot|"
    r"like an oven|blows? warm air|blowing warm air|no cool air|"
    r"won'?t cool|won'?t heat|not responding|whatever i press|"
    r"unit on the wall|thermostat|"
    r"(?:door|window|drawer|key|lock|tap|shower|toilet|blind|curtain) (?:is )?stuck|"
    r"stuck (?:open|closed|shut)|jammed|flicker|\bdead\b|uncomfortable|lumpy|hard bed|"
    r"no towels|no toilet paper|no pillows|none left|locked out|key card|"
    r"key doesn't work|key does not work",
    re.I,
)
# Amenities only become a room_problem when the guest also signals a fault
# ("the TV isn't working"), not when they ask for one ("can I have a towel?").
AMENITY_RE = re.compile(
    r"air con|aircon|a/c|hvac|\btv\b|television|remote|\blight\b|bulb|lamp|"
    r"shower|toilet|sink|drain|flush|wi.?fi|internet|door|lock|key|"
    r"window|curtain|blind|fridge|minibar|\bsafe\b|socket|plug|kettle|"
    r"coffee machine|hairdryer|towel|sheet|pillow|blanket|"
    r"hot water|heating|radiator|\bac\b",
    re.I,
)
NEGATIVE_CONTEXT_RE = re.compile(
    r"\bnot\b|n't|\bno\b|none|won't|wont|can't|cannot|doesn't|does not|isn't|"
    r"broken|leak|dirty|smell|stuck|jammed|blocked|clogged|flicker|dead|"
    r"missing|slow|\bdown\b|faulty|damaged|weak|poor|freezing|cold|hot|"
    r"out of|locked out|empty",
    re.I,
)
REPAIR_RE = re.compile(
    r"broken|not working|doesn't work|does not work|out of order|faulty|damaged|"
    r"leak|leaking|drip|no hot water|no water|water pressure|"
    r"air con|aircon|a/c|\bac\b|hvac|heating|heater|radiator|"
    r"\btv\b|television|remote|\blight\b|bulb|lamp|shower|toilet|sink|"
    r"drain|blocked|clogged|flush|wi.?fi|internet|door|lock|window|"
    r"fridge|minibar|\bsafe\b|socket|plug|kettle|coffee machine|hairdryer|"
    r"blind|curtain|no power|power cut|power outage|gas\b|smoke|fire|"
    r"stuck|jammed",
    re.I,
)
HOUSEKEEPING_ONLY_RE = re.compile(
    r"dirty|filthy|\bstain(?:s|ed)?\b|smell|smelly|mould|mold|towel|sheet|pillow|"
    r"blanket|hair|crumb|dust",
    re.I,
)
HARD_FAULT_RE = re.compile(
    r"broken|not working|doesn't work|out of order|faulty|damaged|leak|leaking|"
    r"drip|no hot water|no water|water pressure|air con|aircon|a/c|hvac|"
    r"heating|heater|radiator|\btv\b|television|remote|\blight\b|bulb|lamp|"
    r"blocked|clogged|flush|drain|wi.?fi|internet|door|lock|window|fridge|"
    r"minibar|\bsafe\b|socket|plug|kettle|coffee machine|hairdryer|"
    r"blind|curtain|no power|power cut|power outage|gas\b|smoke|fire|"
    r"stuck|jammed",
    re.I,
)


def classify_message(text: str) -> tuple[list[str], bool]:
    """Return (topics, escalate).  Escalate only for money or safety."""
    body = str(text or "")
    topics: set[str] = set()

    if SAFETY_RE.search(body):
        topics.add("safety")
    if (
        REFUND_RE.search(body)
        and not REFUND_NEGATION_RE.search(body)
        and not REFUND_SETTLED_RE.search(body)
    ):
        topics.add("refund")

    problem = bool(PROBLEM_STRONG_RE.search(body))
    if not problem and AMENITY_RE.search(body) and NEGATIVE_CONTEXT_RE.search(body):
        problem = True
    if problem:
        topics.add("room_problem")

    if NOISE_RE.search(body):
        topics.add("noise")
    if LATE_RE.search(body):
        topics.add("late_arrival")
    if EARLY_RE.search(body):
        topics.add("early_checkin")
    if LOST_RE.search(body):
        topics.add("lost_property")
    if INFO_RE.search(body):
        topics.add("question")
    if not topics:
        topics.add("question")

    ordered = [t for t in TOPIC_ORDER if t in topics]
    escalate = ("safety" in topics) or ("refund" in topics)
    return ordered, escalate


def is_physical_problem(text: str) -> bool:
    body = str(text or "")
    if not REPAIR_RE.search(body):
        return False
    # Cleanliness/linen complaints are housekeeping, not a repair job, unless
    # a genuine fault is also mentioned (e.g. "dirty AND the shower is broken").
    if HOUSEKEEPING_ONLY_RE.search(body) and not HARD_FAULT_RE.search(body):
        return False
    return True


def extract_rooms(text: str) -> list[str]:
    """Find every valid room number, expanding ranges like 201-203."""
    body = str(text or "")
    found: list[str] = []
    for match in re.finditer(r"\b(10[1-5]|20[1-5]|30[1-5]|40[1-5])\b", body):
        found.append(match.group(1))
    for match in re.finditer(
        r"\b(10[1-5]|20[1-5]|30[1-5]|40[1-5])\s*(?:-|–|—|to)\s*(10[1-5]|20[1-5]|30[1-5]|40[1-5])\b",
        body,
        re.I,
    ):
        a, b = int(match.group(1)), int(match.group(2))
        if 100 < a <= b < 500:
            for n in range(a, b + 1):
                key = str(n)
                if key in VALID_ROOMS and key not in found:
                    found.append(key)
    # Preserve order, remove duplicates.
    seen = set()
    out = []
    for room in found:
        if room not in seen:
            seen.add(room)
            out.append(room)
    return out


def extract_floors(text: str) -> list[int]:
    body = str(text or "").lower()
    floors: set[int] = set()
    if re.search(r"ground floor|street level", body):
        floors.add(1)
    if re.search(r"top floor", body):
        floors.add(4)
    for match in re.finditer(r"\bfloor\s*([1-4])\b", body):
        floors.add(int(match.group(1)))
    for match in re.finditer(r"\b([1-4])(?:st|nd|rd|th)\s*floor\b", body):
        floors.add(int(match.group(1)))
    for word, number in {
        "ground": 1,
        "first": 1,
        "second": 2,
        "third": 3,
        "fourth": 4,
        "top": 4,
    }.items():
        if re.search(rf"\b{word}\s+floor\b", body):
            floors.add(number)
    # "floors 2 and 3", "floors 2, 3 and 4"
    for match in re.finditer(r"\bfloors?\s*((?:[1-4]\s*(?:,|and|&|\s)\s*)+)", body):
        for number in re.findall(r"[1-4]", match.group(1)):
            floors.add(int(number))
    return sorted(floors)


def extract_room_types(text: str) -> list[int]:
    body = str(text or "").lower()
    ranks: list[int] = []
    if re.search(r"\bfamily rooms?\b|\bsuites?\b", body):
        ranks.append(3)
    if re.search(r"\bdouble rooms?\b|\btwin rooms?\b", body):
        ranks.append(2)
    if re.search(r"\bsingle rooms?\b", body):
        ranks.append(1)
    return ranks


# --------------------------------------------------------------------------
# Reply drafting
# --------------------------------------------------------------------------

def build_reply(
    topics: list[str],
    escalate: bool,
    *,
    room: str | None = None,
    guest: str | None = None,
    text: str | None = None,
) -> str:
    """Compose a warm, honest reply without ever promising money back."""
    topic_set = set(topics)
    room_phrase = f" in room {room}" if room else ""
    sentences: list[str] = []

    if "safety" in topic_set:
        sentences.append(
            "I'm very sorry — your safety is our priority. I've alerted the team "
            "and asked for immediate assistance, so please keep clear of anything "
            "that looks dangerous until someone arrives."
        )
    if "refund" in topic_set:
        sentences.append(
            "I understand your concern. I'm not able to approve refunds myself, "
            "so I've escalated this to the manager for review."
        )
    if "room_problem" in topic_set:
        sentences.append(
            f"I'm sorry about the problem{room_phrase}. I've reported it and asked "
            "our team to attend as soon as possible."
        )
    if "noise" in topic_set:
        sentences.append(
            "I'm sorry about the noise. I've alerted the team to look into it "
            "straight away."
        )
    if "late_arrival" in topic_set:
        sentences.append(
            "Thanks for letting us know about your late arrival — we'll keep your "
            "room reserved for you."
        )
    if "early_checkin" in topic_set:
        sentences.append(
            "Thanks for asking about an early check-in. We'll do our best to have "
            "your room ready — please come to reception when you arrive."
        )
    if "lost_property" in topic_set:
        sentences.append(
            "I've asked the team to check the room and our lost-property cupboard "
            "for you."
        )
    if "question" in topic_set:
        answer = _answer_question(text or "")
        if answer:
            sentences.append(answer)
        elif not sentences:
            sentences.append(
                "Thanks for your message. I've shared it with the front-desk team, "
                "who will be glad to help."
            )

    if not sentences:
        sentences.append(
            "Thanks for your message. I've shared it with the front-desk team, "
            "who will be glad to help."
        )

    # De-duplicate while preserving order.
    seen = set()
    unique = []
    for sentence in sentences:
        if sentence not in seen:
            seen.add(sentence)
            unique.append(sentence)
    return " ".join(unique) + " — Front Desk"


def _answer_question(text: str) -> str | None:
    low = text.lower()
    if re.search(r"wi.?fi|internet", low):
        return (
            "The Wi-Fi network and password are shown in your room folder; if "
            "they're missing, reception can give you the current details."
        )
    if "breakfast" in low:
        return (
            "Reception can confirm today's breakfast times and where it is served."
        )
    if "parking" in low:
        return "Reception can advise on the parking options available to you."
    if re.search(r"check.?out", low):
        return "Reception can confirm your exact checkout time and help with a late checkout if needed."
    if "pool" in low or "gym" in low:
        return "Reception can confirm the opening hours for that facility."
    if re.search(r"taxi|airport", low):
        return "Reception can arrange a taxi or airport transfer for you."
    if re.search(r"towel|pillow|blanket|toiletries|iron|hairdryer", low):
        return "I've passed your request to the housekeeping team."
    return None


def summarize_plan(plan: CommentPlan) -> str:
    if not plan.notes:
        return "-"
    return ", ".join(plan.notes)
