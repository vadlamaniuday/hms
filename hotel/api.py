from __future__ import annotations

import random
import time
from typing import Any

import requests

from .timeutil import as_dt


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str, body: Any = None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.body = body


class RateLimiter:
    """Token-bucket-ish limiter with a strict minimum gap between calls."""

    def __init__(self, rate_per_second: float):
        self.min_interval = 1.0 / max(rate_per_second, 0.1)
        self._next_at = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        if now < self._next_at:
            time.sleep(self._next_at - now)
            now = time.monotonic()
        self._next_at = max(now, self._next_at) + self.min_interval


class HotelAPI:
    """Thin, defensive client for the Azzurro hotel API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        rate_limit: float = 3.0,
        timeout: float = 20.0,
        dry_run: bool = False,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.dry_run = dry_run
        self.limiter = RateLimiter(rate_limit)
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "azzurro-hotel-agent/1.0",
            }
        )
        self.last_hotel_time = None
        self.request_count = 0

    # ------------------------------------------------------------------ core
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        retries: int = 4,
    ):
        url = f"{self.base_url}/{path.lstrip('/')}"
        last_error: Exception | None = None

        for attempt in range(retries + 1):
            self.limiter.wait()
            try:
                resp = self.session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    timeout=self.timeout,
                )
                self.request_count += 1
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= retries:
                    raise ApiError(0, f"network error: {exc}") from exc
                time.sleep(min(0.5 * (2**attempt) + random.random() * 0.2, 8.0))
                continue

            body: Any = None
            try:
                body = resp.json()
            except ValueError:
                body = resp.text[:1000]

            if isinstance(body, dict) and body.get("hotel_time"):
                self.last_hotel_time = body.get("hotel_time")

            if 200 <= resp.status_code < 300:
                # Some old endpoints return HTTP 200 with an error envelope.
                if isinstance(body, dict):
                    error = body.get("error")
                    if (
                        error
                        and body.get("ok") is not True
                        and body.get("success") is not True
                    ):
                        raise ApiError(resp.status_code, str(error), body)
                return body

            if resp.status_code in (400, 401, 403, 404, 409, 422):
                # Client errors are not retried: retrying a rejected action
                # just wastes the fragile API's capacity.
                message = body.get("error") if isinstance(body, dict) else str(body)
                raise ApiError(resp.status_code, str(message or resp.reason), body)

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                last_error = ApiError(resp.status_code, str(resp.reason), body)
                if attempt >= retries:
                    raise last_error
                retry_after = resp.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else 0.6 * (2**attempt)
                except ValueError:
                    delay = 0.6 * (2**attempt)
                time.sleep(min(delay + random.random() * 0.25, 12.0))
                continue

            message = body.get("error") if isinstance(body, dict) else str(body)
            raise ApiError(resp.status_code, str(message or resp.reason), body)

        raise ApiError(0, f"request failed: {last_error}")

    # -------------------------------------------------------------- endpoints
    def status(self) -> dict:
        return self._request("GET", "/status") or {}

    def rooms(self) -> list:
        data = self._request("GET", "/rooms")
        if isinstance(data, dict):
            for key in ("rooms", "data", "result"):
                if isinstance(data.get(key), list):
                    return data[key]
            return [data]
        return data or []

    def bookings(self) -> list:
        data = self._request("GET", "/bookings")
        if isinstance(data, dict):
            for key in ("bookings", "data", "result"):
                if isinstance(data.get(key), list):
                    return data[key]
            return [data]
        return data or []

    def events(self, after) -> tuple[list, Any]:
        data = self._request("GET", "/events", params={"after": after if after is not None else 0})
        if isinstance(data, list):
            events = data
            next_after = events[-1].get("event_id") if events else after
            return events, next_after
        if not isinstance(data, dict):
            return [], after

        events = None
        for key in ("events", "data", "result"):
            if isinstance(data.get(key), list):
                events = data[key]
                break
        if events is None:
            events = []

        next_after = after
        for key in ("after", "next", "next_after", "cursor", "last_event_id"):
            value = data.get(key)
            if value is not None:
                next_after = value
                break
        if next_after == after and events:
            next_after = events[-1].get("event_id", after)
        return events, next_after

    def assign(self, booking_id, room):
        if self.dry_run:
            return {"ok": True, "dry_run": True}
        return self._request(
            "POST",
            "/assign",
            json_body={"booking_id": _id_send(booking_id), "room": _room_send(room)},
            retries=2,
        )

    def clean(self, room):
        if self.dry_run:
            return {"ok": True, "dry_run": True}
        return self._request(
            "POST", "/clean", json_body={"room": _room_send(room)}, retries=2
        )

    def repair(self, room):
        if self.dry_run:
            return {"ok": True, "dry_run": True}
        return self._request(
            "POST", "/repair", json_body={"room": _room_send(room)}, retries=2
        )

    def reply(self, message_id, text, topics, escalate):
        if self.dry_run:
            return {"ok": True, "dry_run": True}
        return self._request(
            "POST",
            "/reply",
            json_body={
                "message_id": _id_send(message_id),
                "text": text,
                "topics": topics,
                "escalate": bool(escalate),
            },
            retries=1,
        )


def _room_send(room):
    """Send numeric rooms as numbers; leave unusual identifiers alone."""
    if isinstance(room, bool):
        return room
    if isinstance(room, int):
        return room
    s = str(room).strip()
    if s.isdigit():
        return int(s)
    return room


def _id_send(value):
    """Preserve an ID's type: numeric strings become numbers, UUIDs stay text."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    s = str(value).strip()
    if s.isdigit() and not (len(s) > 1 and s.startswith("0")):
        return int(s)
    return value
