"""Controlled proactive triggers with cooldown windows and per-room mute switches."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

DEFAULT_COOLDOWNS: dict[str, float] = {
    "wave": 60.0,
    "phone_detected": 30.0,
    "person_entered": 300.0,
    "room_reentry": 300.0,
    "show_and_tell": 5.0,
}

DEFAULT_PROMPTS: dict[str, str] = {
    "wave": "(Your human just waved at you. Give a brief, warm in-character greeting with [emo:happy] [nod].)",
    "phone_detected": "(Focus mode caught your human picking up their phone. Give one short, playful callout with [emo:skeptical].)",
    "person_entered": "(Someone just walked back into a quiet room. Deliver one brief, witty welcome-back one-liner with [emo:curious].)",
    "room_reentry": "(Your human re-entered the room after being away. Give a quick one-liner greeting.)",
}


class ProactiveTriggerEngine:
    """Guards proactive reactions with per-(room, trigger) cooldowns and per-room mute."""

    def __init__(self, cooldowns: dict[str, float] | None = None) -> None:
        self.cooldowns: dict[str, float] = dict(DEFAULT_COOLDOWNS)
        if cooldowns:
            self.cooldowns.update(cooldowns)
        self._muted_rooms: set[str] = set()
        self._last_fired: dict[tuple[str, str], float] = {}

    def mute_room(self, room_id: str, muted: bool = True) -> None:
        rid = (room_id or "default").strip()
        if muted:
            self._muted_rooms.add(rid)
        else:
            self._muted_rooms.discard(rid)

    def is_muted(self, room_id: str) -> bool:
        return (room_id or "default").strip() in self._muted_rooms

    def muted_rooms(self) -> list[str]:
        return sorted(self._muted_rooms)

    def cooldown_remaining(self, room_id: str, trigger: str, *, now: float | None = None) -> float:
        t = time.monotonic() if now is None else float(now)
        key = ((room_id or "default").strip(), trigger.lower().strip())
        last = self._last_fired.get(key)
        if last is None:
            return 0.0
        window = self.cooldowns.get(key[1], 60.0)
        return max(0.0, window - (t - last))

    def should_fire(self, room_id: str, trigger: str, *, now: float | None = None) -> tuple[bool, str]:
        rid = (room_id or "default").strip()
        if self.is_muted(rid):
            return False, "room_muted"
        rem = self.cooldown_remaining(rid, trigger, now=now)
        if rem > 0.0:
            return False, "cooldown_active"
        return True, "ok"

    def record_fired(self, room_id: str, trigger: str, *, now: float | None = None) -> None:
        t = time.monotonic() if now is None else float(now)
        key = ((room_id or "default").strip(), trigger.lower().strip())
        self._last_fired[key] = t

    async def handle_trigger(
        self,
        room_id: str,
        trigger: str,
        *,
        handler: Callable[[str, str, str], Awaitable[Any] | Any] | None = None,
        now: float | None = None,
        extra_context: str = "",
    ) -> dict[str, Any]:
        """Evaluate mute + cooldown and invoke `handler(room_id, trigger, prompt)` if permitted."""
        rid = (room_id or "default").strip()
        trig = trigger.lower().strip()
        ok, reason = self.should_fire(rid, trig, now=now)
        if not ok:
            return {
                "fired": False,
                "reason": reason,
                "room_id": rid,
                "trigger": trig,
                "cooldown_remaining_s": round(self.cooldown_remaining(rid, trig, now=now), 2),
            }

        self.record_fired(rid, trig, now=now)
        prompt = DEFAULT_PROMPTS.get(trig, f"(Proactive event '{trig}' in {rid}. React briefly in character.)")
        if extra_context:
            prompt = f"{prompt} {extra_context}"

        result = None
        if handler is not None:
            res = handler(rid, trig, prompt)
            result = await res if asyncio.iscoroutine(res) else res

        return {
            "fired": True,
            "reason": "ok",
            "room_id": rid,
            "trigger": trig,
            "prompt": prompt,
            "result": result,
        }
