from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

from .rules import (
    extract_floors,
    extract_room_types,
    extract_rooms,
    infer_room_type,
    room_floor,
    room_key,
    room_type_rank,
)
from .timeutil import add_minutes, as_dt, iso, resolve_clock_time

# Categories an operations notice can fall into.
CATEGORY_PATTERNS = {
    "out_of_service": r"out of service|out-of-service|out of use|out of order|"
    r"do not (?:use|assign|sell|book)|blocked|closed for|unavailable|decommission",
    "water": r"flood|leak|leaking|burst pipe|pipe|plumbing|ceiling|sewage|"
    r"drain|hot water|water supply|water pressure|no water|shut ?off",
    "fire": r"\bfire\b|\bsmoke\b|burning|fire alarm|fire drill",
    "power": r"power cut|power outage|power failure|electric|electricity|"
    r"blackout|lights? (?:are )?out|no power",
    "hvac": r"heating|heater|air conditioning|air-conditioning|aircon|a/c|"
    r"hvac|boiler|radiator|no heat|too cold|temperature",
    "pest": r"pest|bed ?bug|cockroach|insect|mouse|mice|\brats?\b|ants?|"
    r"infestation|fumigat",
    "elevator": r"elevator|lift",
    "safety": r"danger|unsafe|hazard|injur|hurt|carbon monoxide|gas leak|"
    r"broken glass|structural|collapse|contaminat|asbestos",
    "noise": r"noise|construction|drilling|roadworks|building work|party",
    "staffing": r"cleaner|cleaners|housekeep|short.?staff|staff shortage|"
    r"staff are sick|absent|no staff",
    "vip": r"\bvip\b|inspector|inspection|audit|health check|mystery guest",
    "overbook": r"overbook|over-book|double booked|double-booked|"
    r"no rooms|fully booked|too many arrivals",
    "refund": r"refund|compensation|money back",
    "repair": r"repair|technician|engineer|maintenance visit|fix(?:ed)?",
    "prepare": r"rooms? .{0,60}(?:must|need|should|have) to be "
    r"(?:empty|clean|ready|available|prepared|inspected)|"
    r"must be empty|stay (?:that way|empty|clean)|"
    r"inspector|inspection|ready for (?:the )?(?:inspector|inspection)|"
    r"early check-?in|guest arrival|VIP arrival",
    "cleaning": r"deep clean|sanitis|sanitiz|biohazard|hazmat|contaminat|"
    r"vomit|spill|infection|norovirus|decontaminat|disinfect",
}

SEVERE_RE = re.compile(
    r"flood|burst|\bleak|fire|smoke|gas leak|carbon monoxide|uninhabitable|unusable|"
    r"cannot stay|can't stay|out of service|out of use|structural|collapse|"
    r"sewage|no power|power cut|power outage|no heating|no water|contaminat|"
    r"bed ?bug|infestation|unsafe|danger",
    re.I,
)
MOVE_RE = re.compile(
    r"\bmove\b|\bmoved\b|\brelocat|\btransfer\b|\bevacuat|rehous|"
    r"guests? (?:must|need|have|should) to (?:leave|move|be moved)|"
    r"need(?:s)? another room|need(?:s)? a new room|need(?:s)? to be moved|"
    r"must be moved|have to be moved|"
    r"cannot stay|can't stay|uninhabitable",
    re.I,
)
BLOCK_RE = re.compile(
    r"out of service|out of use|out of order|do not (?:use|assign|sell|book)|"
    r"block(?:ed)?|closed|unavailable|cannot be used|can't be used|"
    r"nobody can stay|no one can stay|nobody new can be sent|no new guests|"
    r"can't stay|cannot stay|not be sent|must not be (?:used|assigned)|"
    r"should not be (?:used|assigned)|no longer available",
    re.I,
)
REPAIR_RE = re.compile(
    r"\brepair|\bfix\b|maintenance|technician|engineer|send someone|"
    r"service visit|attend",
    re.I,
)
CLEAN_RE = re.compile(r"\bclean|housekeep|deep clean|sanitis|sanitiz", re.I)
RESTORE_RE = re.compile(
    r"back in service|re-?open(?:ed)?|available again|"
    r"(?:has been|have been|is now|are now|was|were) (?:fixed|repaired|resolved|cleared)|"
    r"restored|back online|no longer (?:out of service|unavailable|closed)|"
    r"cleared for use",
    re.I,
)
FUTURE_FIX_RE = re.compile(
    r"\b(?:until|once|when|after|before|by the time)\b[^.]{0,50}"
    r"\b(?:it\s+is\s+|it's\s+|has been\s+|is\s+)?(?:fixed|repaired|resolved|cleared)\b",
    re.I,
)
NO_ACTION_RE = re.compile(
    r"\btest\b|\bdrill\b|no action (?:required|needed)|for information only|"
    r"informational|training",
    re.I,
)
HOTEL_WIDE_RE = re.compile(
    r"\bwhole hotel\b|\bentire hotel\b|\bthe hotel\b|\bbuilding\b|"
    r"\ball rooms\b|\bevery room\b|\ball guests\b|\ball floors\b",
    re.I,
)


