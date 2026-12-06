"""Multimodal 'Show & Tell' pipeline: capture a high-res frame on demand and react in character."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass
class ShowAndTellResult:
    room_id: str
    frame_jpeg: bytes
    prompt: str
    user_name: str = ""


class ShowAndTellPipeline:
    """Acquires a high-res JPEG (from vision_event or ESP32 snapshot) and formats an in-character prompt."""

    def __init__(
        self,
        capture_fn: Callable[[str], Awaitable[bytes | None] | bytes | None] | None = None,
    ) -> None:
        self.capture_fn = capture_fn

    async def prepare(
        self,
        room_id: str,
        *,
        frame_b64: str | None = None,
        question: str = "",
        user_name: str = "",
    ) -> ShowAndTellResult | None:
        frame: bytes | None = None
        if frame_b64:
            try:
                frame = base64.b64decode(frame_b64)
            except Exception:
                frame = None

        if not frame and self.capture_fn is not None:
            got = self.capture_fn(room_id)
            if asyncio.iscoroutine(got):
                got = await got
            if isinstance(got, (bytes, bytearray)) and got:
                frame = bytes(got)

        if not frame:
            return None

        who = f"{user_name} is" if user_name else "Your human is"
        if question.strip():
            prompt = f"(Show & Tell in {room_id}: {who} holding something up to the camera.) {question.strip()}"
        else:
            prompt = (
                f"(Show & Tell in {room_id}: {who} holding something up to show you. "
                "React in character in one or two punchy sentences based on what you actually see in the frame.)"
            )
        return ShowAndTellResult(room_id=room_id, frame_jpeg=frame, prompt=prompt, user_name=user_name)
