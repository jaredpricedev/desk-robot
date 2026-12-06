"""Zero-OAuth daily calendar reader via private .ics feed URL(s) or local .ics file.

Configure CALENDAR_ICS_URL in server/.env (comma-separated URLs or local file paths).
Supports Apple iCloud, Google Calendar, Outlook, and Fastmail private .ics links.
"""

from __future__ import annotations

import datetime
import os
import ssl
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


class CalendarClient:
    """Reads daily schedule from configured .ics feeds (zero OAuth required)."""

    def __init__(
        self,
        sources: list[str] | None = None,
        *,
        fetch_fn: TextFetcher | None = None,
        cache_ttl_s: float = 600.0,
    ) -> None:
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
        return bool(self.sources)

    def _load_events(self, force: bool = False) -> list[dict[str, Any]]:
        if not self.sources:
            return []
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
