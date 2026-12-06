"""Multi-client WebSocket device registry keyed by room_id.

Supports multiple rooms and multiple bodies per room (e.g. desk_robot,
magic_mirror, dashboard) simultaneously without collision, tracks active_room
for room-to-room handoff, and keeps backward compatibility with V2 single-robot
flows.
"""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .protocol import make_envelope

DEFAULT_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "desk_robot": ("oled", "servos", "camera", "speaker", "mic"),
    "magic_mirror": ("display", "speaker", "mic"),
    "dashboard": ("display", "touch"),
}


@dataclass
class DeviceClient:
    """One connected body (ESP32 desk_robot, magic_mirror, dashboard, etc.)."""

    client_id: str
    room_id: str
    device_type: str
    capabilities: tuple[str, ...]
    websocket: Any
    peer: str = "?"
    fw: str = ""
    legacy: bool = False
    connected_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)

    def has_capability(self, capability: str) -> bool:
        return capability in self.capabilities

    async def send_json(self, message: dict[str, Any]) -> bool:
        try:
            await self.websocket.send(json.dumps(message))
            return True
        except Exception:
            return False

    async def send_bytes(self, data: bytes) -> bool:
        try:
            await self.websocket.send(data)
            return True
        except Exception:
            return False

    def info(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "room_id": self.room_id,
            "device_type": self.device_type,
            "capabilities": list(self.capabilities),
            "peer": self.peer,
            "fw": self.fw,
            "connected_at": self.connected_at,
            "last_seen": self.last_seen,
        }


