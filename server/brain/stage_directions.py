"""Inline LLM stage-direction parser and timed choreography emitter (Phase 4).

Parses and strips tags such as:
    [emo:happy] [nod] [shake] [tilt:-15] [pan:20] [sfx:chirp] [pause:300]
    [spell:HI] [icon:bulb] [pupils:heart] [trick:orbit]   (eye tricks, brain/eye_tricks.py)
before text reaches TTS, and schedules timed `choreography` envelopes synced
with audio playback.
"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from brain import eye_tricks
from brain.faces import EMOTIONS
from hub.protocol import make_envelope
from hub.registry import HubRegistry

_STAGE_TAG_RE = re.compile(
    r"\[\s*(?P<cmd>emo|emotion|tilt|pan|sfx|nod|shake|pause|trick|spell|icon|pupils)(?:\s*:\s*(?P<val>[^\[\]]*))?\s*\]",
    re.IGNORECASE,
)


@dataclass
class StageCue:
    """One choreography cue extracted from an LLM sentence."""

    tag: str
    offset_ratio: float  # 0.0..1.0 position within the spoken sentence
    payload: dict[str, Any]


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def parse_stage_directions(text: str) -> tuple[str, list[StageCue]]:
    """Strip inline stage-direction tags from `text` and return `(spoken_text, cues)`.

    Tags are never left in `spoken_text`, and every extracted cue carries a
    valid `choreography` payload (`duration_ms`, plus `emo`/`pan`/`tilt`/`sfx`).
    """
    if not text:
        return "", []

    cues: list[StageCue] = []
    out_parts: list[str] = []
    last_idx = 0
    spoken_len_before: list[int] = []

    for m in _STAGE_TAG_RE.finditer(text):
        seg = text[last_idx : m.start()]
        out_parts.append(seg)
        pos = sum(len(p) for p in out_parts)
        last_idx = m.end()

        cmd = m.group("cmd").lower()
        val = (m.group("val") or "").strip()
        payload: dict[str, Any] | None = None

        if cmd in ("emo", "emotion"):
            emo = val.lower()
            if emo in EMOTIONS:
                payload = {"emo": emo, "duration_ms": 300}
        elif cmd == "tilt":
            try:
                deg = round(_clamp(float(val), -85.0, 85.0), 1)
                payload = {"tilt": deg, "duration_ms": 350}
            except ValueError:
                payload = None
        elif cmd == "pan":
            try:
                deg = round(_clamp(float(val), -95.0, 95.0), 1)
                payload = {"pan": deg, "duration_ms": 400}
            except ValueError:
                payload = None
        elif cmd == "nod":
            payload = {"tilt": -10.0, "gesture": "nod", "duration_ms": 260}
        elif cmd == "shake":
            payload = {"pan": -12.0, "gesture": "shake", "duration_ms": 240}
        elif cmd == "sfx":
            clean_sfx = re.sub(r"[^a-zA-Z0-9_-]", "", val)
            if clean_sfx:
                payload = {"sfx": clean_sfx, "duration_ms": 200}
        elif cmd in ("trick", "spell", "icon", "pupils"):
            payload = eye_tricks.parse_tag(cmd, val)
        elif cmd == "pause":
            try:
                ms = int(_clamp(float(val), 50.0, 2000.0))
                payload = {"pause_ms": ms, "duration_ms": ms}
            except ValueError:
                payload = None

        if payload is not None:
            cues.append(StageCue(tag=m.group(0), offset_ratio=0.0, payload=payload))
            spoken_len_before.append(pos)

    out_parts.append(text[last_idx:])
    spoken = re.sub(r"\s+", " ", "".join(out_parts)).strip()
    total_len = max(1, len(spoken))
    for cue, pos in zip(cues, spoken_len_before):
        cue.offset_ratio = round(min(1.0, max(0.0, pos / total_len)), 3)

    return spoken, cues


def strip_stage_directions(text: str) -> str:
    """Remove all inline stage-direction tags so TTS never speaks them aloud."""
    spoken, _ = parse_stage_directions(text)
    return spoken


async def emit_timed_choreography(
    registry: HubRegistry,
    room_id: str,
    cues: list[StageCue],
    *,
    duration_s: float = 1.0,
    cancel_event: threading.Event | None = None,
    on_emit: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
) -> list[dict[str, Any]]:
    """Emit `choreography` envelopes timed proportionally across `duration_s`."""
    emitted: list[dict[str, Any]] = []
    if not cues:
        return emitted

    ordered = sorted(cues, key=lambda c: c.offset_ratio)
    elapsed_ratio = 0.0
    total_s = max(0.0, float(duration_s))

    for cue in ordered:
        if cancel_event is not None and cancel_event.is_set():
            break
        wait_s = max(0.0, (cue.offset_ratio - elapsed_ratio) * total_s)
        if wait_s > 0:
            await asyncio.sleep(wait_s)
        if cancel_event is not None and cancel_event.is_set():
            break
        elapsed_ratio = cue.offset_ratio
        env = make_envelope("choreography", room_id, cue.payload)
        await registry.send_to_room(room_id, env)
        await registry.broadcast(env, device_types={"magic_mirror", "dashboard"}, exclude_client_id=None)
        if on_emit is not None:
            maybe = on_emit(env)
            if asyncio.iscoroutine(maybe):
                await maybe
        emitted.append(env)

    return emitted
