"""Streaming voice pipeline, pluggable realtime S2S backend, and barge-in abort controller."""

from __future__ import annotations

import asyncio
import itertools
import os
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from hub.protocol import make_envelope
from hub.registry import HubRegistry


@dataclass
class VoiceChunk:
    """One streamed audio chunk (or sentence boundary marker) from a VoiceBackend."""

    pcm: bytes
    sentence: str | None = None
    is_break: bool = False


class BargeInController:
    """Coordinates immediate `abort_audio` dispatch and active playback cancellation."""

    def __init__(self, registry: HubRegistry) -> None:
        self.registry = registry
        self._seq = itertools.count(1)
        self._active_token: int | None = None
        self._active_room: str | None = None
        self._abort_cb: Callable[[], Any] | None = None
        self.abort_count: int = 0

    @property
    def playing(self) -> bool:
        return self._active_token is not None

    def register_playback(self, abort_cb: Callable[[], Any], room_id: str | None = None) -> int:
        """Register the currently playing reply so barge-in can stop it immediately."""
        token = next(self._seq)
        self._active_token = token
        self._active_room = room_id or self.registry.active_room or self.registry.default_room
        self._abort_cb = abort_cb
        return token

    def clear_playback(self, token: int) -> None:
        if self._active_token == token:
            self._active_token = None
            self._active_room = None
            self._abort_cb = None

    async def handle_barge_in(
        self,
        room_id: str | None = None,
        reason: str = "barge_in",
    ) -> dict[str, Any]:
        """Stop active playback immediately and send `abort_audio` to the room."""
        t0 = time.perf_counter()
        target_room = room_id or self._active_room or self.registry.active_room or self.registry.default_room
        aborted = False

        cb = self._abort_cb
        if cb is not None:
            aborted = True
            self._active_token = None
            self._active_room = None
            self._abort_cb = None
            res = cb()
            if asyncio.iscoroutine(res):
                await res

        env = make_envelope("abort_audio", target_room, {"reason": reason})
        notified = await self.registry.send_to_room(target_room, env)
        if notified == 0 and self.registry.active_room and self.registry.active_room != target_room:
            notified = await self.registry.send_to_room(self.registry.active_room, env)

        self.abort_count += 1
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "aborted": aborted,
            "room_id": target_room,
            "notified": notified,
            "elapsed_ms": elapsed_ms,
        }


class VoiceBackend(ABC):
    """Pluggable backend interface for streaming LLM->TTS or Realtime S2S."""

    name: str = "base"

    @abstractmethod
    def stream_reply(
        self,
        question: str,
        *,
        jpeg: bytes | None = None,
        on_emotion: Callable[[str], None] | None = None,
        on_sentence: Callable[[str], None] | None = None,
        cancelled: threading.Event | None = None,
        camera_wanted: bool = False,
        notes: str = "",
        passive: bool = False,
    ) -> Iterator[VoiceChunk]:
        """Yield 16 kHz mono s16le PCM chunks as they are generated."""

    @abstractmethod
    def stream_text(
        self,
        text: str,
        *,
        cancelled: threading.Event | None = None,
    ) -> Iterator[bytes]:
        """Yield 16 kHz mono s16le PCM chunks for fixed text."""


