"""The mirror: its page served on the robot's port, which speaker says a reply, and the reply streamed to it.
No network, no robot: fake connections."""

import asyncio
import json
import time
import unittest
from types import SimpleNamespace

from brain import main


class FakeClient:
    """A connected screen or robot, as the registry holds it."""

    def __init__(self, room: str, kind: str, caps=("display",)) -> None:
        self.room_id, self.device_type, self.capabilities = room, kind, tuple(caps)
        self.sent: list = []   # (json) envelopes and (bytes) audio frames, in order
        self.websocket = SimpleNamespace(send=self._send_raw)

    def has_capability(self, cap: str) -> bool:
        return cap in self.capabilities

    async def _send_raw(self, data) -> None:
        self.sent.append(data)

    async def send_json(self, message: dict) -> bool:
        self.sent.append(message)
        if message.get("type") == "speak_end":   # the page plays it and says so
            main.web_speak_done.set()
        return True


class Rooms:
    """Swap the registry's room lookups for a fixed house."""

    def __init__(self, clients: list[FakeClient], active: str) -> None:
        self.clients, self.active = clients, active

    def __enter__(self):
        reg = main.hub_registry
        self.saved = (reg.room_clients, reg.active_room, main._turn_source)
        reg.room_clients = lambda room: [c for c in self.clients if c.room_id == room]
        reg.active_room = self.active
        return self

    def __exit__(self, *exc):
        reg = main.hub_registry
        reg.room_clients, reg.active_room, main._turn_source = self.saved


class SpeakerChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.robot = FakeClient("office", "desk_robot", ("oled", "speaker", "mic"))
        self.mirror = FakeClient("hallway", "magic_mirror", ("display", "speaker"))
        self.dash = FakeClient("kitchen", "dashboard", ("display", "touch", "mic"))

    def test_a_question_asked_at_the_mirror_is_answered_there(self):
        with Rooms([self.robot, self.mirror, self.dash], active="office"):
            main._turn_source = ("hallway", "magic_mirror")
            self.assertIs(main.speaker_screen(), self.mirror)

    def test_the_robot_answers_in_its_own_room(self):
        with Rooms([self.robot, self.mirror], active="office"):
            self.assertIsNone(main.speaker_screen())

    def test_timers_and_unprompted_lines_go_to_the_mirror_where_you_are(self):
        with Rooms([self.robot, self.mirror], active="hallway"):
            self.assertIs(main.speaker_screen(), self.mirror)

    def test_a_dashboard_without_a_speaker_leaves_it_to_the_robot(self):
        with Rooms([self.robot, self.dash], active="kitchen"):
            main._turn_source = ("kitchen", "dashboard")
            self.assertIsNone(main.speaker_screen())


class StreamToScreenTests(unittest.TestCase):
    def test_the_reply_goes_out_in_frames_between_begin_and_end(self):
        mirror = FakeClient("hallway", "magic_mirror", ("display", "speaker"))

        async def run():
            reply = main.SpokenReply(asyncio.get_running_loop(), main.Timeline(time.time()))
            second = bytes(range(256)) * 25          # 6400 bytes: two whole frames
            for chunk in (main.SpokenReply.BREAK, second, b"\x01\x02" * 500, None):
                reply.audio.put(chunk)
            await reply._play_screen(b"\x00" * 3000, mirror)
            return reply

        reply = asyncio.run(run())
        kinds = [m["type"] if isinstance(m, dict) else "frame" for m in mirror.sent]
        self.assertEqual(kinds[0], "speak_begin")
        self.assertEqual(mirror.sent[0]["payload"]["rate"], 16000)
        self.assertEqual(kinds[-1], "speak_end")
        frames = [m for m in mirror.sent if isinstance(m, bytes)]
        self.assertTrue(all(f[:1] == b"\x01" for f in frames))
        self.assertEqual(sum(len(f) - 1 for f in frames), 3000 + 6400 + 1000)   # every byte, once
        self.assertTrue(all(len(f) - 1 <= main.FRAME_BYTES for f in frames))
        self.assertFalse(reply.cancel.is_set())

    def test_cut_off_tells_the_page_to_stop(self):
        mirror = FakeClient("hallway", "magic_mirror", ("display", "speaker"))

        async def run():
            reply = main.SpokenReply(asyncio.get_running_loop(), main.Timeline(time.time()))
            reply.cancel.set()
            reply.audio.put(None)
            await reply._play_screen(b"\x00" * 3200, mirror)

        asyncio.run(run())
        self.assertEqual(mirror.sent[-1]["type"], "abort_audio")


