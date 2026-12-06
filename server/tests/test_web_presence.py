"""Phase 3 tests: shared web client (?mode=mirror & ?mode=dashboard), 12-expression face, cross-room sync, and HA presence."""

from __future__ import annotations

import asyncio
import http.client
import json
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.eyes import Eyes
from brain.faces import EMOTIONS
from hub import HubRegistry, PresenceManager, make_envelope, parse_presence_sensor_map
from tools import HomeAssistantClient, TaskTracker, TimerManager

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
WEB_DIR = REPO_ROOT / "web"


class MockWS:
    def __init__(self, ip: str = "192.168.1.90") -> None:
        self.remote_address = (ip, 51000)
        self.sent: list[dict] = []

    async def send(self, data) -> None:
        if isinstance(data, str):
            self.sent.append(json.loads(data))

    async def close(self, code: int = 1000) -> None:
        pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class WebFrontendTests(unittest.TestCase):
    def test_web_assets_and_12_expressions_and_mirror_theme(self) -> None:
        face_js = (WEB_DIR / "face.js").read_text(encoding="utf-8")
        styles_css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
        index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")

        for emo in EMOTIONS:
            self.assertIn(f'"{emo}"', face_js, f"missing expression {emo} in web/face.js")
        self.assertIn("triggerBlink", face_js)
        self.assertIn("body.mode-mirror", styles_css)
        self.assertIn("background: #000000;", styles_css)
        self.assertIn("mirror-face", index_html)
        self.assertIn("dash-face", index_html)

    def test_hub_http_serves_mirror_and_dashboard_modes_and_blocks_traversal(self) -> None:
        import io

        eyes = Eyes()
        Handler = eyes.make_handler("127.0.0.1")

        def fetch(path: str, host: str = "127.0.0.1:8767") -> tuple[int, str, str]:
            h = Handler.__new__(Handler)
            h.path = path
            h.headers = {"Host": host}
            h.client_address = ("127.0.0.1", 54321)
            h.wfile = io.BytesIO()
            captured: dict = {"code": 0, "headers": {}}

            def send_response(code, message=None):
                captured["code"] = code

            def send_header(k, v):
                captured["headers"][k.lower()] = v

            def end_headers():
                pass

            h.send_response = send_response
            h.send_header = send_header
            h.end_headers = end_headers
            h.do_GET()
            return captured["code"], captured["headers"].get("content-type", ""), h.wfile.getvalue().decode("utf-8", errors="replace")

        # ?mode=mirror and ?mode=dashboard serve shared web/index.html
        st_m, ct_m, body_m = fetch("/?mode=mirror&room=hallway")
        self.assertEqual(st_m, 200)
        self.assertIn("text/html", ct_m)
        self.assertIn("/web/face.js", body_m)

        st_d, ct_d, body_d = fetch("/?mode=dashboard&room=office")
        self.assertEqual(st_d, 200)
        self.assertIn("Home Dashboard", body_d)

        # Static assets under /web/
        st_js, ct_js, body_js = fetch("/web/face.js")
        self.assertEqual(st_js, 200)
        self.assertIn("javascript", ct_js)
        self.assertIn("CompanionFace", body_js)

        # Legacy V2 camera console still served on plain /
        st_root, _, body_root = fetch("/")
        self.assertEqual(st_root, 200)
        self.assertNotIn("mirror-layout", body_root)

        # Path traversal blocked
        st_bad, _, _ = fetch("/web/../server/.env.example")
        self.assertEqual(st_bad, 404)


