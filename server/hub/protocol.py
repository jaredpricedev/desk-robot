"""Section 4 WebSocket JSON envelope helpers with V2 legacy compatibility.

Envelope format:
    {"type": "...", "room_id": "...", "ts": 1700000000.0, "payload": {...}}
"""

from __future__ import annotations

import json
import time
from typing import Any


def make_envelope(
    msg_type: str,
    room_id: str,
    payload: dict[str, Any] | None = None,
    ts: float | None = None,
) -> dict[str, Any]:
    """Build a standard Hub <-> Body JSON envelope."""
    return {
        "type": msg_type,
        "room_id": room_id,
        "ts": time.time() if ts is None else float(ts),
        "payload": dict(payload) if payload is not None else {},
    }


def encode_envelope(
    msg_type: str,
    room_id: str,
    payload: dict[str, Any] | None = None,
    ts: float | None = None,
) -> str:
    """Serialize a standard Hub <-> Body envelope to JSON text."""
    return json.dumps(make_envelope(msg_type, room_id, payload, ts=ts))


def parse_message(raw: str | dict[str, Any]) -> tuple[str, str, dict[str, Any], dict[str, Any]] | None:
    """Parse either a Section 4 envelope or a flat V2 JSON message.

    Returns ``(msg_type, room_id, payload, raw_dict)`` or ``None`` if invalid.
    """
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
    elif isinstance(raw, dict):
        data = raw
    else:
        return None

    if not isinstance(data, dict):
        return None

    msg_type = data.get("type")
    if not isinstance(msg_type, str) or not msg_type:
        return None

    raw_payload = data.get("payload")
    if isinstance(raw_payload, dict):
        payload = dict(raw_payload)
    else:
        payload = {k: v for k, v in data.items() if k not in ("type", "room_id", "ts")}

    room_id = data.get("room_id")
    if not isinstance(room_id, str) or not room_id.strip():
        p_room = payload.get("room_id")
        room_id = p_room.strip() if isinstance(p_room, str) and p_room.strip() else ""
    else:
        room_id = room_id.strip()

    return msg_type, room_id, payload, data


def extract_token(raw_dict: dict[str, Any], payload: dict[str, Any]) -> str:
    """Return authentication token from either top-level message or payload."""
    tok = raw_dict.get("token")
    if isinstance(tok, str) and tok:
        return tok
    p_tok = payload.get("token")
    if isinstance(p_tok, str) and p_tok:
        return p_tok
    return ""
