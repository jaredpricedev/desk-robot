"""Shared multi-room timer manager with room-to-room handoff."""

from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


def format_duration(seconds: float) -> str:
    """Human-readable duration ('5 minutes', '1 hour and 15 minutes', '30 seconds')."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    if secs or not parts:
        parts.append(f"{secs} second" + ("s" if secs != 1 else ""))
    if len(parts) == 1:
        return parts[0]
    return " and ".join(parts) if len(parts) == 2 else f"{parts[0]}, {parts[1]}, and {parts[2]}"


@dataclass
class TimerRecord:
    timer_id: str
    label: str
    duration_s: float
    started_at: float
    ends_at: float
    created_room: str
    target_room: str
    fired: bool = False
    cancelled: bool = False

    @property
    def active(self) -> bool:
        return not self.fired and not self.cancelled

    def remaining_s(self, now: float | None = None) -> float:
        t = time.time() if now is None else now
        return max(0.0, self.ends_at - t)

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        return {
            "timer_id": self.timer_id,
            "label": self.label,
            "duration_s": self.duration_s,
            "remaining_s": round(self.remaining_s(now), 1),
            "ends_at": self.ends_at,
            "created_room": self.created_room,
            "target_room": self.target_room,
            "fired": self.fired,
            "cancelled": self.cancelled,
        }


class TimerManager:
    """Manages countdown timers and hands them off across rooms as active_room changes."""

    def __init__(
        self,
        *,
        on_fire: Callable[[TimerRecord, str], Awaitable[None] | None] | None = None,
        on_change: Callable[[list[dict[str, Any]]], Awaitable[None] | None] | None = None,
        on_start: Callable[[TimerRecord], Awaitable[None] | None] | None = None,
        active_room_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self.on_fire = on_fire
        self.on_change = on_change
        self.on_start = on_start
        self.active_room_provider = active_room_provider
        self._seq = itertools.count(1)
        self._timers: dict[str, TimerRecord] = {}
        self._tasks: dict[str, Any] = {}   # asyncio.Task, or a concurrent Future when started from another thread
        # The brain's event loop. The model's tools run in a worker thread with no loop of their own: a timer
        # started there is handed to this one, or it would never ring.
        self.loop: asyncio.AbstractEventLoop | None = None

    def _spawn(self, coro: Any) -> Any:
        """Run a coroutine on the brain's loop, from it or from another thread. None if there's no loop (tests)."""
        try:
            return asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            pass
        if self.loop is not None and self.loop.is_running():
            return asyncio.run_coroutine_threadsafe(coro, self.loop)
        coro.close()
        return None

    def start_timer(
        self,
        duration_s: float,
        *,
        label: str = "",
        room_id: str = "default",
    ) -> TimerRecord:
        dur = max(1.0, float(duration_s))
        now = time.time()
        tid = f"timer_{next(self._seq)}"
        clean_label = label.strip() or f"{format_duration(dur)} timer"
        room = room_id or "default"
        rec = TimerRecord(
            timer_id=tid,
            label=clean_label,
            duration_s=dur,
            started_at=now,
            ends_at=now + dur,
            created_room=room,
            target_room=room,
        )
        self._timers[tid] = rec
        self._schedule(rec)
        self._notify_change()
        self._notify_start(rec)
        return rec

    def _notify_start(self, rec: TimerRecord) -> None:
        if self.on_start is None:
            return
        maybe = self.on_start(rec)
        if asyncio.iscoroutine(maybe):
            self._spawn(maybe)   # no loop running (tests): nothing to show it on

    def _schedule(self, rec: TimerRecord) -> None:
        task = self._spawn(self._wait_and_fire(rec))
        if task is not None:
            self._tasks[rec.timer_id] = task

    async def _wait_and_fire(self, rec: TimerRecord) -> None:
        try:
            delay = max(0.0, rec.ends_at - time.time())
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if not rec.active:
            return
        rec.fired = True
        self._tasks.pop(rec.timer_id, None)
        fire_room = self.resolve_fire_room(rec)
        rec.target_room = fire_room
        if self.on_fire is not None:
            maybe = self.on_fire(rec, fire_room)
            if asyncio.iscoroutine(maybe):
                await maybe
        self._notify_change()

    def resolve_fire_room(self, rec: TimerRecord) -> str:
        """Deliver timer alert to the user's current active_room (room-to-room handoff)."""
        if self.active_room_provider is not None:
            current = self.active_room_provider()
            if current:
                return current
        return rec.target_room or rec.created_room

    def handoff_room(self, new_room_id: str) -> list[TimerRecord]:
        """Re-target all active timers when the user moves to `new_room_id`."""
        if not new_room_id:
            return []
        moved: list[TimerRecord] = []
        for rec in self._timers.values():
            if rec.active and rec.target_room != new_room_id:
                rec.target_room = new_room_id
                moved.append(rec)
        if moved:
            self._notify_change()
        return moved

    def cancel_timer(self, *, label: str | None = None, timer_id: str | None = None) -> list[TimerRecord]:
        cancelled: list[TimerRecord] = []
        needle = (label or "").strip().lower()
        for rec in list(self._timers.values()):
            if not rec.active:
                continue
            if timer_id and rec.timer_id != timer_id:
                continue
            if needle and needle not in rec.label.lower():
                continue
            rec.cancelled = True
            task = self._tasks.pop(rec.timer_id, None)
            if task is not None and not task.done():
                task.cancel()
            cancelled.append(rec)
        if cancelled:
            self._notify_change()
        return cancelled

    def active_timers(self) -> list[TimerRecord]:
        return sorted((t for t in self._timers.values() if t.active), key=lambda t: t.ends_at)

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.time()
        return [t.to_dict(now) for t in self.active_timers()]

    def _notify_change(self) -> None:
        if self.on_change is None:
            return
        snap = self.snapshot()
        maybe = self.on_change(snap)
        if asyncio.iscoroutine(maybe):
            self._spawn(maybe)

    def shutdown(self) -> None:
        for task in self._tasks.values():
            if not task.done():
                task.cancel()
        self._tasks.clear()
