# Azzurro Hotel — autonomous night manager

A deterministic Python program that runs the 20-room Azzurro hotel through the
candidate API. It assigns rooms, cleans, repairs, answers guests and handles
operational notices. No LLM is used at runtime; every decision is explainable,
testable and restart-safe.

The agent is built around one principle: **the hotel must keep running even if
the program, the network or the API misbehaves.** State is persisted on every
action, the event cursor advances only after a batch is processed, and every
API write is idempotent or guarded against duplicates.

---

## Quick start

```bash
python3 -m pip install -r requirements.txt
cp .env.example .env          # put your candidate key in HOTEL_API_KEY

python3 main.py --check       # verify the key and inspect live data shapes
python3 main.py --reset       # start a fresh hotel day
```

`--reset` archives the previous `state.json` to `state.json.bak` and starts a
clean day. It is safe to run before every practice/final attempt.

For the final run:

```bash
./start.sh final             # runs detached; safe for a 60-minute day
tail -f hotel.log            # watch it
python3 manual.py stop       # stop early if needed
```

`start.sh` uses `setsid`, so the agent survives the shell that started it and
cannot be killed by a tool/terminal timeout. `run_final.sh` / `run_practice.sh`
run it in the foreground if you prefer.

Run it in a terminal that stays visible: notices print a large magenta banner,
safety messages print a red alert, and every action is logged.

---

## What the agent does

Every ~1 second (well below the 5 req/s limit):

1. Polls `/status` (every 10 s), `/events`, `/rooms` (every 8 s) and
   `/bookings` (every 25 s). The event cursor is persisted.
2. Applies any manual commands from `control.json`.
3. Processes events in order:
   - `booking.created` / `booking.changed` / `booking.cancelled`
   - `guest.arrived` → assign a room immediately
   - `guest.checked_out` → mark the room dirty and start cleaning
   - `message.received` → classify, reply, dispatch repair if physical
   - `cleaning.finished` / `repair.finished`
   - `notice` → parse into an action plan and execute it
4. Reconciles `/rooms` and `/bookings` with local state (this recovers
   assignments after a crash).
5. Plans in this order: notices → arrivals → cleaning → repairs → reply retries
   → deadline checks.

### Room choice

Hard requirements (never relaxed):

- room type rank ≥ booked type rank (single < double < family), so a guest
  may be upgraded but never downgraded;
- `step_free` guests and accessibility comments only on floor 1;
- room is free, clean, not blocked and no cleaner is inside;
- explicit comment requirements such as "family room", "double/twin",
  "ground floor", or "2 adults and 2 children".

Soft preferences (scored, relaxed if the hotel is full):

- exact room type first, upgrades second;
- high/low floor, quiet, view, near/away from the lift;
- extra bed / cot / children → prefer a larger room;
- keep scarce family rooms and floor-1 rooms for guests who need them
  (a reservation penalty protects future step-free and family arrivals).

"Near the lift" is assumed to mean rooms ending in 1 (closest to the lift
core); "quiet" prefers higher floors and rooms not ending in 1. This is the
only layout assumption in the program and is isolated in `hotel/rules.py`.

### Waiting guests

A guest is only assigned when the `guest.arrived` event arrives. If no
suitable room is available, they are put on a waitlist with a deadline of
**arrival + 30 hotel minutes**. Cleaning is immediately prioritised for rooms
that would fit a waiting guest. If the deadline passes, the guest is recorded
as having left and is never assigned later.

### Cleaning

- Every checkout marks the room dirty with a `dirty_since` timestamp.
- Two cleaners maximum, 30 hotel minutes each. The scheduler dispatches the
  two most urgent cleanable rooms; the freshest dirty room is last.
- Priority: a room that would house a waiting guest (+10000) or an arrival in
  the next 2 hotel hours (+1200), then oldest dirty room (closest to the 4-hour
  deadline). Notice deep-cleans get +5000.
- Occupied rooms are never sent to a cleaner. Assigned rooms are excluded even
  if the room snapshot has not caught up.
- `cleaning.finished` marks the room clean; a stale job is released after
  `30 + 30` hotel minutes so a lost event cannot jam the cleaner pool.

### Repairs and guest messages

Messages are classified into the API's exact topic vocabulary:

`safety`, `refund`, `room_problem`, `noise`, `late_arrival`, `early_checkin`,
`lost_property`, `question`.

- A message is replied to immediately, then retried with backoff if the API
  fails. The stored deadline is 120 hotel minutes, or **30** for safety.
- `escalate=true` only for `safety` and `refund`; everything else is false.
- Refund replies always say the request has been escalated to the manager and
  that the agent cannot approve refunds. The program never promises money.
- Physical problems (`broken`, `leaking`, `no hot water`, `wifi not working`,
  etc.) create a repair request. Cleanliness/linen complaints are treated as
  housekeeping, not repair.
- The repair queue is sorted by deadline; one repair person, 45 hotel minutes
  per job. A dispatched repair is not re-queued after it finishes.

### Notices

The parser in `hotel/notices.py` extracts:

- affected **rooms**, **floors**, room **types** and hotel-wide phrases;
- the **deadline** ("immediately", "within 2 hours", "by 15:00", "end of day");
- how long a room stays blocked ("until 18:00", "for 2 hours");
- categories: out of service, water, fire, power, HVAC, pest, lift, safety,
  noise, staffing, VIP/inspection, overbooking, refund, repair, deep clean.

It then produces a conservative action plan:

- block affected rooms from new arrivals;
- move guests only when the notice says to move them, the situation is severe,
  or the room needs a deep clean;
- send the repair person for physical categories;
- deep-clean rooms, moving the guest first if needed;
- for a lift failure, move step-free guests on upper floors to floor 1;
- never block floor 1 just because the text says "move them to the ground
  floor" (that is a destination, not an affected area).

A notice prints a loud banner and writes `NOTICE.md` (plan + room snapshot).
Unknown notices are marked `MANUAL REVIEW RECOMMENDED` and stay open until
the deadline so they cannot be silently missed.

---

## Manual intervention

`manual.py` reads and writes the same files the agent uses. Writes are queued
to `control.json`, so the running agent applies them within one poll and keeps
its local state consistent.

```bash
python3 manual.py status
python3 manual.py rooms
python3 manual.py bookings
python3 manual.py state
python3 manual.py events --after 0

python3 manual.py assign BOOKING_ID 304
python3 manual.py move BOOKING_ID
python3 manual.py clean 203
python3 manual.py repair 203 --reason "ceiling leak"
python3 manual.py reply MESSAGE_ID "Text" --topics room_problem --escalate
python3 manual.py block 203 --reason "manual out of service"
python3 manual.py unblock 203
python3 manual.py notice "Room 203 is flooded. Move the guest by 15:00."
python3 manual.py notice-done NOTICE_ID
python3 manual.py stop
```

If you need to act even when the agent is not running, `manual.py --direct`
sends the call immediately (state will catch up on the next boot).

---

## Tests

```bash
python3 -m unittest tests.test_rules -v   # rules, comments, notices
python3 sim/run_sim.py                    # full simulated day, 8 arrivals, 8 messages, notice
python3 sim/run_more.py                   # waitlist, cleaning stress, lift/repair/deep-clean notices
```

The simulator (`sim/simulator.py`) is an in-memory clone of the API: it
advances the hotel clock, emits events, enforces two cleaners and one repairer,
rejects cleaning an occupied room and models the 30-minute waiting rule. The
test suite asserts, among other things, that:

- no guest waits more than 30 minutes if a suitable room can be freed;
- nobody is downgraded or put on the wrong floor;
- no cleaner is sent into an occupied room;
- every reply is within its deadline and never promises a refund;
- the burst-pipe notice blocks, moves and repairs the right room;
- the lift notice moves only step-free guests;
- repair-only and deep-clean notices do the right thing.

---

## Files

```
main.py                  CLI entry point
manual.py                read-only inspection + queued manual commands
hotel/api.py             HTTP client, rate limiter, retries, cursor parsing
hotel/engine.py          event loop, state machine, schedulers
hotel/rules.py           room suitability, comments, message topics, replies
hotel/notices.py         notice parser + action plan
hotel/state.py           atomic JSON persistence
hotel/timeutil.py        tolerant date parsing + hotel clock
hotel/logging_utils.py   human log, JSONL log, alerts, banners
sim/                     API simulator and scenario tests
tests/                   unit tests
```

Runtime files (git-ignored): `state.json`, `hotel.log`, `hotel-events.jsonl`,
`alerts.log`, `NOTICE.md`, `control.json`, `.env`.

---

## Assumptions and trade-offs

- **No LLM.** The decision layer is deterministic, so it is fast, cheap,
  auditable and works offline. Message drafting uses templates; the trade-off
  is less fluent prose, not less correct behaviour.
- **Assign on arrival, not ahead of time.** A pre-assigned room can be held
  hostage by a no-show and there is no documented "unassign" endpoint. Cleaning
  is planned ahead instead, based on imminent arrivals.
- **Room type fallback.** If `/rooms` omits `type`, the last digit is used
  (1/2 single, 3/4 double, 5 family), matching the brief.
- **Blocked rooms are not cleaned.** If a room is taken out of service, the
  cleaner is not wasted on it; it is cleaned after a repair restores it.
- **Notice unknowns are surfaced, not guessed.** The program takes the safe
  actions it can prove (block, move, repair, clean, alert). Anything else is
  marked for manual review and remains visible until the deadline.
- **Rates are conservative.** ~1.2 requests/second against a 5 req/s limit,
  with exponential backoff on 429/5xx and no retry on 4xx.

---

## Day-of runbook

1. `python3 main.py --check` — credentials and shapes.
2. Start the practice/final day on the candidate page.
3. `python3 main.py --reset` and leave it running.
4. Watch the heartbeat, actions and any magenta NOTICE banner.
5. On a notice: read `NOTICE.md`; the agent has already blocked/moved/repaired
   if the plan was clear. Use `manual.py` if it needs a human decision.
6. At the end, the agent prints a summary and stops when `/status` says the
   day is finished.