class CrossRoomSyncAndPresenceTests(unittest.TestCase):
    def test_mirror_and_dashboard_stay_synced_on_choreography_timers_and_tasks(self) -> None:
        async def run():
            registry = HubRegistry(default_room="office")
            ws_mirror = MockWS("192.168.1.71")
            ws_dash = MockWS("192.168.1.72")

            registry.register(ws_mirror, room_id="hallway", device_type="magic_mirror", capabilities=["display", "speaker"], peer="192.168.1.71")
            registry.register(ws_dash, room_id="office", device_type="dashboard", capabilities=["display", "touch"], peer="192.168.1.72")

            timers = TimerManager(active_room_provider=lambda: registry.active_room)
            tasks = TaskTracker(":memory:")

            # Broadcast live choreography frame -> both web clients receive it
            await registry.broadcast(
                make_envelope("choreography", "office", {"emo": "skeptical", "pan": -15, "tilt": 5, "duration_ms": 400}),
                device_types={"magic_mirror", "dashboard"},
            )
            self.assertEqual(ws_mirror.sent[-1]["type"], "choreography")
            self.assertEqual(ws_dash.sent[-1]["type"], "choreography")
            self.assertEqual(ws_mirror.sent[-1]["payload"]["emo"], "skeptical")

            # Change tasks and timers -> push state_sync -> both rooms stay synced
            tasks.add_task("Ship Phase 3", list_name="tasks", room_id="office")
            timers.start_timer(300, label="tea", room_id="hallway")
            await registry.broadcast_state_sync({
                "timers": timers.snapshot(),
                "tasks": tasks.snapshot(),
            })

            for ws in (ws_mirror, ws_dash):
                sync = ws.sent[-1]
                self.assertEqual(sync["type"], "state_sync")
                self.assertEqual(len(sync["payload"]["tasks"]), 1)
                self.assertEqual(sync["payload"]["tasks"][0]["title"], "Ship Phase 3")
                self.assertEqual(len(sync["payload"]["timers"]), 1)
                self.assertEqual(sync["payload"]["timers"][0]["label"], "tea")

            timers.shutdown()
            tasks.close()

        asyncio.run(run())

    def test_presence_manager_wakes_mirror_on_motion_and_sleeps_idle_room(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_hallway = MockWS("192.168.1.80")
            registry.register(ws_hallway, room_id="hallway", device_type="magic_mirror", peer="192.168.1.80")

            states = {"binary_sensor.hallway_mmwave": "on"}

            def fake_http(method, url, body, headers, timeout):
                ent = url.rsplit("/", 1)[-1]
                return 200, {"entity_id": ent, "state": states.get(ent, "off")}

            ha = HomeAssistantClient(url="http://ha.local:8123", token="tok", http_fn=fake_http)
            pm = PresenceManager(
                registry,
                sensor_map=parse_presence_sensor_map('{"binary_sensor.hallway_mmwave": "hallway"}'),
                idle_sleep_s=60.0,
            )

            # Motion detected -> wakes hallway mirror
            await pm.poll_home_assistant(ha, now=1000.0)
            choreo_wake = [m for m in ws_hallway.sent if m["type"] == "choreography"]
            self.assertEqual(len(choreo_wake), 1)
            self.assertFalse(choreo_wake[0]["payload"]["asleep"])

            # Room clears at t=1010 -> not yet asleep at t=1050
            states["binary_sensor.hallway_mmwave"] = "off"
            await pm.poll_home_assistant(ha, now=1010.0)
            slept_early = await pm.check_idle_rooms(now=1050.0)
            self.assertEqual(slept_early, [])

            # Idle past 60s at t=1075 -> room sleeps
            slept = await pm.check_idle_rooms(now=1075.0)
            self.assertEqual(slept, ["hallway"])
            choreo_sleep = [m for m in ws_hallway.sent if m["type"] == "choreography"][-1]
            self.assertTrue(choreo_sleep["payload"]["asleep"])
            self.assertEqual(choreo_sleep["payload"]["emo"], "sleepy")

        asyncio.run(run())

    def test_parse_presence_sensor_map_formats(self) -> None:
        self.assertEqual(
            parse_presence_sensor_map("binary_sensor.a=office, binary_sensor.b=kitchen"),
            {"binary_sensor.a": "office", "binary_sensor.b": "kitchen"},
        )


if __name__ == "__main__":
    unittest.main()
