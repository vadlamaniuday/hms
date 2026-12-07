from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
CYAN = "\033[36m"
MAGENTA = "\033[35m"

COLORS = {
    "INFO": DIM,
    "ACTION": GREEN,
    "EVENT": CYAN,
    "WARN": YELLOW,
    "ALERT": RED + BOLD,
    "ERROR": RED,
    "NOTICE": MAGENTA + BOLD,
}


class Logger:
    def __init__(self, log_file: str, jsonl_file: str, alert_file: str):
        self.log_path = Path(log_file)
        self.jsonl_path = Path(jsonl_file)
        self.alert_path = Path(alert_file)
        for path in (self.log_path, self.jsonl_path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.use_color = sys.stdout.isatty()

    def _emit(self, level: str, message: str, hotel_time=None, **fields) -> None:
        now = datetime.now(timezone.utc).strftime("%H:%M:%S")
        hotel = f" [{hotel_time}]" if hotel_time else ""
        prefix = f"{now}{hotel} {level:<6}"
        line = f"{prefix} {message}"
        if fields:
            extras = " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)
            if extras:
                line += f"  ({extras})"
        color = COLORS.get(level, "")
        if self.use_color and color:
            print(color + line + RESET, flush=True)
        else:
            print(line, flush=True)
        try:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        try:
            record = {
                "real_time": datetime.now(timezone.utc).isoformat(),
                "hotel_time": str(hotel_time) if hotel_time else None,
                "level": level,
                "message": message,
            }
            record.update({k: v for k, v in fields.items() if v is not None})
            with self.jsonl_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def info(self, message: str, **fields) -> None:
        self._emit("INFO", message, **fields)

    def action(self, message: str, **fields) -> None:
        self._emit("ACTION", message, **fields)

    def event(self, message: str, **fields) -> None:
        self._emit("EVENT", message, **fields)

    def warn(self, message: str, **fields) -> None:
        self._emit("WARN", message, **fields)

    def error(self, message: str, **fields) -> None:
        self._emit("ERROR", message, **fields)

    def alert(self, message: str, **fields) -> None:
        if self.use_color:
            sys.stdout.write("\a")
            sys.stdout.flush()
        self._emit("ALERT", message, **fields)
        try:
            with self.alert_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    f"{datetime.now(timezone.utc).isoformat()} {message} {fields}\n"
                )
        except OSError:
            pass

    def banner(self, lines: list[str], color: str = RED) -> None:
        if self.use_color:
            sys.stdout.write("\a")
            sys.stdout.flush()
        width = max((len(line) for line in lines), default=0) + 4
        bar = "!" * min(width, 100)
        print()
        print((color + BOLD if self.use_color else "") + bar + (RESET if self.use_color else ""))
        for line in lines:
            text = f"  {line}"
            print((color + BOLD if self.use_color else "") + text + (RESET if self.use_color else ""))
        print((color + BOLD if self.use_color else "") + bar + (RESET if self.use_color else ""))
        print(flush=True)
        try:
            with self.alert_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    f"\n=== {datetime.now(timezone.utc).isoformat()} ===\n"
                    + "\n".join(lines)
                    + "\n"
                )
        except OSError:
            pass