class PageTests(unittest.TestCase):
    """The robot's port serves the web client to a plain page load."""

    @staticmethod
    def get(path: str, upgrade: bool = False):
        headers = {"Upgrade": "websocket"} if upgrade else {}
        request = SimpleNamespace(path=path, headers=SimpleNamespace(get=lambda k, d="": headers.get(k, d)))
        conn = SimpleNamespace(respond=lambda status, text: SimpleNamespace(status_code=status, body=text.encode()))
        return main.serve_web_client(conn, request)

    def test_pages_and_files(self):
        for path in ("/mirror?room=hallway", "/", "/?mode=mirror", "/dashboard"):
            r = self.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(b"mirror-face", r.body)
        js = self.get("/web/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("javascript", js.headers["Content-Type"])

    def test_nothing_else(self):
        for path in ("/web/../server/.env", "/web/%2e%2e/server/.env", "/frame", "/status", "/api/volume", "/web/nope.js"):
            self.assertEqual(self.get(path).status_code, 404, path)

    def test_websocket_upgrades_pass_through(self):
        self.assertIsNone(self.get("/", upgrade=True))


class FakeSegmenter:
    """Every third block ends a turn: the three blocks, joined."""

    speaking = False
    last_decision = "fake"

    def __init__(self) -> None:
        self.blocks: list = []
        self.started_at = self.ended_at = 0.0

    def push(self, block):
        self.blocks.append(block)
        if len(self.blocks) < 3:
            return None
        import numpy as np
        out, self.blocks = np.concatenate(self.blocks), []
        self.started_at, self.ended_at = 1.0, 2.0
        return out


class ScreenEarsTests(unittest.TestCase):
    def test_frames_become_a_question(self):
        import queue
        import threading

        from brain.screen_ears import ScreenEars

        got: queue.Queue = queue.Queue()
        lengths: list[int] = []
        transcriber = SimpleNamespace(transcribe=lambda audio: lengths.append(len(audio)) or "what time is it")
        muted = threading.Event()
        ears = ScreenEars("magic_mirror[hallway]", transcriber, muted, lambda *a: got.put(a),
                          segmenter=FakeSegmenter())
        try:
            frame = (b"\x10\x00" * 1600)                 # 100 ms of a quiet tone
            muted.set()
            ears.push_audio(frame)                        # he's talking: not heard
            muted.clear()
            for _ in range(3):
                ears.push_audio(frame)
            self.assertEqual(got.get(timeout=5), ("what time is it", 1.0, 2.0))
            self.assertEqual(lengths, [4800])             # the muted frame never got in
        finally:
            ears.stop()


class RoutingTests(unittest.TestCase):
    """What a screen hears goes into the same conversation, answered where it was asked."""

    def setUp(self) -> None:
        main._last_heard_line = ("", None, 0.0)

    def test_the_robot_and_the_mirror_hearing_the_same_words_is_one_question(self):
        hall = ("hallway", "magic_mirror")
        self.assertFalse(main._echo_of_last("Hey Rocky, what's the weather?", None, 100.0))
        self.assertTrue(main._echo_of_last("hey rocky what's the weather", hall, 101.0))
        self.assertFalse(main._echo_of_last("Hey Rocky, what's the weather?", hall, 110.0))   # asked again
        self.assertFalse(main._echo_of_last("Hey Rocky, what's the weather?", hall, 111.0))   # same mic: say it twice

    def test_the_turn_carries_where_it_was_asked(self):
        seen: list = []

        async def fake_handle(item):
            seen.append((item, main._turn_source))
            if len(seen) == 2:
                raise asyncio.CancelledError

        async def run():
            main.heard = asyncio.Queue()
            main.heard.put_nowait(("open the blinds", 1.0, 2.0, 3.0, ("hallway", "magic_mirror")))
            main.heard.put_nowait(("and the lights", 4.0, 5.0, 6.0))
            try:
                await main.voice_loop()
            except asyncio.CancelledError:
                pass

        saved = (main.heard, main._handle_heard)
        try:
            main._handle_heard = fake_handle
            asyncio.run(run())
        finally:
            main.heard, main._handle_heard = saved
        self.assertEqual(seen[0], (("open the blinds", 1.0, 2.0, 3.0), ("hallway", "magic_mirror")))
        self.assertEqual(seen[1], (("and the lights", 4.0, 5.0, 6.0), None))
        self.assertIsNone(main._turn_source)

    def test_you_are_where_you_spoke(self):
        reg = main.hub_registry
        robot = FakeClient("office", "desk_robot", ("speaker", "mic"))
        saved = (reg.active_room, reg.active_robot, main._turn_source, main.memory_store)
        try:
            from memory.store import MemoryStore
            main.memory_store = MemoryStore(":memory:")
            reg.active_robot = lambda: robot
            reg.active_room = "office"
            main._turn_source = ("hallway", "magic_mirror")
            main._human_spoke()
            self.assertEqual(reg.active_room, "hallway")
            main._turn_source = None                      # then to the robot
            main._human_spoke()
            self.assertEqual(reg.active_room, "office")
        finally:
            reg.active_room, reg.active_robot, main._turn_source, main.memory_store = saved

    def test_interrupted_turn_accepts_six_tuple_from_screen_ears(self):
        asked: list[str] = []

        async def fake_converse(q, ended_at=None, heard_at=None, interruptible=True):
            asked.append(q)
            return len(asked) >= 2   # first attempt cut off, second completes

        async def fake_quick(*_a, **_kw):
            return False

        async def fake_intro(*_a, **_kw):
            return False

        async def fake_noop(*_a, **_kw):
            return False

        async def run():
            main.heard = asyncio.Queue()
            # 6-tuple exactly as pushed by ScreenEars / Ears with voiceprint
            main.heard.put_nowait(("and tell me about Mars", 5.0, 6.0, 6.5, ("hallway", "magic_mirror"), None))
            main.awake_until = 9e12
            await main._handle_heard(("hey rocky wait", 1.0, 2.0, 2.5))

        saved = (main.heard, main.awake_until, main.converse, main._quick_answer, main._introductions,
                 main.wake_up, main.send_to_robot, main.memory_store)
        try:
            from memory.store import MemoryStore
            main.memory_store = MemoryStore(":memory:")
            main.converse = fake_converse
            main._quick_answer = fake_quick
            main._introductions = fake_intro
            main.wake_up = fake_noop
            main.send_to_robot = fake_noop
            asyncio.run(run())
        finally:
            (main.heard, main.awake_until, main.converse, main._quick_answer, main._introductions,
             main.wake_up, main.send_to_robot, main.memory_store) = saved
        self.assertEqual(len(asked), 2)
        self.assertIn("and tell me about Mars", asked[1])

    def test_text_and_voice_turns_serialize_without_clobbering_source_or_voice(self):
        snapshots: list[tuple[str, object, object]] = []
        voice_entered = asyncio.Event()

        async def fake_handle(item):
            snapshots.append(("voice_start", main._turn_source, main._turn_voice))
            voice_entered.set()
            await asyncio.sleep(0.03)
            snapshots.append(("voice_end", main._turn_source, main._turn_voice))
            raise asyncio.CancelledError

        async def fake_answer(cmd_text, room_id):
            snapshots.append(("text", main._turn_source, main._turn_voice))

        async def run():
            main.heard = asyncio.Queue()
            main.heard.put_nowait(("hello", 1.0, 2.0, 3.0, ("hallway", "magic_mirror"), "fake_vec"))
            vtask = asyncio.create_task(main.voice_loop())
            await voice_entered.wait()
            ttask = asyncio.create_task(main._handle_text_command("lights on", "kitchen", "dashboard"))
            await asyncio.gather(vtask, ttask, return_exceptions=True)

        saved = (main.heard, main._handle_heard, main._answer_text_command)
        try:
            main._handle_heard = fake_handle
            main._answer_text_command = fake_answer
            asyncio.run(run())
        finally:
            main.heard, main._handle_heard, main._answer_text_command = saved
        self.assertEqual(snapshots, [
            ("voice_start", ("hallway", "magic_mirror"), "fake_vec"),
            ("voice_end", ("hallway", "magic_mirror"), "fake_vec"),
            ("text", ("kitchen", "dashboard"), None),
        ])
        self.assertIsNone(main._turn_source)
        self.assertIsNone(main._turn_voice)


if __name__ == "__main__":
    unittest.main()
