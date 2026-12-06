"""Dynamic mood vector and time-of-day contextual modes (Phase 4)."""

from __future__ import annotations

import datetime
import re
import time
from dataclasses import dataclass
from typing import Any


def _clamp01(v: float) -> float:
    return round(max(0.0, min(1.0, float(v))), 3)


@dataclass
class MoodVector:
    """Companion's persistent dynamic mood state."""

    energy: float = 0.65
    curiosity: float = 0.70
    sass: float = 0.45
    focus_strictness: float = 0.50

    def nudge(
        self,
        *,
        energy: float = 0.0,
        curiosity: float = 0.0,
        sass: float = 0.0,
        focus_strictness: float = 0.0,
    ) -> "MoodVector":
        self.energy = _clamp01(self.energy + energy)
        self.curiosity = _clamp01(self.curiosity + curiosity)
        self.sass = _clamp01(self.sass + sass)
        self.focus_strictness = _clamp01(self.focus_strictness + focus_strictness)
        return self

    def to_dict(self) -> dict[str, float]:
        return {
            "energy": self.energy,
            "curiosity": self.curiosity,
            "sass": self.sass,
            "focus_strictness": self.focus_strictness,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MoodVector":
        if not isinstance(data, dict):
            return cls()
        return cls(
            energy=_clamp01(data.get("energy", 0.65)),
            curiosity=_clamp01(data.get("curiosity", 0.70)),
            sass=_clamp01(data.get("sass", 0.45)),
            focus_strictness=_clamp01(data.get("focus_strictness", 0.50)),
        )


@dataclass(frozen=True)
class TimeContext:
    mode: str
    label: str
    guidance: str


def contextual_mode(hour: int | None = None) -> TimeContext:
    """Map local hour (0-23) to morning launch, office focus, or evening wind-down."""
    h = datetime.datetime.now().hour if hour is None else (int(hour) % 24)
    if 5 <= h < 12:
        return TimeContext(
            mode="morning_launch",
            label="Morning Launch",
            guidance="Upbeat, crisp momentum: highlight top priorities and get the day moving.",
        )
    if 12 <= h < 18:
        return TimeContext(
            mode="office_focus",
            label="Office Focus",
            guidance="Focused and punchy: protect deep work, track commitments, keep replies concise.",
        )
    return TimeContext(
        mode="evening_wind_down",
        label="Evening Wind-Down",
        guidance="Warm, relaxed pace: celebrate completed tasks, recap wins, and capture items for tomorrow.",
    )


# ── A mood that moves ────────────────────────────────────────────────────────────────────────────────────────────
# Things that happen nudge it (EVENTS), and it settles back toward where it rests (RESTING; energy follows the time
# of day) with a half-life of HALF_LIFE_S, offline time included. main.py feeds it and uses it: it's told to the
# model in words (describe), sets how often his eyes react (eye_tricks.REACTIONS) and how much his head sways.

TRAITS = ("energy", "curiosity", "sass", "focus_strictness")
RESTING = {"curiosity": 0.70, "sass": 0.40, "focus_strictness": 0.50}   # energy: resting_energy()
HALF_LIFE_S = 40 * 60
# Where his energy rests through the day (local hour, energy), straight lines between: low before dawn, up by
# mid-morning, a dip after lunch, winding down in the evening.
ENERGY_BY_HOUR = [(0, 0.30), (4, 0.20), (7, 0.45), (10, 0.72), (13, 0.70), (15, 0.58), (18, 0.62), (21, 0.45),
                  (24, 0.30)]

# What each thing that happens does to his mood. Edit freely.
EVENTS: dict[str, dict[str, float]] = {
    # the emotion of each of his replies
    "emotion:happy": {"energy": 0.03, "sass": -0.01},
    "emotion:excited": {"energy": 0.07},
    "emotion:love": {"energy": 0.03, "sass": -0.03},
    "emotion:sad": {"energy": -0.06},
    "emotion:sleepy": {"energy": -0.07},
    "emotion:angry": {"sass": 0.07, "energy": 0.02},
    "emotion:skeptical": {"sass": 0.05},
    "emotion:curious": {"curiosity": 0.05},
    "emotion:surprised": {"curiosity": 0.04, "energy": 0.03},
    "emotion:confused": {"curiosity": 0.03, "energy": -0.01},
    "emotion:thinking": {"curiosity": 0.02},
    # things people do
    "talked_to": {"energy": 0.02, "curiosity": 0.01},
    "woken": {"energy": 0.04},
    "praised": {"energy": 0.05, "sass": -0.04},      # thanks, good job, love you
    "insulted": {"sass": 0.10, "energy": -0.03},     # shut up, stupid
    "wave": {"energy": 0.05, "sass": -0.02},
    "task_done": {"energy": 0.05, "sass": -0.02},
    "timer_done": {"energy": 0.02},
    # focus mode
    "phone_caught": {"focus_strictness": 0.08, "sass": 0.05},
    "phone_down": {"focus_strictness": -0.02, "energy": 0.02},
    "focus_done": {"energy": 0.04, "focus_strictness": -0.05},
}

_PRAISE = re.compile(r"\b(thanks|thank you|thx|good (job|boy|robot|work|one)|well done|nice (job|work|one)|"
                     r"you('re| are) (the best|awesome|amazing|great|smart|so smart|brilliant|cute)|"
                     r"love you|amaze|amazing|awesome|genius|perfect)\b")
_INSULT = re.compile(r"\b(shut up|stupid|dumb|idiot|useless|hate you|annoying|go away|worst)\b")


def resting_energy(hour: float) -> float:
    hour %= 24
    for (h0, e0), (h1, e1) in zip(ENERGY_BY_HOUR, ENERGY_BY_HOUR[1:]):
        if h0 <= hour <= h1:
            return e0 + (e1 - e0) * (hour - h0) / (h1 - h0)
    return ENERGY_BY_HOUR[0][1]


def events_in_words(text: str) -> list[str]:
    """What a person's words do to his mood: talked_to, and praised or insulted."""
    t = " ".join((text or "").lower().split())
    if not t:
        return []
    out = ["talked_to"]
    if _INSULT.search(t):
        out.append("insulted")
    elif _PRAISE.search(t):
        out.append("praised")
    return out


def _hour_at(t: float) -> float:
    lt = time.localtime(t)
    return lt.tm_hour + lt.tm_min / 60


class Mood:
    """His mood now: a MoodVector that things nudge and that settles back over time."""

    def __init__(self, vector: MoodVector | None = None, at: float | None = None,
                 clock=time.time, hour_at=_hour_at) -> None:
        self.clock = clock
        self.hour_at = hour_at
        self.vector = vector or MoodVector()
        self.at = clock() if at is None else float(at)
        self.last_event = ""

    def resting(self, t: float | None = None) -> dict[str, float]:
        return {"energy": resting_energy(self.hour_at(self.clock() if t is None else t)), **RESTING}

    def now(self) -> MoodVector:
        """Settled up to now (and returned)."""
        now = self.clock()
        dt = now - self.at
        if dt <= 0:
            return self.vector
        # In steps of at most 10 minutes (the resting energy moves with the clock), the last two days at most.
        t = max(self.at, now - 2 * 86400)
        while t < now:
            step = min(600.0, now - t)
            t += step
            keep = 0.5 ** (step / HALF_LIFE_S)
            rest = self.resting(t)
            for k in TRAITS:
                v = getattr(self.vector, k)
                setattr(self.vector, k, _clamp01(rest[k] + (v - rest[k]) * keep))
        self.at = now
        return self.vector

    def feel(self, event: str) -> bool:
        """Something happened (an EVENTS name). False if it means nothing to his mood."""
        change = EVENTS.get(event)
        if not change:
            return False
        self.now()
        self.vector.nudge(**change)
        self.last_event = event
        return True

    def describe(self) -> str:
        return describe(self.now())

    def snapshot(self) -> dict:
        return {**self.now().to_dict(), "words": mood_words(self.vector), "last": self.last_event}


def mood_words(mv: MoodVector) -> list[str]:
    words = []
    e, c, s, f = mv.energy, mv.curiosity, mv.sass, mv.focus_strictness
    if e < 0.3:
        words.append("low on energy, a little drowsy")
    elif e < 0.45:
        words.append("calm and low-key")
    elif e >= 0.8:
        words.append("buzzing with energy")
    elif e >= 0.65:
        words.append("upbeat")
    if c >= 0.82:
        words.append("extra curious")
    elif c < 0.45:
        words.append("not very curious")
    if s >= 0.65:
        words.append("sassy")
    elif s >= 0.52:
        words.append("a bit cheeky")
    elif s < 0.25:
        words.append("extra sweet")
    if f >= 0.7:
        words.append("strict about focus")
    elif f < 0.3:
        words.append("easygoing about focus")
    return words


def describe(mv: MoodVector) -> str:
    """His mood in words, for the model."""
    words = mood_words(mv)
    if not words:
        return "Your mood right now: even, your usual self."
    return (f"Your mood right now: {', '.join(words)}. Let it color how you say things (pace, warmth, a little "
            f"teasing or not), never what is true, and never talk about your mood.")
