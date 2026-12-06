"""Ears for a screen (the mirror): its browser's microphone, turned into questions the same way the robot's are.

The page streams 16 kHz 16-bit mono frames over its WebSocket, exactly like the robot's mic (a 0x01 byte, then the
samples). Each screen gets its own Segmenter (Silero VAD + Smart Turn: small models, one each), so two rooms never
mix into one sentence. The speech-to-text model is the main ears' one, shared under a lock: it's the big one.

Every screen is muted whenever Rocky is talking anywhere (the main ears' `muted`), as the robot's mic is, and the
page itself stops sending while its own speaker plays and asks the browser for echo cancellation.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable

import numpy as np

from .ears import TRANSCRIBE_LOCK, HighPass, Segmenter, voice_of
from .turn import SileroVAD, SmartTurn


class ScreenEars:
    """One screen's microphone → (text, started_at, ended_at) through `on_utterance`, from a worker thread."""

    def __init__(self, name: str, transcriber, muted: threading.Event,
                 on_utterance: Callable[[str, float, float], None],
                 on_speech_start: Callable[[], None] | None = None,
                 segmenter: Segmenter | None = None, voiceprint=None) -> None:
        self.name = name
        self.transcriber = transcriber
        self.muted = muted
        self.on_utterance = on_utterance
        self.voiceprint = voiceprint   # who said it (brain/people.py), if set
        self.level = 0.0
        self._highpass = HighPass()
        self._segmenter = segmenter or Segmenter(SileroVAD(), SmartTurn(), on_speech_start)
        self._blocks: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=200)   # ~20 s: a stalled worker drops
        self._worker = threading.Thread(target=self._run, name=f"ears-{name}", daemon=True)
        self._worker.start()

    @property
    def hearing(self) -> bool:
        return self._segmenter.speaking

    def push_audio(self, pcm16: bytes) -> None:
        """A frame from the page (16 kHz mono s16le, without its 0x01 byte)."""
        if self.muted.is_set() or len(pcm16) < 2:
            return
        block = np.frombuffer(pcm16[: len(pcm16) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        block = self._highpass.process(block)
        self.level = float(np.sqrt(np.mean(block * block)))
        try:
            self._blocks.put_nowait(block)
        except queue.Full:
            pass

    def stop(self) -> None:
        try:
            self._blocks.put_nowait(None)
        except queue.Full:
            pass

    def _run(self) -> None:
        seg = self._segmenter
        while True:
            block = self._blocks.get()
            if block is None:
                return
            utterance = seg.push(block)
            if utterance is None:
                continue
            peak = float(np.abs(utterance).max())
            if peak > 0.001:
                utterance = utterance * min(0.9 / peak, 20.0)
            t0 = time.time()
            with TRANSCRIBE_LOCK:
                text = self.transcriber.transcribe(utterance)
            print(f"  ({self.name} heard a turn: {seg.last_decision}; transcribed in {time.time() - t0:.2f}s)")
            if text:
                voice = voice_of(self.voiceprint, utterance)
                self.on_utterance(text, seg.started_at, seg.ended_at, *([voice] if voice is not None else []))
