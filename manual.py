from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from hotel.api import ApiError, HotelAPI
from hotel.config import Config
from hotel.state import Store


def _load_control(path: Path) -> dict:
    if not path.exists():
        return {"commands": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"commands": []}
    if isinstance(data, list):
        return {"commands": data}
    if not isinstance(data, dict):
        return {"commands": []}
    data.setdefault("commands", [])
    return data


def queue_command(cfg: Config, command: dict) -> None:
    path = Path(cfg.control_file)
    data = _load_control(path)
    command = dict(command)
    command.setdefault("id", uuid.uuid4().hex[:12])
    command.setdefault("created_at", time.time())
    data["commands"].append(command)
    payload = json.dumps(data, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print(f"queued command {command['id']}: {json.dumps(command, ensure_ascii=False)}")
    print("The running agent will apply it within one polling cycle.")
    print("With --direct, the action is sent to the API immediately instead.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Manual control / inspection for the Azzurro hotel agent. "
        "Actions are queued to control.json so the running agent stays consistent."
    )
    parser.add_argument("--direct", action="store_true", help="call the API immediately instead of queueing")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="GET /status")
    sub.add_parser("rooms", help="GET /rooms")
    sub.add_parser("bookings", help="GET /bookings")
    sub.add_parser("state", help="print local state summary")

    p = sub.add_parser("events", help="GET /events")
    p.add_argument("--after", default="0")

    p = sub.add_parser("assign", help="assign a booking to a room")
    p.add_argument("booking_id")
    p.add_argument("room")
    p.add_argument("--reason", default="manual assignment")

    p = sub.add_parser("move", help="move a booking to another suitable room")
    p.add_argument("booking_id")
    p.add_argument("--reason", default="manual move")
    p.add_argument("--exclude", nargs="*", default=[])

    p = sub.add_parser("clean", help="dispatch a cleaner")
    p.add_argument("room")

    p = sub.add_parser("repair", help="dispatch the repair person")
    p.add_argument("room")
    p.add_argument("--reason", default="manual repair")

    p = sub.add_parser("reply", help="reply to a guest message")
    p.add_argument("message_id")
    p.add_argument("text")
    p.add_argument("--topics", default="question", help="comma-separated topic list")
    p.add_argument("--escalate", action="store_true")

    p = sub.add_parser("block", help="block a room from new assignments")
    p.add_argument("room")
    p.add_argument("--reason", default="manual block")

    p = sub.add_parser("unblock", help="unblock a room")
    p.add_argument("room")
    p.add_argument("--source", default=None)

    p = sub.add_parser("notice", help="feed a plain-English notice to the agent")
    p.add_argument("text")

    p = sub.add_parser("notice-done", help="mark an open notice as handled manually")
    p.add_argument("notice_id")

    p = sub.add_parser(
        "notice-replan", help="re-parse a notice with the current rules and act again"
    )
    p.add_argument("notice_id")

    sub.add_parser("stop", help="ask the agent to stop cleanly")
    sub.add_parser("ping", help="check that the agent is reading control.json")

    args = parser.parse_args(argv)
    cfg = Config.from_env()
    if not cfg.api_key:
        print("Missing HOTEL_API_KEY (put it in .env).")
        return 2
    api = HotelAPI(cfg.base_url, cfg.api_key, rate_limit=cfg.rate_limit, timeout=cfg.timeout)

    if args.command == "status":
        _print(api.status())
    elif args.command == "rooms":
        _print(api.rooms())
    elif args.command == "bookings":
        _print(api.bookings())
    elif args.command == "events":
        events, nxt = api.events(args.after)
        print(f"next cursor: {nxt}")
        _print(events)
    elif args.command == "state":
        state = Store(cfg.state_file).load()
        print(
            json.dumps(
                {
                    "run_started": state.get("run_started"),
                    "last_hotel_time": state.get("last_hotel_time"),
                    "cursor": state.get("cursor"),
                    "stats": state.get("stats"),
                    "waitlist": state.get("waitlist"),
                    "cleaning": state.get("cleaning"),
                    "repairs": state.get("repairs"),
                    "blocks": state.get("blocks"),
                    "notices": state.get("notices"),
                },
                indent=2,
                default=str,
            )
        )
    elif args.command in {"assign", "move", "clean", "repair", "reply", "block", "unblock", "notice", "notice-done", "notice-replan", "stop", "ping"}:
        if args.command == "assign":
            command = {
                "op": "assign",
                "booking_id": args.booking_id,
                "room": args.room,
                "reason": args.reason,
            }
        elif args.command == "move":
            command = {
                "op": "move",
                "booking_id": args.booking_id,
                "reason": args.reason,
                "exclude": args.exclude,
            }
        elif args.command == "clean":
            command = {"op": "clean", "room": args.room}
        elif args.command == "repair":
            command = {"op": "repair", "room": args.room, "reason": args.reason}
        elif args.command == "reply":
            command = {
                "op": "reply",
                "message_id": args.message_id,
                "text": args.text,
                "topics": [t.strip() for t in args.topics.split(",") if t.strip()],
                "escalate": bool(args.escalate),
            }
        elif args.command == "block":
            command = {"op": "block", "room": args.room, "reason": args.reason}
        elif args.command == "unblock":
            command = {"op": "unblock", "room": args.room, "source": args.source}
        elif args.command == "notice":
            command = {"op": "notice", "text": args.text}
        elif args.command == "notice-done":
            command = {"op": "notice_done", "notice_id": args.notice_id}
        elif args.command == "notice-replan":
            command = {"op": "replan_notice", "notice_id": args.notice_id}
        elif args.command == "stop":
            command = {"op": "stop"}
        else:
            command = {"op": "ping"}

        if args.direct:
            _direct(api, command)
        else:
            queue_command(cfg, command)
    else:
        parser.print_help()
        return 2
    return 0


def _direct(api: HotelAPI, command: dict) -> None:
    op = command["op"]
    try:
        if op == "assign":
            _print(api.assign(command["booking_id"], command["room"]))
        elif op == "clean":
            _print(api.clean(command["room"]))
        elif op == "repair":
            _print(api.repair(command["room"]))
        elif op == "reply":
            _print(
                api.reply(
                    command["message_id"],
                    command["text"],
                    command.get("topics") or ["question"],
                    bool(command.get("escalate")),
                )
            )
        else:
            print(f"--direct is not supported for {op}; queue it instead.")
    except ApiError as exc:
        print(f"API error: {exc}")


def _print(value) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    raise SystemExit(main())
