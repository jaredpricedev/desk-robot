"""Phase 1 Voice tests: <100ms vad_end reflex, abort_audio barge-in, and pluggable voice backend."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hub import HubRegistry
from voice import (
    BargeInController,
    CascadedStreamingBackend,
    RealtimeS2SBackend,
    ReflexConfig,
    ReflexDispatcher,
    VoiceChunk,
    create_voice_backend,
)


class MockWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, data) -> None:
        if isinstance(data, str):
            self.sent.append(json.loads(data))

    async def close(self, code: int = 1000) -> None:
        pass


class ReflexTests(unittest.TestCase):
    def test_vad_end_dispatches_reflex_under_100ms(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_esp = MockWS()
            ws_mirror = MockWS()
            registry.register(ws_esp, room_id="office", device_type="desk_robot", peer="10.0.0.10", legacy=False)
            registry.register(ws_mirror, room_id="office", device_type="magic_mirror", peer="10.0.0.11", legacy=False)

            dispatcher = ReflexDispatcher(registry, ReflexConfig(emo="thinking", tilt=10, sfx="chirp_01"))
            t0 = time.perf_counter()
            envelope, elapsed_ms = await dispatcher.dispatch_vad_end("office")
            wall_ms = (time.perf_counter() - t0) * 1000.0

            self.assertLess(elapsed_ms, 100.0)
            self.assertLess(wall_ms, 100.0)
            self.assertEqual(envelope["type"], "reflex")
            self.assertEqual(envelope["room_id"], "office")
            self.assertEqual(envelope["payload"], {"emo": "thinking", "tilt": 10, "sfx": "chirp_01"})

            for ws in (ws_esp, ws_mirror):
                self.assertEqual(len(ws.sent), 1)
                self.assertEqual(ws.sent[0]["type"], "reflex")
                self.assertEqual(ws.sent[0]["payload"]["emo"], "thinking")

        asyncio.run(run())

    def test_legacy_v2_robot_receives_reflex_plus_emotion_and_tilt_fallback(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_legacy = MockWS()
            registry.register(ws_legacy, room_id="office", device_type="desk_robot", peer="10.0.0.10", legacy=True)

            dispatcher = ReflexDispatcher(registry)
            await dispatcher.dispatch_vad_end("office")
            types = [m["type"] for m in ws_legacy.sent]
            self.assertEqual(types, ["reflex", "emotion", "tilt"])

        asyncio.run(run())


class BargeInTests(unittest.TestCase):
    def test_barge_in_immediately_stops_playback_and_sends_abort_audio(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_office = MockWS()
            registry.register(ws_office, room_id="office", device_type="desk_robot", peer="10.0.0.10")

            controller = BargeInController(registry)
            cancel_ev = threading.Event()
            chunks_played = 0

            async def simulated_playback():
                nonlocal chunks_played
                token = controller.register_playback(cancel_ev.set, room_id="office")
                try:
                    for _ in range(50):
                        if cancel_ev.is_set():
                            break
                        chunks_played += 1
                        await asyncio.sleep(0.01)
                finally:
                    controller.clear_playback(token)

            task = asyncio.create_task(simulated_playback())
            await asyncio.sleep(0.035)  # let a few chunks stream

            t0 = time.perf_counter()
            res = await controller.handle_barge_in("office", reason="speech_detected")
            await asyncio.wait_for(task, timeout=0.2)
            stop_ms = (time.perf_counter() - t0) * 1000.0

            self.assertTrue(res["aborted"])
            self.assertEqual(res["notified"], 1)
            self.assertLess(stop_ms, 100.0)
            self.assertLess(chunks_played, 15)  # stopped far before 50 chunks
            self.assertFalse(controller.playing)

            self.assertEqual(len(ws_office.sent), 1)
            self.assertEqual(ws_office.sent[0]["type"], "abort_audio")
            self.assertEqual(ws_office.sent[0]["room_id"], "office")
            self.assertEqual(ws_office.sent[0]["payload"]["reason"], "speech_detected")

        asyncio.run(run())


class VoiceBackendTests(unittest.TestCase):
    def test_cascaded_backend_streams_and_respects_cancellation(self) -> None:
        class FakeBrain:
            def reply(self, question, jpeg=None, on_emotion=None, cancelled=None, **kwargs):
                if on_emotion:
                    on_emotion("happy")
                yield "First sentence."
                yield "Second sentence."
                yield "Third sentence."

        def fake_tts(sentence, leveler=None):
            for _ in range(4):
                yield b"\x01\x02" * 160

        backend = create_voice_backend("cascaded", brain=FakeBrain(), tts_stream=fake_tts)
        self.assertIsInstance(backend, CascadedStreamingBackend)

        cancel = threading.Event()
        emotions: list[str] = []
        got: list[VoiceChunk] = []
        for chunk in backend.stream_reply("hi", on_emotion=emotions.append, cancelled=cancel):
            got.append(chunk)
            if len(got) == 3:
                cancel.set()  # barge-in mid-stream

        self.assertEqual(emotions, ["happy"])
        self.assertEqual(len(got), 3)

    def test_realtime_backend_pluggable_and_safe_fallback(self) -> None:
        def fake_realtime_transport(question, **kwargs):
            yield VoiceChunk(pcm=b"\x00\x01" * 100, sentence="realtime hello")

        rt = create_voice_backend("realtime", realtime_transport=fake_realtime_transport)
        self.assertIsInstance(rt, RealtimeS2SBackend)
        self.assertTrue(rt.configured)
        chunks = list(rt.stream_reply("hello"))
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].sentence, "realtime hello")

        # Without realtime transport or env credentials, safely delegates to cascaded fallback
        class FakeBrain:
            def reply(self, question, *args, **kwargs):
                yield "Fallback sentence."

        rt_fallback = create_voice_backend(
            "realtime",
            brain=FakeBrain(),
            tts_stream=lambda s, lvl=None: iter([b"\x00\x00" * 80]),
        )
        self.assertIsInstance(rt_fallback, RealtimeS2SBackend)
        fb_chunks = list(rt_fallback.stream_reply("hello"))
        self.assertTrue(any(c.sentence == "Fallback sentence." for c in fb_chunks))

    def test_openai_tts_24k_to_16k_resampler(self) -> None:
        try:
            from brain import mouth
        except ModuleNotFoundError:
            self.skipTest("numpy not installed in this Python env")
        # 240 samples @ 24 kHz (10 ms) = 480 bytes -> 160 samples @ 16 kHz (10 ms) = 320 bytes
        pcm24 = b"\x00\x10" * 240
        pcm16 = mouth._resample_24k_to_16k(pcm24)
        self.assertEqual(len(pcm16), 320)


if __name__ == "__main__":
    unittest.main()
