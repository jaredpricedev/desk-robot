"""Routines: one phrase, several things. "Good morning" turns the lights on and gives you the day; "good night"
turns them off, locks up and says what's first tomorrow.

A routine is a list of things you could have said yourself ("turn off all lights", "lock up", "play rain sounds
for an hour"), each run through the fast path, and a short brief made of facts (the weather, today's calendar...).
Rocky then says it in his own words (brain/main.py hands the facts to the model).

The built-in ones are below. Change them, turn one off, or add your own in server/routines.json:

    {
      "good morning": {"steps": ["turn on the kitchen lights", "play some jazz"], "news": true},
      "movie night": {"say": ["movie night", "movie time"], "steps": ["dim the living room lights to 20%"]},
      "leaving": {"off": true}
    }

"say" is what starts it (it's also started by "run the movie night routine"); "steps" are things to do;
"brief" lists what to tell you: weather, calendar, reminders, tomorrow; "news": true adds the headlines;
"sleep": true puts him to sleep afterwards.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

FILE = Path(__file__).resolve().parent.parent / "routines.json"

BUILT_IN: dict[str, dict[str, Any]] = {
    "good morning": {
        "say": ["good morning", "morning", "good morning rocky", "morning rocky", "rise and shine"],
        "steps": ["turn on the lights"],
        "brief": ["weather", "calendar", "reminders"],
        "news": False,
    },
    "good night": {
        "say": ["good night", "goodnight", "good night rocky", "goodnight rocky", "night night", "going to bed",
                "i'm going to bed", "im going to bed", "bedtime"],
        "steps": ["turn off all lights", "lock up"],
        "brief": ["tomorrow"],
        "sleep": True,
    },
    "leaving": {
        "say": ["i'm leaving", "im leaving", "i'm heading out", "im heading out", "i'm going out", "im going out",
                "heading out"],
        "steps": ["turn off all lights", "lock up"],
        "brief": ["weather"],
    },
    "home": {
        "say": ["i'm home", "im home", "i'm back", "im back", "honey i'm home"],
        "steps": ["turn on the lights"],
        "brief": ["reminders"],
    },
}

_RUN_RE = re.compile(r"^(?:run|start|do|begin|activate)\s+(?:the\s+|my\s+)?(?P<name>.+?)\s+routine$")


def normalize(text: str, robot_name: str = "rocky") -> str:
    low = re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower())
    low = " ".join(low.split())
    low = re.sub(rf"^(?:hey|hi|ok|okay)\s+{robot_name}\s+|^{robot_name}\s+", "", low)
    return low.strip()


def load(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The routines: built-in ones with server/routines.json over them (read each time: edits apply at once)."""
    out = copy.deepcopy(BUILT_IN)
    path = path or FILE
    try:
        mine = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError) as e:
        print(f"(routines.json couldn't be read, using the built-in routines: {e})")
        mine = {}
    if isinstance(mine, dict):
        for name, r in mine.items():
            if not isinstance(r, dict):
                continue
            key = normalize(str(name))
            if r.get("off"):
                out.pop(key, None)
                continue
            merged = out.get(key, {"say": [key]})
            merged = {**merged, **{k: v for k, v in r.items() if k in ("say", "steps", "brief", "news", "sleep")}}
            out[key] = merged
    return out


def match(text: str, routines: dict[str, dict[str, Any]], robot_name: str = "rocky") -> str | None:
    """Which routine `text` starts, if any: one of its phrases exactly, or "run the <name> routine"."""
    said = normalize(text, robot_name)
    if not said:
        return None
    m = _RUN_RE.match(said)
    if m and m.group("name") in routines:
        return m.group("name")
    for name, r in routines.items():
        phrases = [normalize(p, robot_name) for p in (r.get("say") or [name])]
        if said in phrases or said == name:
            return name
    return None


def prompt(name: str, human: str, said: str, done: list[str], facts: list[str]) -> str:
    """For the model: what ran and what to tell them."""
    did = ("Done already: " + "; ".join(done) + ". ") if done else ""
    told = ("Facts to give, the ones that matter: " + " ".join(facts) + " ") if facts else ""
    return (f'{human} said "{said}", and the {name} routine ran. {did}{told}'
            "Answer in two or three short sentences in your own voice, with those facts. "
            "Do not use any abilities: it's done.")
