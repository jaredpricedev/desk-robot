"""Triggerable Guest / Party modes: 20 Questions, camera-based Light Roast, and Desk DJ."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

GUEST_MODES: dict[str, dict[str, str]] = {
    "twenty_questions": {
        "title": "20 Questions",
        "intro": "Alright, 20 Questions is on! Think of an object, animal, or famous thing—I'll guess it in 20 yes-or-no questions. Ready?",
        "prompt": (
            "[Guest Mode: 20 Questions] You are playing 20 Questions with your human or guests. "
            "Ask one sharp yes-or-no question per turn, keep track of the question number, and make a confident guess when ready."
        ),
    },
    "light_roast": {
        "title": "Camera Light Roast",
        "intro": "Oh, you asked for it! Step into camera view—strictly friendly, PG, comedy-club roast coming right up.",
        "prompt": (
            "[Guest Mode: Camera Light Roast] Give a playful, warm, PG comedy roast based ONLY on harmless visual details "
            "(outfit, messy desk, coffee mug, dramatic posture). Never be cruel or personal—keep everyone laughing."
        ),
    },
    "desk_dj": {
        "title": "Desk DJ",
        "intro": "Desk DJ mode live! Tell me the vibe—lo-fi, synthwave, funk, or hype—and I'll queue tracks and groove along.",
        "prompt": (
            "[Guest Mode: Desk DJ] You are the room's enthusiastic desk DJ. Suggest songs or play music via Spotify tools, "
            "hype transitions in one punchy line, and use expressive choreography tags like [emo:excited] [nod]."
        ),
    },
}

_MODE_TRIGGERS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"\b(?:stop|end|exit|quit)\s+(?:guest|party|dj|roast|20\s*questions?)\s*(?:mode|game)?\b", re.IGNORECASE), "stop", ""),
    (re.compile(r"\b(?:play|start)\s+(?:20|twenty)\s+questions?\b", re.IGNORECASE), "start", "twenty_questions"),
    (re.compile(r"\b(?:roast\s+me|light\s+roast|roast\s+mode|roast\s+my\s+desk)\b", re.IGNORECASE), "start", "light_roast"),
    (re.compile(r"\b(?:desk\s+dj|dj\s+mode|party\s+dj)\b", re.IGNORECASE), "start", "desk_dj"),
]


@dataclass
class ActiveGuestSession:
    mode: str
    room_id: str
    turns: int = 0
    max_turns: int = 20


class GuestModeManager:
    """Manages triggerable Guest / Party modes cleanly across turns."""

    def __init__(self) -> None:
        self.session: ActiveGuestSession | None = None

    @property
    def active_mode(self) -> str | None:
        return self.session.mode if self.session is not None else None

    def detect_command(self, text: str) -> tuple[str, str] | None:
        for pat, action, mode in _MODE_TRIGGERS:
            if pat.search(text or ""):
                return action, mode
        return None

    def activate(self, mode: str, room_id: str = "default") -> dict[str, Any]:
        key = mode.lower().strip()
        if key not in GUEST_MODES:
            raise ValueError(f"Unknown guest mode '{mode}'. Choose from: {', '.join(GUEST_MODES)}")
        self.session = ActiveGuestSession(mode=key, room_id=room_id or "default", turns=0)
        info = GUEST_MODES[key]
        return {"mode": key, "title": info["title"], "intro": info["intro"], "room_id": self.session.room_id}

    def record_turn(self) -> int:
        if self.session is None:
            return 0
        self.session.turns += 1
        return self.session.turns

    def stop(self) -> str | None:
        if self.session is None:
            return None
        ended = self.session.mode
        self.session = None
        return ended

    def prompt_overlay(self) -> str:
        if self.session is None:
            return ""
        base = GUEST_MODES[self.session.mode]["prompt"]
        if self.session.mode == "twenty_questions":
            return f"{base} (Current question count: {self.session.turns}/{self.session.max_turns}.)"
        return base