def _match_categories(text: str) -> list[str]:
    found = []
    for name, pattern in CATEGORY_PATTERNS.items():
        if re.search(pattern, text, re.I):
            found.append(name)
    return found


def _extract_deadline(text: str, now: datetime) -> tuple[datetime | None, str]:
    low = text.lower()

    if re.search(r"\bimmediately\b|\basap\b|\burgent\b|right away|straight away", low):
        return add_minutes(now, 15), "immediately (15 min safety buffer)"

    m = re.search(r"(?:within|in|inside|after)\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)", low)
    if m:
        amount = int(m.group(1))
        unit = m.group(2)
        minutes = amount * 60 if unit.startswith("h") else amount
        return add_minutes(now, minutes), f"{amount} {unit}"

    m = re.search(r"(?:by|before)\s+([0-9]{1,2}[:.][0-9]{2}\s*(?:am|pm)?|[0-9]{1,2}\s*(?:am|pm))", low)
    if m:
        resolved = resolve_clock_time(m.group(1), now)
        if resolved:
            return resolved, f"by {m.group(1).strip()}"
    if re.search(r"end of (?:the )?day|by tonight|before tonight", low):
        resolved = now.replace(hour=22, minute=0, second=0, microsecond=0)
        if resolved < now:
            resolved += timedelta(days=1)
        return resolved, "by end of day (22:00)"
    if re.search(r"\btomorrow\b", low):
        return now + timedelta(hours=24), "tomorrow"

    # No explicit deadline: give ourselves two hotel hours, and flag it.
    return add_minutes(now, 120), "no explicit deadline (default 2 h)"


def _extract_block_until(text: str, now: datetime) -> datetime | None:
    """How long a room should stay out of service.

    "by 15:00" is an action deadline, not a duration, so only "until 15:00"
    and "for 2 hours" extend a block.  Without either, a room taken out of
    service stays out until a later notice restores it.
    """
    low = text.lower()
    m = re.search(r"\buntil\s+([0-9]{1,2}[:.][0-9]{2}\s*(?:am|pm)?|[0-9]{1,2}\s*(?:am|pm))", low)
    if m:
        return resolve_clock_time(m.group(1), now)
    m = re.search(r"\bfor\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)", low)
    if m:
        amount = int(m.group(1))
        unit = m.group(2)
        return add_minutes(now, amount * 60 if unit.startswith("h") else amount)
    return None


def _extract_stay_minutes(text: str) -> int | None:
    """'stay that way for one hour' -> 60."""
    m = re.search(
        r"stay (?:that way|empty|clean|available|clear) for\s+"
        r"(one|two|three|four|\d+)\s*(hours?|hrs?|minutes?|mins?)",
        text,
        re.I,
    )
    if not m:
        return None
    words = {"one": 1, "two": 2, "three": 3, "four": 4}
    raw = m.group(1).lower()
    amount = words.get(raw, int(raw) if raw.isdigit() else None)
    if amount is None:
        return None
    unit = m.group(2).lower()
    return amount * 60 if unit.startswith("h") else amount


