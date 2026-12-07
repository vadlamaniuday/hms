# Camera explanation — talking points

A 5–7 minute structure for the final run. Replace the bracketed parts with
what actually happened.

## 1. The one-sentence pitch

"I built a deterministic night manager for a 20-room hotel. It watches the
hotel's event stream, makes room, cleaning, repair and guest-message decisions,
and keeps its own state on disk so it can survive a restart. There is no LLM in
the loop: every decision is a rule I can explain and test."

## 2. How the loop works

- Every second it polls events; rooms every 8 s, bookings every 25 s, status
  every 10 s. That is ~1.2 requests/second against a 5 req/s limit.
- Events are the source of truth. The cursor is saved only after a batch is
  processed, so a crash replays rather than loses events.
- State is saved atomically after every action. On boot it reconciles `/rooms`
  and `/bookings` — if the API shows a room occupied by a booking we thought
  was unassigned, we adopt that room instead of assigning a second one.

## 3. Room assignment

- Only assign when `guest.arrived` arrives. Free + clean + not blocked.
- Hard rules: never smaller than booked, step-free on floor 1, follow explicit
  comments (family room, ground floor, party size).
- Soft score: exact type, high/low floor, quiet, view, lift proximity, extra
  bed; plus a reservation penalty so a family room is not wasted on a single
  guest when a family is arriving soon.
- If no room, waitlist with a 30-hotel-minute deadline. Cleaning is reprioritised
  for rooms that fit waiting guests. After 30 minutes the guest is recorded as
  gone and is not assigned later.

## 4. Cleaning and repairs

- Checkout → dirty with a timestamp. Two cleaners, 30 minutes each. Dispatch
  the two most urgent; priority is waiting guest → arrival within 2 hours →
  oldest dirty (closest to the 4-hour deadline).
- Never clean an occupied room; assigned rooms are excluded even if the room
  snapshot lags.
- One repair person, 45 minutes. Queue sorted by deadline. Physical message
  problems create a repair; cleanliness/linen complaints do not.

## 5. Messages

- Topics come from the API's exact vocabulary. Safety and refund → escalate
  true; everything else false.
- Reply immediately, retry with backoff, deadline 120 min (30 for safety).
- Refunds: "I'm not able to approve refunds myself; I've escalated this to the
  manager." Never promises money. Safety: loud alert, immediate reply, repair
  if physical.

## 6. The notice

- Parser extracts rooms/floors/types, deadline, block duration and category.
- Plan: block, move only with a reason, repair, deep clean, lift → step-free
  moves. Unknowns are surfaced, not guessed.
- [Describe the actual notice here: what it said, what the agent did, what I
  did manually if anything, and whether it met the deadline.]
- `NOTICE.md` and `alerts.log` are the handover artifacts.

## 7. What went wrong / what I changed

- [Practice bug or surprise. Example: a notice said "move to the ground floor"
  and the first parser treated floor 1 as affected; I fixed it so the
  destination is not blocked.]
- [Any live issue and the fix.]

## 8. Why deterministic (no LLM)

- The scoring cares about deadlines, room suitability and exact topic/escalate
  flags. Deterministic rules are faster, never hallucinate a refund promise,
  and can be tested offline against a simulator. The trade-off is templated
  prose, not correctness.
- If I had more time: an LLM fallback for unknown notices, but only behind a
  strict JSON schema and with the same "never promise money" guard.

## 9. Results

- [Assignments / moves]
- [Guests who left waiting]
- [Cleanings started/finished]
- [Repairs started/finished]
- [Messages replied/escalated]
- [Notice outcome]
- [Score and what I would improve]
