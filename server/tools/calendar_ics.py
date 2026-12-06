"""Zero-OAuth daily calendar reader via private .ics feed URL(s) or local .ics file.

Configure CALENDAR_ICS_URL in server/.env (comma-separated URLs or local file paths).
Supports Apple iCloud, Google Calendar, Outlook, and Fastmail private .ics links.
"""

from __future__ import annotations

import datetime
import os
import re
import sqlite3
import ssl
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    import certifi
except ModuleNotFoundError:
    certifi = None  # type: ignore

TextFetcher = Callable[[str, float], str]


def _default_fetch_text(source: str, timeout: float = 5.0) -> str:
    src = source.strip()
    if src.startswith(("http://", "https://")):
        req = urllib.request.Request(src, headers={"User-Agent": "desk-robot/1.0"})
        ctx = ssl.create_default_context(cafile=certifi.where()) if certifi is not None else None
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read().decode("utf-8", errors="replace")
    p = Path(src).expanduser()
    return p.read_text(encoding="utf-8", errors="replace")


def _unfold_ics(text: str) -> list[str]:
    """RFC 5545 line unfolding: lines starting with space/tab continue the previous line."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _parse_ics_dt(val: str) -> tuple[datetime.datetime | None, bool]:
    """Parse ICS DTSTART/DTEND into local naive datetime and `all_day` flag."""
    v = val.strip()
    if len(v) == 8 and v.isdigit():
        return datetime.datetime.strptime(v, "%Y%m%d"), True
    if len(v) >= 15 and "T" in v:
        is_utc = v.endswith("Z")
        core = v[:-1] if is_utc else v
        try:
            dt = datetime.datetime.strptime(core[:15], "%Y%m%dT%H%M%S")
        except ValueError:
            return None, False
        if is_utc:
            dt = dt.replace(tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None)
        return dt, False
    return None, False


def parse_ics_events(ics_text: str) -> list[dict[str, Any]]:
    """Parse VEVENT entries from an iCalendar (.ics) document."""
    events: list[dict[str, Any]] = []
    cur: dict[str, str] | None = None
    for line in _unfold_ics(ics_text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            start, all_day = _parse_ics_dt(cur.get("DTSTART", ""))
            end, _ = _parse_ics_dt(cur.get("DTEND", ""))
            if start is not None:
                events.append({
                    "summary": cur.get("SUMMARY", "Untitled event").replace("\\,", ",").replace("\\n", " "),
                    "location": cur.get("LOCATION", "").replace("\\,", ","),
                    "start": start,
                    "end": end or (start + datetime.timedelta(hours=1)),
                    "all_day": all_day,
                    "time_str": "All day" if all_day else start.strftime("%I:%M %p").lstrip("0"),
                })
            cur = None
        elif cur is not None and ":" in line:
            key_part, val = line.split(":", 1)
            key = key_part.split(";", 1)[0].upper().strip()
            if key in ("DTSTART", "DTEND", "SUMMARY", "LOCATION"):
                cur[key] = val.strip()
    events.sort(key=lambda e: e["start"])
    return events


# ── Spoken dates for new events ("dentist on Tuesday at 3", "lunch tomorrow at noon", "party on March 4th") ──

_DAYNAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"], start=1)}
_MONTHS.update({m[:3]: i for m, i in list(_MONTHS.items())})
_MONTHS["sept"] = 9
_ORD = r"(\d{1,2})(?:st|nd|rd|th)?"
_DAY_PATTERNS = [
    (re.compile(r"\b(?:the\s+)?day\s+after\s+tomorrow\b", re.I), "after_tomorrow"),
    (re.compile(r"\btomorrow(?:\s+(?:morning|afternoon|evening|night))?\b", re.I), "tomorrow"),
    (re.compile(r"\b(?:today|tonight|this\s+(?:morning|afternoon|evening))\b", re.I), "today"),
    (re.compile(r"\b(?:on\s+)?(?P<next>next\s+|this\s+)?(?P<dow>" + "|".join(_DAYNAMES) + r")\b", re.I), "weekday"),
    (re.compile(r"\b(?:on\s+)?(?P<mon>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?\s+" + _ORD + r"\b", re.I), "month_day"),
    (re.compile(r"\b(?:on\s+)?(?:the\s+)?" + _ORD + r"\s+of\s+(?P<mon>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b", re.I), "day_month"),
    (re.compile(r"\bon\s+the\s+" + _ORD + r"\b", re.I), "nth"),
]
_TIME_PATTERNS = [
    re.compile(r"\b(?:at\s+)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)(?!\w)", re.I),
    re.compile(r"\bat\s+(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\b(?!\s*(?:st|nd|rd|th|%|percent))", re.I),
    re.compile(r"\b(?:at\s+)?(?P<word>noon|midnight)\b", re.I),
]


def parse_event_when(text: str, now: datetime.datetime | None = None) -> tuple[datetime.datetime, bool, str] | None:
    """When a spoken event is: (start, all_day, the text with the date and time taken out), or None if it names
    neither a day nor a time."""
    now = now or datetime.datetime.now()
    rest = text
    day: datetime.date | None = None
    for rx, kind in _DAY_PATTERNS:
        m = rx.search(rest)
        if not m:
            continue
        today = now.date()
        if kind == "after_tomorrow":
            day = today + datetime.timedelta(days=2)
        elif kind == "tomorrow":
            day = today + datetime.timedelta(days=1)
        elif kind == "today":
            day = today
        elif kind == "weekday":
            ahead = (_DAYNAMES.index(m.group("dow").lower()) - today.weekday()) % 7
            if (m.group("next") or "").strip().lower() == "next" and ahead == 0:
                ahead = 7
            day = today + datetime.timedelta(days=ahead)
        else:
            n = int(m.group(2) if kind == "month_day" else m.group(1))
            mon = _MONTHS[m.group("mon").lower().rstrip(".")] if kind != "nth" else today.month
            year = today.year
            try:
                day = datetime.date(year, mon, n)
                if day < today:
                    day = (datetime.date(year + 1, mon, n) if kind != "nth"
                           else datetime.date(year + (mon == 12), mon % 12 + 1, n))
            except ValueError:
                return None
        rest = rest[: m.start()] + " " + rest[m.end():]
        break
    clock: tuple[int, int] | None = None
    for rx in _TIME_PATTERNS:
        m = rx.search(rest)
        if not m:
            continue
        if m.groupdict().get("word"):
            clock = (12, 0) if m.group("word").lower() == "noon" else (0, 0)
        else:
            h, mins = int(m.group("h")), int(m.group("m") or 0)
            ap = (m.groupdict().get("ap") or "").replace(".", "").lower()
            if ap == "pm" and h < 12:
                h += 12
            elif ap == "am" and h == 12:
                h = 0
            elif not ap and 1 <= h <= 6:
                h += 12   # "at 3": the afternoon, not three in the morning
            if h > 23 or mins > 59:
                continue
            clock = (h, mins)
        rest = rest[: m.start()] + " " + rest[m.end():]
        break
    if day is None and clock is None:
        return None
    if day is None:
        start = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        if start <= now:
            start += datetime.timedelta(days=1)
        return start, False, " ".join(rest.split())
    if clock is None:
        return datetime.datetime.combine(day, datetime.time()), True, " ".join(rest.split())
    return datetime.datetime.combine(day, datetime.time(*clock)), False, " ".join(rest.split())


class LocalEvents:
    """Events added by voice, kept with the rest of the house's data when no calendar can take them."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        with self._lock:
            self._conn.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT "
                               "NOT NULL, start REAL NOT NULL, end REAL NOT NULL, all_day INTEGER NOT NULL DEFAULT 0, "
                               "location TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL)")
            self._conn.commit()

    def add(self, summary: str, start: datetime.datetime, end: datetime.datetime, all_day: bool) -> int:
        with self._lock:
            cur = self._conn.execute("INSERT INTO events (summary, start, end, all_day, created_at) VALUES (?,?,?,?,?)",
                                     (summary, start.timestamp(), end.timestamp(), int(all_day), time.time()))
            self._conn.commit()
            return int(cur.lastrowid)

    def remove(self, event_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
            self._conn.commit()

    def events(self) -> list[dict[str, Any]]:
        since = time.time() - 2 * 86400
        with self._lock:
            rows = self._conn.execute("SELECT id, summary, start, end, all_day, location FROM events WHERE end >= ? "
                                      "ORDER BY start", (since,)).fetchall()
        out = []
        for eid, summary, start, end, all_day, location in rows:
            st = datetime.datetime.fromtimestamp(start)
            out.append({"summary": summary, "location": location, "start": st,
                        "end": datetime.datetime.fromtimestamp(end), "all_day": bool(all_day),
                        "time_str": "All day" if all_day else st.strftime("%I:%M %p").lstrip("0"), "local_id": eid})
        return out


class CalendarClient:
    """Reads daily schedule from configured .ics feeds (zero OAuth required)."""

    def __init__(
        self,
        sources: list[str] | None = None,
        *,
        fetch_fn: TextFetcher | None = None,
        cache_ttl_s: float = 600.0,
        local: LocalEvents | None = None,
    ) -> None:
        self.local = local   # events added by voice
        if sources is not None:
            self.sources = [s.strip() for s in sources if s.strip()]
        else:
            raw = os.environ.get("CALENDAR_ICS_URL", "")
            self.sources = [s.strip() for s in raw.split(",") if s.strip()]
        self._fetch = fetch_fn or _default_fetch_text
        self.cache_ttl_s = cache_ttl_s
        self._cached_at: float = 0.0
        self._cached_events: list[dict[str, Any]] = []

    @property
    def configured(self) -> bool:
        return bool(self.sources) or self.local is not None

    def _load_events(self, force: bool = False) -> list[dict[str, Any]]:
        local = self.local.events() if self.local is not None else []
        if not self.sources:
            return local
        return sorted(self._feed_events(force) + local, key=lambda e: e["start"])

    def _feed_events(self, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force and self._cached_events and (now - self._cached_at) < self.cache_ttl_s:
            return list(self._cached_events)
        merged: list[dict[str, Any]] = []
        for src in self.sources:
            try:
                text = self._fetch(src, 5.0)
                merged.extend(parse_ics_events(text))
            except Exception:
                continue
        merged.sort(key=lambda e: e["start"])
        self._cached_events = merged
        self._cached_at = now
        return list(merged)

    def events_for_day(self, day: datetime.date | None = None) -> list[dict[str, Any]]:
        target = day or datetime.date.today()
        return [e for e in self._load_events() if e["start"].date() == target]

    def upcoming_events(self, *, now: datetime.datetime | None = None, hours: float = 24.0, limit: int = 5) -> list[dict[str, Any]]:
        t = now or datetime.datetime.now()
        cutoff = t + datetime.timedelta(hours=hours)
        out = [e for e in self._load_events() if e["end"] >= t and e["start"] <= cutoff]
        return out[:limit]

    def next_event(self, *, now: datetime.datetime | None = None) -> dict[str, Any] | None:
        t = now or datetime.datetime.now()
        for e in self._load_events():
            if e["start"] >= t:
                return e
        return None

    def add_event(self, summary: str, start: datetime.datetime, *, all_day: bool = False,
                  minutes: float = 60.0) -> dict[str, Any]:
        """Add an event to the local calendar (the one the house keeps itself)."""
        if self.local is None:
            return {"ok": False, "error": "There's no calendar to add to."}
        end = start + (datetime.timedelta(days=1) if all_day else datetime.timedelta(minutes=minutes))
        eid = self.local.add(summary, start, end, all_day)
        return {"ok": True, "id": eid, "summary": summary, "start": start.isoformat(), "all_day": all_day,
                "when_str": describe_when(start, all_day)}

    def day_summary(self, day: datetime.date, label: str) -> str:
        """For "what's on my calendar tomorrow": label is "tomorrow", "on Friday", "this weekend"."""
        items = self.events_for_day(day)
        if not items:
            return f"Nothing on your calendar {label}."
        parts = [f"{e['summary']} at {e['time_str']}" if not e["all_day"] else f"{e['summary']} (all day)" for e in items[:5]]
        extra = f" and {len(items) - 5} more" if len(items) > 5 else ""
        return f"{label[0].upper()}{label[1:]}: " + ", ".join(parts) + extra + "."

    def format_today(self, *, now: datetime.datetime | None = None) -> str:
        if not self.configured:
            return "Calendar isn't connected yet. Add CALENDAR_ICS_URL to server/.env to sync your schedule."
        t = now or datetime.datetime.now()
        items = self.events_for_day(t.date())
        if not items:
            return "Your calendar is completely clear today."
        parts = [f"{e['summary']} at {e['time_str']}" if not e["all_day"] else f"{e['summary']} (all day)" for e in items[:5]]
        extra = f" and {len(items) - 5} more" if len(items) > 5 else ""
        return "Today on your calendar: " + ", ".join(parts) + extra + "."

    def snapshot(self, *, now: datetime.datetime | None = None) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        return [
            {"summary": e["summary"], "time_str": e["time_str"], "all_day": e["all_day"], "location": e["location"]}
            for e in self.upcoming_events(now=now, hours=24.0, limit=5)
        ]


def describe_when(start: datetime.datetime, all_day: bool, now: datetime.datetime | None = None) -> str:
    """"tomorrow at 3:00 PM", "Tuesday", "on March 4 at noon"."""
    now = now or datetime.datetime.now()
    days = (start.date() - now.date()).days
    if days == 0:
        day = "today"
    elif days == 1:
        day = "tomorrow"
    elif 1 < days < 7:
        day = start.strftime("%A")
    else:
        day = "on " + start.strftime("%B %d").replace(" 0", " ")
    if all_day:
        return day
    return f"{day} at {start.strftime('%I:%M %p').lstrip('0')}"