def _expand_affected(
    text: str,
    rooms: list[dict],
    categories: list[str],
) -> tuple[list[str], list[int], list[int], bool]:
    """Work out which rooms a notice refers to.

    Returns (room keys, floors, type ranks, hotel_wide).
    """
    all_keys = [room_key(r.get("room")) for r in rooms if room_key(r.get("room"))]
    explicit = extract_rooms(text)
    floors = extract_floors(text)
    type_ranks = extract_room_types(text)
    hotel_wide = bool(HOTEL_WIDE_RE.search(text))

    # "Room 304 on the third floor" names a floor as a descriptor, not a
    # floor-wide incident.  Only expand floors/types when the text clearly
    # talks about a whole floor or a category of rooms.
    if explicit:
        scope = (
            re.search(r"\b(?:all|every|entire|whole)\b", text, re.I)
            or re.search(r"\brooms? on\b", text, re.I)
            or re.search(r"\bfloor\b.*\brooms?\b", text, re.I)
        )
        if not scope:
            floors = []
            type_ranks = []

    suffixes = [int(n) for n in re.findall(r"ending (?:in|with) (\d)", text, re.I)]

    affected: list[str] = list(explicit)
    for key in all_keys:
        r = next((x for x in rooms if room_key(x.get("room")) == key), {})
        floor = room_floor(key, r.get("floor"))
        rank = r.get("type_rank") or (
            room_type_rank(r.get("type")) if r.get("type") else infer_room_type(key)
        )
        if suffixes and int(key) % 10 in suffixes and key not in affected:
            affected.append(key)
        if floors and floor in floors:
            if type_ranks and rank not in type_ranks:
                continue
            if key not in affected:
                affected.append(key)
        elif not floors and type_ranks and rank in type_ranks:
            if key not in affected:
                affected.append(key)
        elif not floors and not type_ranks and suffixes:
            continue

    if hotel_wide and not explicit and not floors and not type_ranks and not suffixes:
        affected = list(all_keys)

    # Deduplicate, preserve order.
    seen = set()
    out = []
    for key in affected:
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out, floors, type_ranks, hotel_wide


