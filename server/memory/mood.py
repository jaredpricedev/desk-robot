"""Dynamic mood vector and time-of-day contextual modes (Phase 4)."""

from __future__ import annotations

import datetime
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
