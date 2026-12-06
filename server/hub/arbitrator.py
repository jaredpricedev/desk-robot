"""300ms multi-room wake-word arbitration.

When one or more rooms report `wake_detected` with `rms` and `snr`, the
arbitrator collects contenders over a short window (default 300 ms), grants
only the highest-SNR (tie-broken by RMS, then earliest arrival) client with
`wake_grant`, sends `wake_cancel` to all other contenders, and updates
`registry.active_room` for room-to-room handoff.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .protocol import make_envelope
from .registry import DeviceClient, HubRegistry


@dataclass
class WakeCandidate:
    client: DeviceClient
    room_id: str
    rms: float
    snr: float
    received_at: float

    def score(self) -> tuple[float, float, float]:
        """Higher SNR wins; tie-break on higher RMS, then earlier arrival."""
        return (self.snr, self.rms, -self.received_at)


@dataclass
class ArbitrationResult:
    winner: WakeCandidate
    losers: list[WakeCandidate]
    elapsed_ms: float


class WakeArbitrator:
    """Collects `wake_detected` events for `window_ms` and grants one winner."""

    def __init__(
        self,
        registry: HubRegistry,
        window_ms: float = 300.0,
        on_result: Callable[[ArbitrationResult], Awaitable[None] | None] | None = None,
    ) -> None:
        self.registry = registry
        self.window_s = max(0.01, float(window_ms) / 1000.0)
        self.on_result = on_result
        self._candidates: dict[str, WakeCandidate] = {}
        self._round_started_at: float = 0.0
        self._timer_task: asyncio.Task[ArbitrationResult | None] | None = None
        self._round_done: asyncio.Future[ArbitrationResult] | None = None

    @property
    def active(self) -> bool:
        return self._timer_task is not None and not self._timer_task.done()

    def submit(
        self,
        client: DeviceClient,
        rms: float = 0.0,
        snr: float = 0.0,
    ) -> asyncio.Future[ArbitrationResult]:
        """Submit a `wake_detected` candidate; starts a 300 ms window if none is open."""
        now = time.monotonic()
        cand = WakeCandidate(
            client=client,
            room_id=client.room_id,
            rms=float(rms),
            snr=float(snr),
            received_at=now,
        )
        prev = self._candidates.get(client.client_id)
        if prev is None or cand.score() > prev.score():
            self._candidates[client.client_id] = cand

        if not self.active:
            self._round_started_at = now
            loop = asyncio.get_running_loop()
            self._round_done = loop.create_future()
            self._timer_task = asyncio.create_task(self._wait_and_resolve())

        assert self._round_done is not None
        return self._round_done

    async def _wait_and_resolve(self) -> ArbitrationResult | None:
        try:
            await asyncio.sleep(self.window_s)
        except asyncio.CancelledError:
            return None
        return await self._resolve()

    async def _resolve(self) -> ArbitrationResult | None:
        candidates = list(self._candidates.values())
        started = self._round_started_at
        fut = self._round_done
        self._candidates.clear()
        self._round_started_at = 0.0
        self._timer_task = None
        self._round_done = None

        if not candidates:
            return None

        ranked = sorted(candidates, key=lambda c: c.score(), reverse=True)
        winner = ranked[0]
        losers = ranked[1:]
        elapsed_ms = (time.monotonic() - started) * 1000.0

        self.registry.set_active_room(winner.room_id)

        grant_env = make_envelope(
            "wake_grant",
            winner.room_id,
            {
                "client_id": winner.client.client_id,
                "active_room": winner.room_id,
                "rms": winner.rms,
                "snr": winner.snr,
            },
        )
        await winner.client.send_json(grant_env)

        for loser in losers:
            cancel_env = make_envelope(
                "wake_cancel",
                loser.room_id,
                {
                    "client_id": loser.client.client_id,
                    "winner_room": winner.room_id,
                    "reason": "arbitration_lost",
                },
            )
            await loser.client.send_json(cancel_env)

        await self.registry.broadcast_state_sync()

        result = ArbitrationResult(winner=winner, losers=losers, elapsed_ms=elapsed_ms)
        if self.on_result is not None:
            maybe = self.on_result(result)
            if asyncio.iscoroutine(maybe):
                await maybe
        if fut is not None and not fut.done():
            fut.set_result(result)
        return result

    def cancel(self) -> None:
        if self._timer_task is not None and not self._timer_task.done():
            self._timer_task.cancel()
        if self._round_done is not None and not self._round_done.done():
            self._round_done.cancel()
        self._candidates.clear()
        self._timer_task = None
        self._round_done = None
