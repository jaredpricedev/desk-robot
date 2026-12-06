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


_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_DAY_RE = re.compile(r"\b(?P<day>" + "|".join(_DAYS) + r")(?P<plural>s)?\b", re.IGNORECASE)
# Spoken repeats, to take out of a reminder's title ("take out the trash every Tuesday at 7 pm")
REPEAT_WORDS_RE = re.compile(
    r"\b(?:every\s*day|daily|each\s+day|every\s+(?:morning|evening|night)|(?:every|on)\s+weekdays?|weekdays|"
    r"(?:every|on)\s+(?:the\s+)?weekends?|weekends|(?:every|on)\s+(?:(?:" + "|".join(_DAYS) + r")s?(?:\s*,?\s*(?:and\s+)?)?)+|"
    r"(?:" + "|".join(_DAYS) + r")s)\b",
    re.IGNORECASE,
)


def parse_repeat(text: str) -> str:
    """How an alarm repeats: "daily", "weekdays", "weekends", "0,3" (Monday and Thursday), or "" for once."""
    low = (text or "").lower()
    if re.search(r"\b(?:every\s*day|daily|each\s+day|every\s+(?:morning|evening|night))\b", low):
        return "daily"
    if re.search(r"\b(?:every\s+weekday|weekdays)\b", low):
        return "weekdays"
    if re.search(r"\b(?:every\s+(?:the\s+)?weekend|weekends)\b", low):
        return "weekends"
    named = list(_DAY_RE.finditer(low))
    if named and ("every" in low or any(m.group("plural") for m in named)):
        return ",".join(str(i) for i in sorted({_DAYS.index(m.group("day")) for m in named}))
    return ""


def one_off_day(text: str) -> int | None:
    """A weekday named for a one-time alarm ("Saturday at 9"), 0 = Monday; None if none, or it repeats."""
    if parse_repeat(text):
        return None
    m = _DAY_RE.search(text or "")
    return _DAYS.index(m.group("day").lower()) if m else None


def repeat_days(repeat: str) -> set[int]:
    if repeat == "daily":
        return set(range(7))
    if repeat == "weekdays":
        return set(range(5))
    if repeat == "weekends":
        return {5, 6}
    return {int(x) for x in repeat.split(",") if x.strip().isdigit() and 0 <= int(x) <= 6}


def describe_repeat(repeat: str) -> str:
    """"every weekday", "every Monday and Thursday", ""."""
    if not repeat:
        return ""
    if repeat in ("daily", "weekdays"):
        return {"daily": "every day", "weekdays": "every weekday"}[repeat]
    if repeat == "weekends":
        return "on weekends"
    names = [_DAYS[i].capitalize() for i in sorted(repeat_days(repeat))]
    return "every " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])


def next_on_days(t: float, days: set[int], *, after: float | None = None) -> float:
    """The first time at t's clock time, on or after t's date, on one of `days`, and later than `after`."""
    dt = datetime.datetime.fromtimestamp(t)
    for _ in range(15):
        if dt.weekday() in days and (after is None or dt.timestamp() > after):
            return dt.timestamp()
        dt += datetime.timedelta(days=1)   # (wall-clock days: the same time across a DST change)
    return dt.timestamp()


def when_words(fire_at: float, repeat: str = "", *, now: float | None = None) -> str:
    """"7:00 AM every weekday", "7:00 AM" (today), "tomorrow at 7:00 AM", "Saturday at 9:00 AM"."""
    at = datetime.datetime.fromtimestamp(fire_at)
    clock = at.strftime("%I:%M %p").lstrip("0")
    if repeat:
        return f"{clock} {describe_repeat(repeat)}"
    days = (at.date() - datetime.datetime.fromtimestamp(now if now is not None else time.time()).date()).days
    if days <= 0:
        return clock
    return f"tomorrow at {clock}" if days == 1 else f"{at.strftime('%A')} at {clock}"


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


def parse_when(text: str) -> float | None:
    """The clock time in `text`, on the day it names if it names one ("Saturday at 9"), else the next one."""
    fire_at = parse_clock_time(text)
    day = one_off_day(text)
    if fire_at is None or day is None:
        return fire_at
    at = datetime.datetime.fromtimestamp(fire_at)
    now = datetime.datetime.now()
    at = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    at += datetime.timedelta(days=(day - at.weekday()) % 7)
    if at <= now:
        at += datetime.timedelta(days=7)
    return at.timestamp()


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
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(reminders)")}
            if "repeat" not in cols:   # alarms that come back ("every weekday"); older databases lack it
                self._conn.execute("ALTER TABLE reminders ADD COLUMN repeat TEXT NOT NULL DEFAULT ''")
            self._conn.commit()

    def add_reminder(
        self,
        title: str,
        fire_at: float,
        *,
        kind: str = "reminder",
        room_id: str = "default",
        repeat: str = "",
    ) -> dict[str, Any]:
        clean = " ".join((title or "").split()).strip() or ("Alarm" if kind == "alarm" else "Reminder")
        norm_kind = "alarm" if (kind or "").lower() == "alarm" else "reminder"
        now = time.time()
        repeat = repeat if repeat_days(repeat) else ""
        if repeat:
            fire_at = next_on_days(fire_at, repeat_days(repeat), after=now)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders (title, kind, fire_at, room_id, status, created_at, repeat) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                (clean, norm_kind, float(fire_at), room_id or "default", now, repeat),
            )
            self._conn.commit()
            rid = int(cur.lastrowid)
        return {
            "id": rid,
            "title": clean,
            "kind": norm_kind,
            "fire_at": float(fire_at),
            "fire_time_str": datetime.datetime.fromtimestamp(fire_at).strftime("%I:%M %p").lstrip("0"),
            "when_str": when_words(fire_at, repeat, now=now),
            "room_id": room_id or "default",
            "status": "pending",
            "created_at": now,
            "repeat": repeat,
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
            d["when_str"] = when_words(d["fire_at"], d.get("repeat") or "")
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
                d = dict(r)
                if d.get("repeat"):
                    # Comes back: the next day it's due on, at the same time. (Asleep for days? Skip the missed ones.)
                    nxt = next_on_days(d["fire_at"], repeat_days(d["repeat"]), after=max(t, d["fire_at"]))
                    self._conn.execute("UPDATE reminders SET fire_at = ? WHERE id = ?", (nxt, r["id"]))
                    d["next_at"] = nxt
                    d["next_str"] = when_words(nxt, "", now=t)
                else:
                    self._conn.execute("UPDATE reminders SET status = 'fired' WHERE id = ?", (r["id"],))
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
