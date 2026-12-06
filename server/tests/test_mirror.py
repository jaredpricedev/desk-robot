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


if __name__ == "__main__":
    unittest.main()
