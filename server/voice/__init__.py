"""Whole-Home Companion Voice: <100ms local reflexes, streaming backends, and barge-in abort."""

from .pipeline import (
    BargeInController,
    CascadedStreamingBackend,
    RealtimeS2SBackend,
    VoiceBackend,
    VoiceChunk,
    create_voice_backend,
)
from .reflex import ReflexConfig, ReflexDispatcher

__all__ = [
    "BargeInController",
    "CascadedStreamingBackend",
    "RealtimeS2SBackend",
    "ReflexConfig",
    "ReflexDispatcher",
    "VoiceBackend",
    "VoiceChunk",
    "create_voice_backend",
]
