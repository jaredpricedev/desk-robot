"""SQLite-persisted alarms and clock-time reminders with room-to-room handoff."""

from __future__ import annotations

import asyncio
import datetime
import re
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

_CLOCK_RE = re.compile(
    r"\b(?:(?P<day>tomorrow)\s+)?(?:at\s+)?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>a\.?m\.?|p\.?m\.?)?\b",
    re.IGNORECASE,
)
_RELATIVE_RE = re.compile(
    r"\bin\s+(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>hours?|hrs?|hr|minutes?|mins?|min|seconds?|secs?|sec)\b",
    re.IGNORECASE,
)


def parse_clock_time(text: str, *, now: datetime.datetime | None = None) -> float | None:
    """Parse wall-clock or relative reminder times ('at 4:30 pm', '7 am', 'tomorrow at 8', 'in 20 minutes')."""
    base = now or datetime.datetime.now()
    low = (text or "").lower().strip()
    if not low:
        return None

    m_rel = _RELATIVE_RE.search(low)
    if m_rel:
        val = float(m_rel.group("num"))
        unit = m_rel.group("unit")
        if unit.startswith("h"):
            delta = datetime.timedelta(hours=val)
        elif unit.startswith("m"):
            delta = datetime.timedelta(minutes=val)
        else:
            delta = datetime.timedelta(seconds=val)
        return (base + delta).timestamp()

    if re.search(r"\bnoon\b", low):
        target = base.replace(hour=12, minute=0, second=0, microsecond=0)
        if "tomorrow" in low or target <= base:
            target += datetime.timedelta(days=1)
        return target.timestamp()

    if re.search(r"\bmidnight\b", low):
        target = base.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)
        return target.timestamp()

    for m in _CLOCK_RE.finditer(low):
        has_colon = m.group("minute") is not None
        has_ampm = m.group("ampm") is not None
        has_at = "at " in low[max(0, m.start() - 4) : m.start() + 3]
        if not (has_colon or has_ampm or has_at):
            continue
        hour = int(m.group("hour"))
        minute = int(m.group("minute") or 0)
        if minute > 59:
            continue
        ampm = (m.group("ampm") or "").replace(".", "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        if hour > 23:
            continue
        target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if m.group("day") == "tomorrow" or target <= base:
            target += datetime.timedelta(days=1)
        return target.timestamp()

    return None


class ReminderManager:
    """Thread-safe SQLite store and scheduler for alarms and clock-time reminders."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        on_fire: Callable[[dict[str, Any], str], Awaitable[None] | None] | None = None,
        active_room_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.on_fire = on_fire
        self.active_room_provider = active_room_provider
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'reminder',
                    fire_at REAL NOT NULL,
                    room_id TEXT NOT NULL DEFAULT 'default',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def add_reminder(
        self,
        title: str,
        fire_at: float,
        *,
        kind: str = "reminder",
        room_id: str = "default",
    ) -> dict[str, Any]:
        clean = " ".join((title or "").split()).strip() or ("Alarm" if kind == "alarm" else "Reminder")
        norm_kind = "alarm" if (kind or "").lower() == "alarm" else "reminder"
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders (title, kind, fire_at, room_id, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (clean, norm_kind, float(fire_at), room_id or "default", now),
            )
            self._conn.commit()
            rid = int(cur.lastrowid)
        return {
            "id": rid,
            "title": clean,
            "kind": norm_kind,
            "fire_at": float(fire_at),
            "fire_time_str": datetime.datetime.fromtimestamp(fire_at).strftime("%I:%M %p").lstrip("0"),
            "room_id": room_id or "default",
            "status": "pending",
            "created_at": now,
        }

    def list_pending(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE status = 'pending' ORDER BY fire_at ASC"
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["fire_time_str"] = datetime.datetime.fromtimestamp(d["fire_at"]).strftime("%I:%M %p").lstrip("0")
            out.append(d)
        return out

    def cancel_reminder(self, query: str = "", *, reminder_id: int | None = None) -> list[dict[str, Any]]:
        needle = " ".join((query or "").lower().split()).strip()
        cancelled: list[dict[str, Any]] = []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE status = 'pending' ORDER BY fire_at ASC"
            ).fetchall()
            for r in rows:
                if reminder_id is not None and int(r["id"]) != int(reminder_id):
                    continue
                if needle and needle not in r["title"].lower() and needle != r["kind"].lower():
                    continue
                self._conn.execute("UPDATE reminders SET status = 'cancelled' WHERE id = ?", (r["id"],))
                cancelled.append(dict(r))
            self._conn.commit()
        return cancelled

    async def check_due(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """Fire all pending reminders whose `fire_at <= now` in the user's current active room."""
        t = time.time() if now is None else float(now)
        due: list[dict[str, Any]] = []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE status = 'pending' AND fire_at <= ? ORDER BY fire_at ASC",
                (t,),
            ).fetchall()
            for r in rows:
                self._conn.execute("UPDATE reminders SET status = 'fired' WHERE id = ?", (r["id"],))
                d = dict(r)
                d["status"] = "fired"
                due.append(d)
            if due:
                self._conn.commit()

        for item in due:
            fire_room = (self.active_room_provider() if self.active_room_provider else None) or item["room_id"]
            item["fired_room"] = fire_room
            if self.on_fire is not None:
                maybe = self.on_fire(item, fire_room)
                if asyncio.iscoroutine(maybe):
                    await maybe
        return due

    def snapshot(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.list_pending()[:limit]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
