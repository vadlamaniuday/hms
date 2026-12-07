from __future__ import annotations

import argparse
import json
import sys

from hotel.api import ApiError, HotelAPI
from hotel.config import Config
from hotel.engine import HotelEngine
from hotel.state import Store, default_state


def _print_json(value, limit: int = 4000) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=False, default=str)
    if len(text) > limit:
        text = text[:limit] + "\n... (truncated)"
    print(text)


def check(cfg: Config) -> int:
    api = HotelAPI(
        cfg.base_url, cfg.api_key, rate_limit=cfg.rate_limit, timeout=cfg.timeout
    )
    print(f"API: {cfg.base_url}")
    try:
        status = api.status()
        print(f"hotel_time: {status.get('hotel_time')}  finished: {status.get('finished')}")
        rooms = api.rooms()
        bookings = api.bookings()
        events, nxt = api.events(0)
        print(f"rooms: {len(rooms)}   bookings: {len(bookings)}   events available: {len(events)}")
        if rooms:
            print("room sample:")
            _print_json(rooms[:3], 1200)
        if bookings:
            print("booking sample:")
            _print_json(bookings[:2], 1600)
        if events:
            print("event sample:")
            _print_json(events[:3], 2000)
        print(f"next event cursor: {nxt}")
    except ApiError as exc:
        if exc.status in (404, 409, 410):
            print(
                "Key accepted, but no hotel day is running right now.\n"
                "Start a practice or final day on your candidate page, then run\n"
                "  python3 main.py --reset\n"
                "The agent can also be started first: it will wait for the day."
            )
            return 0
        print(f"API error: {exc}", file=sys.stderr)
        return 1
    return 0


def show_state(cfg: Config) -> int:
    store = Store(cfg.state_file)
    state = store.load()
    stats = state.get("stats", {})
    print(f"state file: {cfg.state_file}")
    print(f"run started: {state.get('run_started')}  last hotel time: {state.get('last_hotel_time')}")
    print(f"cursor: {state.get('cursor')}  rooms: {len(state.get('rooms', {}))}  "
          f"bookings: {len(state.get('bookings', {}))}  messages: {len(state.get('messages', {}))}")
    print(f"stats: {json.dumps(stats, indent=2)}")
    open_notices = [n for n in state.get("notices", {}).values() if not n.get("actions_complete")]
    for notice in open_notices:
        print(f"OPEN NOTICE {notice.get('id')}: {notice.get('text')}")
    waiting = state.get("waitlist", {})
    if waiting:
        print(f"waiting guests: {len(waiting)}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the Azzurro hotel autonomously through the candidate API."
    )
    parser.add_argument("--reset", action="store_true", help="archive old state and start a fresh day")
    parser.add_argument("--check", action="store_true", help="verify credentials and inspect API shapes")
    parser.add_argument("--summary", action="store_true", help="print the persisted state summary")
    parser.add_argument("--dry-run", action="store_true", help="read the API but do not POST actions")
    parser.add_argument("--max-ticks", type=int, default=None, help="stop after N polling ticks (testing)")
    parser.add_argument("--once", action="store_true", help="run a single tick and exit")
    args = parser.parse_args(argv)

    cfg = Config.from_env()
    if args.dry_run:
        cfg.dry_run = True

    if args.summary:
        return show_state(cfg)

    if not cfg.api_key:
        print(
            "Missing HOTEL_API_KEY.\n\n"
            "Create a .env file in this directory with:\n"
            "  HOTEL_API_KEY=your_key_here\n\n"
            "or export it in the shell. The key is the bearer token from your\n"
            "Azzurro candidate page.",
            file=sys.stderr,
        )
        return 2

    if args.check:
        return check(cfg)

    if args.reset:
        Store(cfg.state_file).reset()
        print(f"Archived old state; a fresh day will start in {cfg.state_file}")

    engine = HotelEngine(
        HotelAPI(
            cfg.base_url,
            cfg.api_key,
            rate_limit=cfg.rate_limit,
            timeout=cfg.timeout,
            dry_run=cfg.dry_run,
        ),
        cfg,
    )
    if args.once:
        engine.boot()
        engine.tick()
        engine._save()
        engine.summary()
        return 0
    try:
        engine.run(max_ticks=args.max_ticks)
    except ApiError as exc:
        print(f"Fatal API error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
