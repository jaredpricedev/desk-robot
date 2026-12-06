"""Whole-Home Companion Hub: multi-client WS registry, protocol envelopes, and wake arbitration."""

from .arbitrator import ArbitrationResult, WakeArbitrator, WakeCandidate
from .presence import PresenceManager, RoomPresence, parse_presence_sensor_map
from .protocol import encode_envelope, extract_token, make_envelope, parse_message
from .registry import DEFAULT_CAPABILITIES, DeviceClient, HubRegistry

__all__ = [
    "ArbitrationResult",
    "DEFAULT_CAPABILITIES",
    "DeviceClient",
    "HubRegistry",
    "PresenceManager",
    "RoomPresence",
    "WakeArbitrator",
    "WakeCandidate",
    "encode_envelope",
    "extract_token",
    "make_envelope",
    "parse_message",
    "parse_presence_sensor_map",
]
