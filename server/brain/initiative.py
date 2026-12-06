"""When Rocky speaks up on his own, and when he keeps quiet.

He notices a few things worth a word: someone turning up after a long while (with the day's weather and the next
thing on the calendar, if it's the first time today), a follow-up whose time has come ("how did the interview
go?", from his journal), and the day's rain chance jumping. Everything else (timers, alarms) has its own voice.

Most of the time the right answer is to say nothing, so the rules are strict. Never in quiet hours, during a
focus session, after "Rocky, sleep" (until you talk to him again), while he's talking or thinking, or in the middle
of a conversation. At most one unprompted line every twenty minutes, and each kind has its own longer wait. He's
also allowed to decide it isn't worth it: the prompt says so, and an emotion tag alone says nothing.

This is the rules and the words; brain/main.py gathers the state and does the talking.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import config

ARRIVAL_AFTER_S = 2 * 3600       # nobody around this long, then someone: that's an arrival
COOLDOWN_S = {"arrival": 3 * 3600, "follow_up": 2 * 3600, "weather": 6 * 3600}
RAIN_JUMP = 30                   # percentage points
RAIN_LIKELY = 60


@dataclass
class State:
    """What the brain knows right now."""
    now: float
    hour: int
    sent_to_sleep: bool = False    # "Rocky, sleep", and nobody has talked to him since
    focus: bool = False
    busy: bool = False             # talking, thinking, playing a game, dancing
    since_human_s: float = 1e9     # since someone last talked to him
    present: bool = False          # someone is around (camera, presence sensors, or talking just now)
    muted: bool = False            # this room's unprompted lines are off


@dataclass
class Initiative:
    min_gap_s: float = 1200.0
    quiet_hours: tuple[int, int] = (22, 7)
    last_line_at: float = 0.0
    last_kind_at: dict[str, float] = field(default_factory=dict)
    last_present_at: float = 0.0
    greeted_day: str = ""          # the day he last said hello (on arrival, or at the first talk)
    morning_rain: int | None = None
    rain_day: str = ""

    def quiet_reason(self, s: State) -> str | None:
        """Why he must keep quiet now, or None."""
        start, end = self.quiet_hours
        if (s.hour >= start or s.hour < end) if start > end else (start <= s.hour < end):
            return "quiet hours"
        if s.sent_to_sleep:
            return "told to sleep"
        if s.focus:
            return "focus session"
        if s.busy:
            return "busy"
        if s.since_human_s < 90:
            return "mid-conversation"
        if s.muted:
            return "muted"
        if s.now - self.last_line_at < self.min_gap_s:
            return "spoke up recently"
        return None

    def may(self, kind: str, s: State) -> bool:
        if not config.PROACTIVE or self.quiet_reason(s) is not None:
            return False
        return s.now - self.last_kind_at.get(kind, 0.0) >= COOLDOWN_S.get(kind, 3600)

    def spoke(self, kind: str, now: float) -> None:
        self.last_line_at = now
        self.last_kind_at[kind] = now

    def arrival(self, present: bool, now: float) -> float | None:
        """How long nobody was around, if someone just turned up after a long while; else None. Call it every
        check: it keeps track of the last time anyone was here. (Not when the brain has just started: it doesn't
        know how long it's been.)"""
        if not present:
            return None
        before, self.last_present_at = self.last_present_at, now
        if before <= 0 or now - before < ARRIVAL_AFTER_S:
            return None
        return now - before

    def first_today(self, now: float) -> bool:
        return self.greeted_day != time.strftime("%Y-%m-%d", time.localtime(now))

    def mark_greeted(self, now: float) -> None:
        self.greeted_day = time.strftime("%Y-%m-%d", time.localtime(now))

    def rain_turned(self, pct: int | None, now: float) -> bool:
        """The day's rain chance jumped since the first look this morning."""
        if pct is None:
            return False
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if day != self.rain_day:
            self.rain_day, self.morning_rain = day, pct
            return False
        base = self.morning_rain if self.morning_rain is not None else pct
        if pct >= RAIN_LIKELY and pct - base >= RAIN_JUMP:
            self.morning_rain = pct   # once per jump
            return True
        return False


# ── What he's told (a line in parentheses: an event, not his human talking) ──

def arrival_prompt(human: str, away_s: float, first_today: bool, weather: str = "", next_event: str = "") -> str:
    hours = int(away_s // 3600)
    away = f"after {hours} hours" if hours < 48 else f"after {hours // 24} days"
    if first_today:
        extra = " ".join(x for x in (f"Weather today: {weather}" if weather else "",
                                     f"Next on the calendar: {next_event}." if next_event else "") if x)
        return (f"({human} just showed up {away}, the first time today. Say hello your own way, in one or two short "
                f"sentences. {('Mention the one thing that matters most here, if any: ' + extra) if extra else ''})")
    return (f"(Someone just turned up again {away}. A quick welcome back, one short sentence, or nothing if it "
            "would feel like too much.)")


def follow_up_prompt(human: str, about: str) -> str:
    return (f"(You have been meaning to ask {human} {about}. They are here and not busy with you. Ask now, one "
            "short question, warm and curious.)")


def weather_prompt(summary: str) -> str:
    return (f"(The forecast just changed: {summary} Tell your human in one short sentence, in your own way, if it "
            "matters for their day; otherwise say nothing.)")