def parse_notice(text: str, now: datetime, rooms: list[dict]) -> dict:
    """Turn an English operations notice into an explicit action plan.

    The parser is deliberately conservative: it blocks rooms it believes are
    unusable, repairs what looks broken, and only moves guests when the notice
    says to move them (or the situation is clearly severe).
    """
    body = str(text or "")
    low = body.lower()
    categories = _match_categories(body)

    # "The lift is out of order" matches the out_of_service/repair patterns,
    # but it is a lift problem, not a room problem.  Strip those room-specific
    # categories unless a genuine room incident is also mentioned.
    elevator_problem = "elevator" in categories and re.search(
        r"(lift|elevator).{0,60}(out of order|out of service|broken|not working|"
        r"unavailable|repair|fix|technician|engineer|maintenance)",
        low,
    )
    other_physical = {
        "water",
        "fire",
        "power",
        "hvac",
        "pest",
        "safety",
    }
    if elevator_problem and not (set(categories) & other_physical):
        categories = [
            c for c in categories if c not in {"out_of_service", "repair"}
        ]
        if "elevator" not in categories:
            categories.append("elevator")

    affected, floors, type_ranks, hotel_wide = _expand_affected(body, rooms, categories)

    # "above that floor" / "above floor 3" refers to every higher floor, not
    # to the floor that was mentioned as the location of the problem.
    above = re.search(
        r"above\s+(?:that|this|the)\s+floor|above\s+floor\s*(\d)|"
        r"higher than\s+(?:that|this|the)\s+floor",
        body,
        re.I,
    )
    if above and above.group(1):
        ref = int(above.group(1))
    elif above:
        ref = max(floors) if floors else None
    else:
        ref = None
    if ref:
        floors = [f for f in range(ref + 1, 5)]
        affected = [
            room_key(r.get("room"))
            for r in rooms
            if room_floor(room_key(r.get("room")), r.get("floor")) in floors
        ]
        affected = [k for k in affected if k]
    deadline, deadline_text = _extract_deadline(body, now)
    block_until = _extract_block_until(body, now)
    stay_minutes = _extract_stay_minutes(body)
    if stay_minutes and deadline:
        block_until = add_minutes(deadline, stay_minutes)
    explicit_move = bool(MOVE_RE.search(body))
    explicit_block = bool(BLOCK_RE.search(body))
    explicit_repair = bool(REPAIR_RE.search(body))
    explicit_clean = bool(CLEAN_RE.search(body))
    restore = (
        bool(RESTORE_RE.search(body))
        and not FUTURE_FIX_RE.search(body)
        and not explicit_move
    )
    no_action = bool(NO_ACTION_RE.search(body))
    severe = bool(SEVERE_RE.search(body))

    physical = {
        "out_of_service",
        "water",
        "fire",
        "power",
        "hvac",
        "pest",
        "safety",
        "repair",
    }
    blocking_cats = physical | {"elevator"}
    blocking_cats.discard("elevator")

    block_rooms: list[str] = []
    move_rooms: list[str] = []
    repair_rooms: list[str] = []
    clean_rooms: list[str] = []
    manual_needed = False
    reasoning: list[str] = []

    if not categories and not restore and not no_action:
        manual_needed = True
        reasoning.append("unrecognised notice: manual review recommended")
    if affected and not categories and not restore and not no_action:
        reasoning.append("room mentioned but no known failure category")

    fault_words = bool(
        re.search(
            r"broken|leak|gas\b|fire|smoke|damaged|faulty|not working|repair|"
            r"flood|electrical|unsafe|danger|contaminat|pest|infest",
            low,
        )
    )
    if no_action:
        reasoning.append("notice says test/no action required")
    elif restore:
        reasoning.append("notice restores rooms to service; unblocking")
    else:
        if affected and (explicit_block or categories and set(categories) & blocking_cats):
            block_rooms = list(affected)
            reasoning.append("block affected rooms")
        if affected and (explicit_move or severe or "cleaning" in categories):
            move_rooms = list(affected)
            reasoning.append("move guests out of affected rooms")
        if affected and (
            explicit_repair
            or set(categories) & {"water", "hvac", "power", "pest", "repair"}
            or ("safety" in categories and fault_words)
        ):
            repair_rooms = list(affected)
            reasoning.append("send repair person")
        if "prepare" in categories and not fault_words and not explicit_repair:
            repair_rooms = []
        if "fire" in categories and not extract_rooms(body) and not explicit_repair:
            # A stuck fire door in the corridor is not a fault inside the rooms.
            repair_rooms = []
        if affected and (explicit_clean or "cleaning" in categories):
            clean_rooms = list(affected)
            reasoning.append("schedule cleaning")
        if affected and "prepare" in categories:
            clean_rooms = list(dict.fromkeys(clean_rooms + list(affected)))
            move_rooms = list(dict.fromkeys(move_rooms + list(affected)))
            block_rooms = list(dict.fromkeys(block_rooms + list(affected)))
            reasoning.append(
                "prepare rooms: move guests, clean, and hold until after the check"
            )
        if set(categories) & blocking_cats and not affected and not hotel_wide:
            manual_needed = True
            reasoning.append("problem category but no room identified")
        if "cleaning" in categories and not affected and not hotel_wide:
            manual_needed = True
            reasoning.append("cleaning notice but no room identified")
        if explicit_move and not affected:
            manual_needed = True
            reasoning.append("move requested but no room identified")

    step_free_move = "elevator" in categories and not no_action
    if step_free_move:
        reasoning.append("check step-free guests on upper floors")

    if "staffing" in categories:
        reasoning.append("staffing shortage: reduce cleaning expectations / prioritise")
    if "overbook" in categories:
        reasoning.append("overbooking: find rooms for displaced guests")
        manual_needed = True
    if "vip" in categories:
        reasoning.append("VIP/inspection: prioritise room readiness")
    if "refund" in categories:
        reasoning.append("refund/compensation: manager approval required")

    # A "fire drill" is a fire-category word but should not block rooms.
    if "fire" in categories and re.search(r"drill|test", low):
        block_rooms = []
        move_rooms = []
        repair_rooms = []
        clean_rooms = []
        reasoning.append("fire drill/test: no room action")

    # Lift problem: the ground floor in the text is usually the destination,
    # not the affected area.  Keep only explicitly mentioned upper-floor rooms
    # (e.g. "move guests from floors 3 and 4") and let the step-free rule do
    # the rest.
    if "elevator" in categories and not (set(categories) & physical):
        affected = [r for r in affected if room_floor(r) != 1]
        move_rooms = list(affected)
        block_rooms = []
        repair_rooms = []
        clean_rooms = []
        manual_needed = False
        reasoning.append("lift notice: move only step-free guests on upper floors")

    auto_unblock = bool(
        set(categories) & {"water", "hvac", "power", "pest", "repair"}
    ) and not ("out_of_service" in categories or "fire" in categories or "safety" in categories)
    if auto_unblock:
        reasoning.append("auto-unblock rooms when repair finishes")

    notice_id = hashlib.sha1(
        f"{text}|{iso(now)}".encode("utf-8", "ignore")
    ).hexdigest()[:12]

    return {
        "id": notice_id,
        "text": text,
        "received_at": iso(now),
        "deadline": iso(deadline),
        "deadline_text": deadline_text,
        "block_until": iso(block_until),
        "categories": categories,
        "rooms": affected,
        "floors": floors,
        "type_ranks": type_ranks,
        "hotel_wide": hotel_wide,
        "block_rooms": block_rooms,
        "move_rooms": move_rooms,
        "repair_rooms": repair_rooms,
        "clean_rooms": clean_rooms,
        "step_free_move": step_free_move,
        "restore_rooms": affected if restore else [],
        "auto_unblock": auto_unblock,
        "no_action": no_action,
        "manual_needed": manual_needed,
        "severity": "high" if (severe or "safety" in categories or "fire" in categories) else "normal",
        "reasoning": reasoning,
        "actions_complete": False,
    }


