"""Home Assistant mmWave / motion presence manager for waking mirrors and sleeping idle rooms."""

from __future__ import annotations

import asyncio

import json
import os
import time
from dataclasses import dataclass
from typing import Any

from .protocol import make_envelope
from .registry import HubRegistry


def parse_presence_sensor_map(raw: str | None = None) -> dict[str, str]:
    """Parse HA_PRESENCE_SENSORS env var: JSON '{"binary_sensor.office_mmwave": "office"}' or 'entity=room,...'."""
    text = (raw if raw is not None else os.environ.get("HA_PRESENCE_SENSORS", "")).strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return {str(k).strip(): str(v).strip() for k, v in data.items() if k and v}
        except json.JSONDecodeError:
            return {}
    out: dict[str, str] = {}
    for pair in text.split(","):
        if "=" in pair:
            entity, room = pair.split("=", 1)
            if entity.strip() and room.strip():
                out[entity.strip()] = room.strip()
    return out


@dataclass
class RoomPresence:
    room_id: str
    occupied: bool = True
    asleep: bool = False
    last_motion_at: float = 0.0
    vacated_at: float = 0.0
    sensor_entity: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "occupied": self.occupied,
            "asleep": self.asleep,
            "last_motion_at": self.last_motion_at,
            "sensor_entity": self.sensor_entity,
        }


class PresenceManager:
    """Tracks per-room occupancy from HA mmWave/motion sensors to wake mirrors and sleep idle rooms."""

    def __init__(
        self,
        registry: HubRegistry,
        *,
        sensor_map: dict[str, str] | None = None,
        idle_sleep_s: float = 300.0,
        handoff_on_presence: bool = True,
    ) -> None:
        self.registry = registry
        self.sensor_map: dict[str, str] = dict(sensor_map) if sensor_map is not None else parse_presence_sensor_map()
        self.idle_sleep_s = max(1.0, float(idle_sleep_s))
        self.handoff_on_presence = handoff_on_presence
        self._rooms: dict[str, RoomPresence] = {}

    def _get(self, room_id: str, sensor_entity: str = "") -> RoomPresence:
        st = self._rooms.get(room_id)
        if st is None:
            now = time.time()
            st = RoomPresence(room_id=room_id, occupied=False, asleep=True, last_motion_at=0.0, vacated_at=now, sensor_entity=sensor_entity)
            self._rooms[room_id] = st
        elif sensor_entity and not st.sensor_entity:
            st.sensor_entity = sensor_entity
        return st

    async def update_presence(
        self,
        room_id: str,
        occupied: bool,
        *,
        sensor_entity: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Apply an occupancy reading; wakes sleeping rooms on motion and marks vacated time when clear."""
        t = time.time() if now is None else float(now)
        st = self._get(room_id, sensor_entity=sensor_entity)
        changed = (st.occupied != occupied)
        woke = False

        if occupied:
            st.occupied = True
            st.last_motion_at = t
            st.vacated_at = 0.0
            if st.asleep:
                st.asleep = False
                woke = True
                changed = True
                await self.registry.send_to_room(
                    room_id,
                    make_envelope("choreography", room_id, {"emo": "neutral", "asleep": False, "reason": "presence_detected"}),
                )
            if self.handoff_on_presence and room_id in self.registry.rooms():
                self.registry.set_active_room(room_id)
        else:
            if st.occupied or st.vacated_at == 0.0:
                st.vacated_at = t
            st.occupied = False

        if changed or woke:
            await self.registry.broadcast_state_sync({"presence": self.snapshot()})
        return {"room_id": room_id, "occupied": st.occupied, "asleep": st.asleep, "woke": woke, "changed": changed}

    async def check_idle_rooms(self, now: float | None = None) -> list[str]:
        """Put unoccupied rooms to sleep once they exceed `idle_sleep_s`."""
        t = time.time() if now is None else float(now)
        slept: list[str] = []
        for room_id, st in self._rooms.items():
            if not st.occupied and not st.asleep and st.vacated_at > 0 and (t - st.vacated_at) >= self.idle_sleep_s:
                st.asleep = True
                slept.append(room_id)
                await self.registry.send_to_room(
                    room_id,
                    make_envelope("choreography", room_id, {"emo": "sleepy", "asleep": True, "reason": "room_idle"}),
                )
        if slept:
            await self.registry.broadcast_state_sync({"presence": self.snapshot()})
        return slept

    async def poll_home_assistant(self, ha_client: Any, *, now: float | None = None) -> list[dict[str, Any]]:
        """Poll configured Home Assistant binary_sensor entities and update room presence."""
        if not self.sensor_map or not getattr(ha_client, "configured", False):
            return []
        results: list[dict[str, Any]] = []
        for entity_id, room_id in self.sensor_map.items():
            res = await asyncio.to_thread(ha_client.get_state, entity_id)   # off the event loop
            if not res.get("ok"):
                continue
            state_obj = res.get("state") or {}
            state_val = str(state_obj.get("state", "")).lower()
            if state_val in ("on", "home", "detected", "occupied"):
                results.append(await self.update_presence(room_id, True, sensor_entity=entity_id, now=now))
            elif state_val in ("off", "not_home", "clear", "unoccupied"):
                results.append(await self.update_presence(room_id, False, sensor_entity=entity_id, now=now))
        await self.check_idle_rooms(now=now)
        return results

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {rid: st.to_dict() for rid, st in self._rooms.items()}
