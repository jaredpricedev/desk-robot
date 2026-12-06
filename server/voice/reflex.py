"""Immediate local reflexes fired on `vad_end` before LLM completion (<100ms)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from hub.protocol import make_envelope
from hub.registry import HubRegistry


@dataclass
class ReflexConfig:
    emo: str = "thinking"
    tilt: float = 10.0
    sfx: str = "chirp_01"


class ReflexDispatcher:
    """Dispatches a `reflex` envelope immediately upon `vad_end`."""

    def __init__(self, registry: HubRegistry, default: ReflexConfig | None = None) -> None:
        self.registry = registry
        self.default = default or ReflexConfig()
        self.last_dispatched_at: float = 0.0
        self.last_latency_ms: float = 0.0

    async def dispatch_vad_end(
        self,
        room_id: str | None = None,
        *,
        emo: str | None = None,
        tilt: float | None = None,
        sfx: str | None = None,
        v: int | None = None,
    ) -> tuple[dict[str, Any], float]:
        """Emit a `reflex` frame to the target (or active) room immediately.

        Returns ``(envelope, elapsed_ms)``. Legacy V2 clients (pre-Phase 1)
        also receive flat ``emotion`` and ``tilt`` messages so they still react.
        """
        t0 = time.perf_counter()
        target_room = room_id or self.registry.active_room or self.registry.default_room
        payload = {
            "emo": self.default.emo if emo is None else emo,
            "tilt": self.default.tilt if tilt is None else tilt,
            "sfx": self.default.sfx if sfx is None else sfx,
        }
        if v is not None:
            payload["v"] = int(v)   # which of the emotion's looks (the brain picks; faces.py variants)
        envelope = make_envelope("reflex", target_room, payload)

        clients = self.registry.room_clients(target_room)
        for client in clients:
            await client.send_json(envelope)
            if client.legacy:
                await client.send_json({"type": "emotion", "name": payload["emo"],
                                        **({"v": payload["v"]} if "v" in payload else {})})
                if isinstance(payload["tilt"], (int, float)):
                    await client.send_json({"type": "tilt", "deg": payload["tilt"]})

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.last_dispatched_at = time.time()
        self.last_latency_ms = elapsed_ms
        return envelope, elapsed_ms