def notice_markdown(notice: dict, state: dict) -> str:
    """A human-readable handover file for the camera / manual intervention."""
    lines = [
        "# OPERATIONS NOTICE",
        "",
        f"**Received (hotel time):** {notice.get('received_at')}",
        f"**Deadline:** {notice.get('deadline')} ({notice.get('deadline_text')})",
        f"**Severity:** {notice.get('severity')}",
        f"**Categories:** {', '.join(notice.get('categories') or []) or '-'}",
        "",
        "## Notice text",
        "",
        f"> {notice.get('text')}",
        "",
        "## Plan",
        "",
    ]
    for line in notice.get("reasoning") or []:
        lines.append(f"- {line}")
    lines += [
        "",
        f"- Rooms affected: {', '.join(notice.get('rooms') or []) or '-'}",
        f"- Block: {', '.join(notice.get('block_rooms') or []) or '-'}",
        f"- Move guests: {', '.join(notice.get('move_rooms') or []) or '-'}",
        f"- Repair: {', '.join(notice.get('repair_rooms') or []) or '-'}",
        f"- Step-free moves: {notice.get('step_free_move')}",
        f"- Manual review needed: {notice.get('manual_needed')}",
        f"- Actions complete: {notice.get('actions_complete')}",
        "",
    ]
    if notice.get("actions_complete"):
        lines.append("**Status: handled.**")
    else:
        lines.append("**Status: STILL IN PROGRESS — check the agent log.**")
    lines += ["", "## Current room snapshot", "", "| Room | Type | Floor | Clean | Occupied | Blocked |", "|---|---|---|---|---|---|"]
    for key in sorted(state.get("rooms", {})):
        r = state["rooms"][key]
        blocked = bool(state.get("blocks", {}).get(key))
        lines.append(
            f"| {key} | {r.get('type', '')} | {r.get('floor', '')} | "
            f"{r.get('clean')} | {r.get('occupied_by') or ''} | {blocked} |"
        )
    lines.append("")
    return "\n".join(lines)


def active_blocks(state: dict, room: str) -> list[dict]:
    now = as_dt(state.get("_now")) if state.get("_now") else None
    records = state.get("blocks", {}).get(room_key(room), [])
    if not records:
        return []
    active = []
    for record in records:
        until = as_dt(record.get("until"))
        if until is not None and now is not None and until < now:
            continue
        active.append(record)
    return active


def is_blocked(state: dict, room: str) -> bool:
    return bool(active_blocks(state, room))


def add_block(
    state: dict,
    room: str,
    reason: str,
    source: str,
    until=None,
    auto_unblock: bool = False,
) -> None:
    key = room_key(room)
    if not key:
        return
    blocks = state.setdefault("blocks", {})
    records = blocks.setdefault(key, [])
    for record in records:
        if record.get("source") == source and record.get("reason") == reason:
            return
    records.append(
        {
            "reason": reason,
            "source": source,
            "until": iso(until) if until else None,
            "auto_unblock": bool(auto_unblock),
        }
    )


def remove_block(state: dict, room: str, source: str | None = None) -> None:
    key = room_key(room)
    records = state.get("blocks", {}).get(key)
    if not records:
        return
    if source is None:
        records.clear()
    else:
        state["blocks"][key] = [r for r in records if r.get("source") != source]
    if not state["blocks"].get(key):
        state["blocks"].pop(key, None)
