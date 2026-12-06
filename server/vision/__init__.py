"""Whole-Home Companion Vision, Recognition, Proactive Triggers & Guest Modes (Phase 4)."""

from .guest_modes import GUEST_MODES, ActiveGuestSession, GuestModeManager
from .proactive import DEFAULT_COOLDOWNS, DEFAULT_PROMPTS, ProactiveTriggerEngine
from .recognition import IdentityRecognizer, RecognitionResult, lightweight_embedding, normalize_vector
from .show_and_tell import ShowAndTellPipeline, ShowAndTellResult

__all__ = [
    "ActiveGuestSession",
    "DEFAULT_COOLDOWNS",
    "DEFAULT_PROMPTS",
    "GUEST_MODES",
    "GuestModeManager",
    "IdentityRecognizer",
    "ProactiveTriggerEngine",
    "RecognitionResult",
    "ShowAndTellPipeline",
    "ShowAndTellResult",
    "lightweight_embedding",
    "normalize_vector",
]
