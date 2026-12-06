"""Eye tricks: things Rocky's eyes do that real eyes can't (firmware/src/eye_tricks.cpp, web/face.js).

The brain asks for one with a `trick` message to the robot, or a `trick` field in a choreography envelope (what the
web faces and the robot both follow):

    {"type": "trick", "name": "spell", "arg": "HELLO", "ms": 0}

A reply can ask for one inline, as a stage direction (brain/stage_directions.py): [spell:HELLO] [icon:bulb]
[icon:sun moon] [pupils:heart] [trick:orbit] [trick:count 3]. Standard library only.
"""

from __future__ import annotations

import random
import re

# Keep in step with kTricks (firmware/src/eye_tricks.cpp) and TRICKS (web/face.js).
TRICKS = {
    "icon": "both eyes melt into objects (one name, or two: one for each eye)",
    "pupils": "the eyes stay, the pupils turn into an object",
    "spell": "the eyes melt into a word (up to 10 letters fit; longer text scrolls through)",
    "count": "a countdown: the eyes become numbers (3, 2, 1) and pop back",
    "clock": "the eyes become the time",
    "orbit": "the eyes swing around each other",
    "swap": "leapfrog: one eye hops over the other",
    "peek": "the eyes dash off the screen and one peeks back in",
    "bounce": "the eyes ricochet around the screen",
    "merge": "the eyes ooze into one big eye, then split",
    "roll": "a barrel roll, then dizzy spiral pupils",
    "stack": "one eye hops on top of the other",
    "melt": "the eyes melt into puddles and pull themselves back up",
    "scan": "a visor with a light sweeping across: looking closely",
    "loading": "a spinner made of the two eyes: working on it",
    "listen": "the eyes become equalizer bars",
    "glitch": "the eyes glitch like a bad signal",
}
# Keep in step with kIcons / ICONS.
ICONS = ["heart", "star", "spiral", "x", "check", "bulb", "note", "sun", "moon", "bolt", "gear", "target", "cloud", "drop"]

# Tricks that hold a shape and can be held longer (ms) or until stopped (ms < 0); the rest are fixed moves.
HOLDING = {"icon", "pupils", "spell", "clock", "scan", "loading", "listen"}
MAX_TEXT = 40
_TEXT_OK = re.compile(r"[^A-Za-z0-9 !#$%&'()*+,\-./:<=>?@_♥]")


def clean_arg(name: str, arg) -> str:
    """The trick's argument, made safe and short: objects from ICONS, a number for count, text the 5x7 font has."""
    arg = "" if arg is None else str(arg).strip()
    if name == "icon":
        names = [w for w in re.split(r"[\s,]+", arg.lower()) if w in ICONS][:2]
        return " ".join(names) or "heart"
    if name == "pupils":
        names = [w for w in re.split(r"[\s,]+", arg.lower()) if w in ICONS]
        return names[0] if names else "heart"
    if name == "count":
        m = re.search(r"\d+", arg)
        return str(max(1, min(99, int(m.group())))) if m else "3"
    if name in ("spell", "clock"):
        return re.sub(r"\s+", " ", _TEXT_OK.sub("", arg.replace("❤", "♥")))[:MAX_TEXT].strip()
    return ""


def message(name: str, arg=None, ms: int = 0) -> dict:
    """The robot's `trick` message. Raises ValueError for an unknown trick ("stop" ends one)."""
    name = (name or "").strip().lower()
    if name == "stop":
        return {"type": "trick", "name": "stop"}
    if name not in TRICKS:
        raise ValueError(f"unknown trick: {name!r} (pick from {', '.join(TRICKS)})")
    out = {"type": "trick", "name": name}
    a = clean_arg(name, arg)
    if a:
        out["arg"] = a
    if ms and name in HOLDING:
        out["ms"] = int(max(-1, min(60000, ms)))
    return out


def parse_tag(cmd: str, val: str) -> dict | None:
    """A stage direction's choreography payload: [spell:HI] [icon:bulb] [pupils:star] [trick:orbit] [trick:count 3]."""
    cmd = cmd.lower()
    val = (val or "").strip()
    if cmd == "trick":
        name, _, arg = val.partition(" ")
        if name.lower() not in TRICKS:
            return None
        cmd, val = name.lower(), arg
    elif cmd not in ("spell", "icon", "pupils"):
        return None
    if cmd == "spell" and not clean_arg("spell", val):
        return None
    msg = message(cmd, val)
    payload = {"trick": msg["name"], "duration_ms": 300}
    if "arg" in msg:
        payload["arg"] = msg["arg"]
    return payload


# His reactions: as he starts to answer, now and then his eyes do one of their emotion's tricks (main.py,
# _working_eyes; config.REACTION_CHANCE and REACTION_GAP_S say how often). Edit freely: (trick, its argument) pairs,
# as many per emotion as you like. An emotion with none (neutral) just shows its face.
REACTIONS: dict[str, list[tuple[str, str]]] = {
    "neutral": [],
    "happy": [("icon", "sun"), ("bounce", "")],
    "sad": [("melt", ""), ("icon", "drop")],
    "angry": [("icon", "bolt"), ("spell", "GRR")],
    "surprised": [("spell", "!?"), ("glitch", "")],
    "sleepy": [("icon", "moon"), ("spell", "ZZZ")],
    "thinking": [("icon", "gear"), ("scan", "")],
    "curious": [("pupils", "target"), ("peek", "")],
    "skeptical": [("spell", "HMM"), ("stack", "")],
    "excited": [("icon", "star"), ("orbit", "")],
    "love": [("pupils", "heart"), ("icon", "heart")],
    "confused": [("roll", ""), ("spell", "??")],
}


def reaction(emotion: str, rng: random.Random | None = None) -> dict | None:
    """One of the emotion's reactions, picked at random, as a robot `trick` message; None if it has none."""
    options = REACTIONS.get(emotion) or []
    if not options:
        return None
    name, arg = (rng or random).choice(options)
    return message(name, arg)


PROMPT = """Your face is only two eyes on a small screen, and they can do things real eyes can't. Now and then, \
when it adds something, put ONE eye trick in a reply, in square brackets, where it should happen: \
[spell:WORD] (the eyes melt into a short word, best under 10 letters), \
[icon:NAME] (the eyes become objects: """ + ", ".join(ICONS) + """; two names for a different one in each eye, \
like [icon:sun moon]), [pupils:NAME] (the pupils become that object), or [trick:NAME] where NAME is orbit, swap, \
peek, bounce, merge, roll, stack, melt, scan, glitch or clock. For example [icon:bulb] for an idea, [pupils:heart] \
for something you love, [spell:YES] for an emphatic yes, [trick:roll] when dizzy, [trick:melt] for something \
heartbreaking. Most replies need none."""