class CascadedStreamingBackend(VoiceBackend):
    """Default backend: streaming LLM sentences -> streaming TTS PCM chunks."""

    name = "cascaded"

    def __init__(
        self,
        brain: Any | None = None,
        tts_stream: Callable[..., Iterator[bytes]] | None = None,
        leveler_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.brain = brain
        self.tts_stream = tts_stream
        self.leveler_factory = leveler_factory

    def stream_text(
        self,
        text: str,
        *,
        cancelled: threading.Event | None = None,
    ) -> Iterator[bytes]:
        if self.tts_stream is None:
            return
        cancel = cancelled or threading.Event()
        leveler = self.leveler_factory() if self.leveler_factory is not None else None
        gen = self.tts_stream(text, leveler) if leveler is not None else self.tts_stream(text)
        for chunk in gen:
            if cancel.is_set():
                break
            if chunk:
                yield chunk

    def stream_reply(
        self,
        question: str,
        *,
        jpeg: bytes | None = None,
        on_emotion: Callable[[str], None] | None = None,
        on_sentence: Callable[[str], None] | None = None,
        cancelled: threading.Event | None = None,
        camera_wanted: bool = False,
        notes: str = "",
        passive: bool = False,
    ) -> Iterator[VoiceChunk]:
        if self.brain is None:
            return
        cancel = cancelled or threading.Event()
        leveler = self.leveler_factory() if self.leveler_factory is not None else None
        gen = self.brain.reply(
            question,
            jpeg,
            on_emotion=on_emotion,
            cancelled=cancel,
            camera_wanted=camera_wanted,
            notes=notes,
            passive=passive,
        )
        try:
            for sentence in gen:
                if cancel.is_set():
                    break
                if on_sentence is not None:
                    on_sentence(sentence)
                if self.tts_stream is not None:
                    stream = (
                        self.tts_stream(sentence, leveler)
                        if leveler is not None
                        else self.tts_stream(sentence)
                    )
                    for pcm in stream:
                        if cancel.is_set():
                            break
                        if pcm:
                            yield VoiceChunk(pcm=pcm, sentence=sentence)
                if not cancel.is_set():
                    yield VoiceChunk(pcm=b"", sentence=sentence, is_break=True)
        finally:
            gen.close()


class RealtimeS2SBackend(VoiceBackend):
    """Pluggable Realtime Speech-to-Speech backend (OpenAI Realtime / Gemini Live).

    Credentials stay in environment variables (REALTIME_S2S_URL,
    REALTIME_S2S_MODEL, REALTIME_S2S_API_KEY) — never hardcoded. If a custom
    `transport` callable is provided it is invoked directly; otherwise, when
    unconfigured, it safely delegates to `fallback` so the server stays runnable.
    """

    name = "realtime"

    def __init__(
        self,
        *,
        url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        transport: Callable[..., Iterator[VoiceChunk]] | None = None,
        fallback: VoiceBackend | None = None,
    ) -> None:
        self.url = url if url is not None else os.environ.get("REALTIME_S2S_URL", "")
        self.model = model if model is not None else os.environ.get("REALTIME_S2S_MODEL", "")
        self.api_key = api_key if api_key is not None else os.environ.get("REALTIME_S2S_API_KEY", "")
        self.transport = transport
        self.fallback = fallback

    @property
    def configured(self) -> bool:
        return self.transport is not None or bool(self.url and self.api_key)

    def stream_text(
        self,
        text: str,
        *,
        cancelled: threading.Event | None = None,
    ) -> Iterator[bytes]:
        if self.fallback is not None:
            yield from self.fallback.stream_text(text, cancelled=cancelled)

    def stream_reply(
        self,
        question: str,
        *,
        jpeg: bytes | None = None,
        on_emotion: Callable[[str], None] | None = None,
        on_sentence: Callable[[str], None] | None = None,
        cancelled: threading.Event | None = None,
        camera_wanted: bool = False,
        notes: str = "",
        passive: bool = False,
    ) -> Iterator[VoiceChunk]:
        cancel = cancelled or threading.Event()
        if self.transport is not None:
            for chunk in self.transport(
                question,
                jpeg=jpeg,
                on_emotion=on_emotion,
                on_sentence=on_sentence,
                cancelled=cancel,
                camera_wanted=camera_wanted,
                notes=notes,
                passive=passive,
            ):
                if cancel.is_set():
                    break
                yield chunk
            return

        if self.fallback is not None:
            yield from self.fallback.stream_reply(
                question,
                jpeg=jpeg,
                on_emotion=on_emotion,
                on_sentence=on_sentence,
                cancelled=cancel,
                camera_wanted=camera_wanted,
                notes=notes,
                passive=passive,
            )


def create_voice_backend(
    backend_name: str,
    *,
    brain: Any | None = None,
    tts_stream: Callable[..., Iterator[bytes]] | None = None,
    leveler_factory: Callable[[], Any] | None = None,
    realtime_transport: Callable[..., Iterator[VoiceChunk]] | None = None,
) -> VoiceBackend:
    """Build the configured streaming voice backend (`cascaded` or `realtime`)."""
    cascaded = CascadedStreamingBackend(
        brain=brain,
        tts_stream=tts_stream,
        leveler_factory=leveler_factory,
    )
    kind = (backend_name or "cascaded").strip().lower()
    if kind in ("realtime", "s2s", "realtime_s2s"):
        return RealtimeS2SBackend(transport=realtime_transport, fallback=cascaded)
    return cascaded