class HubRegistry:
    """Thread-safe / asyncio-friendly registry of connected bodies keyed by room_id."""

    def __init__(
        self,
        default_room: str = "default",
        on_active_room_change: Callable[[str | None, str | None], Awaitable[None] | None] | None = None,
    ) -> None:
        self.default_room = default_room
        self.on_active_room_change = on_active_room_change
        self._rooms: dict[str, dict[str, DeviceClient]] = {}
        self._by_ws: dict[Any, DeviceClient] = {}
        self._seq = itertools.count(1)
        self.active_room: str | None = None
        self.previous_room: str | None = None

    def register(
        self,
        websocket: Any,
        room_id: str | None,
        device_type: str = "desk_robot",
        capabilities: list[str] | tuple[str, ...] | None = None,
        peer: str = "?",
        fw: str = "",
        legacy: bool = False,
        client_id: str | None = None,
    ) -> tuple[DeviceClient, list[DeviceClient]]:
        """Register (or upgrade) a client connection without colliding across rooms or devices.

        Returns ``(client, replaced_clients)``. Only an identical rebooting
        ``desk_robot`` (same room_id + same peer, or explicit matching client_id)
        replaces an old stale connection; distinct rooms, device types, and mock
        clients connect simultaneously without collision.
        """
        norm_room = (room_id or self.default_room).strip() or self.default_room
        norm_type = (device_type or "desk_robot").strip() or "desk_robot"
        if capabilities is None:
            caps = DEFAULT_CAPABILITIES.get(norm_type, ())
        else:
            caps = tuple(str(c) for c in capabilities if isinstance(c, str) and c)

        # If this exact websocket already registered (e.g. ESP32 sent V2 `hello`
        # followed by Phase 1 `register`), update it in place.
        existing = self._by_ws.get(websocket)
        if existing is not None:
            old_room = existing.room_id
            if old_room != norm_room:
                self._remove_from_room(existing)
                existing.room_id = norm_room
                self._rooms.setdefault(norm_room, {})[existing.client_id] = existing
                if self.active_room == old_room and not self._rooms.get(old_room):
                    self.active_room = norm_room
            existing.device_type = norm_type
            existing.capabilities = caps
            if fw:
                existing.fw = fw
            existing.legacy = legacy
            existing.last_seen = time.time()
            return existing, []

        replaced: list[DeviceClient] = []
        room_map = self._rooms.setdefault(norm_room, {})

        # Reconnect takeover for a rebooted hardware robot on the same room+peer
        # (or explicit client_id). Different rooms or different mock peers never collide.
        for cid, prev in list(room_map.items()):
            same_id = client_id is not None and cid == client_id
            same_robot_peer = (
                norm_type == "desk_robot"
                and prev.device_type == "desk_robot"
                and peer not in ("", "?")
                and prev.peer == peer
                and client_id is None
            )
            if same_id or same_robot_peer:
                replaced.append(prev)
                room_map.pop(cid, None)
                self._by_ws.pop(prev.websocket, None)

        cid = client_id or f"{norm_room}:{norm_type}:{next(self._seq)}"
        now = time.time()
        client = DeviceClient(
            client_id=cid,
            room_id=norm_room,
            device_type=norm_type,
            capabilities=caps,
            websocket=websocket,
            peer=peer,
            fw=fw,
            legacy=legacy,
            connected_at=now,
            last_seen=now,
        )
        room_map[cid] = client
        self._by_ws[websocket] = client

        if self.active_room is None:
            self.active_room = norm_room

        return client, replaced

    def _remove_from_room(self, client: DeviceClient) -> None:
        room_map = self._rooms.get(client.room_id)
        if room_map is not None:
            room_map.pop(client.client_id, None)
            if not room_map:
                self._rooms.pop(client.room_id, None)

    def unregister(self, websocket: Any) -> DeviceClient | None:
        """Remove a disconnected websocket and re-select active_room if needed."""
        client = self._by_ws.pop(websocket, None)
        if client is None:
            return None
        self._remove_from_room(client)

        if self.active_room == client.room_id and client.room_id not in self._rooms:
            self.previous_room = self.active_room
            self.active_room = self._pick_fallback_room()
        return client

    def _pick_fallback_room(self) -> str | None:
        for room_id, clients in self._rooms.items():
            if any(c.device_type == "desk_robot" for c in clients.values()):
                return room_id
        return next(iter(self._rooms), None)

    def touch(self, websocket: Any) -> None:
        client = self._by_ws.get(websocket)
        if client is not None:
            client.last_seen = time.time()

    def get_by_ws(self, websocket: Any) -> DeviceClient | None:
        return self._by_ws.get(websocket)

    def room_clients(self, room_id: str) -> list[DeviceClient]:
        return list(self._rooms.get(room_id, {}).values())

    def rooms(self) -> list[str]:
        return list(self._rooms.keys())

    def all_clients(self) -> list[DeviceClient]:
        return list(self._by_ws.values())

    def set_active_room(self, room_id: str) -> bool:
        """Switch active_room for room-to-room handoff. Returns True if changed."""
        if not room_id or room_id == self.active_room:
            return False
        self.previous_room = self.active_room
        self.active_room = room_id
        return True

    def active_robot(self) -> DeviceClient | None:
        """Return the active room's desk_robot, falling back to any connected desk_robot."""
        if self.active_room:
            for c in self.room_clients(self.active_room):
                if c.device_type == "desk_robot":
                    return c
        for c in self._by_ws.values():
            if c.device_type == "desk_robot":
                return c
        return None

    def primary_client(self, room_id: str | None = None, capability: str | None = None) -> DeviceClient | None:
        """Pick the best body for a room (preferring desk_robot, filtered by capability)."""
        target_room = room_id or self.active_room
        candidates = self.room_clients(target_room) if target_room else []
        if capability:
            candidates = [c for c in candidates if c.has_capability(capability)]
        if not candidates:
            return None
        for c in candidates:
            if c.device_type == "desk_robot":
                return c
        return candidates[0]

    async def send_to_room(
        self,
        room_id: str,
        message: dict[str, Any],
        capability: str | None = None,
    ) -> int:
        """Send JSON message to all matching bodies in `room_id`. Returns send count."""
        sent = 0
        for client in self.room_clients(room_id):
            if capability and not client.has_capability(capability):
                continue
            if await client.send_json(message):
                sent += 1
        return sent

    async def send_to_active(
        self,
        message: dict[str, Any],
        capability: str | None = None,
    ) -> int:
        if not self.active_room:
            return 0
        return await self.send_to_room(self.active_room, message, capability=capability)

    async def broadcast(
        self,
        message: dict[str, Any],
        device_types: set[str] | None = None,
        exclude_client_id: str | None = None,
    ) -> int:
        sent = 0
        for client in self.all_clients():
            if exclude_client_id and client.client_id == exclude_client_id:
                continue
            if device_types is not None and client.device_type not in device_types:
                continue
            if await client.send_json(message):
                sent += 1
        return sent

    async def broadcast_state_sync(self, extra: dict[str, Any] | None = None) -> int:
        """Push state_sync envelope with active_room and connected rooms to clients."""
        payload: dict[str, Any] = {
            "active_room": self.active_room,
            "previous_room": self.previous_room,
            "rooms": self.rooms(),
        }   # timers and tasks only when the caller has them: an empty list here would wipe the screens' lists
        if extra:
            payload.update(extra)
        env = make_envelope("state_sync", self.active_room or self.default_room, payload)
        return await self.broadcast(env)

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "active_room": self.active_room,
            "previous_room": self.previous_room,
            "rooms": {
                room_id: [c.info() for c in clients.values()]
                for room_id, clients in self._rooms.items()
            },
            "client_count": len(self._by_ws),
        }
