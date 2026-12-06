"""Phase 1 Hub tests: multi-client WS registration, active_room handoff, and 300ms wake-word arbitration."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hub import HubRegistry, WakeArbitrator, make_envelope, parse_message
from voice import BargeInController, ReflexConfig, ReflexDispatcher


class MockWS:
    """In-memory WebSocket double recording all JSON/binary frames sent to a client."""

    def __init__(self, remote_ip: str = "192.168.1.100") -> None:
        self.remote_address = (remote_ip, 50000)
        self.sent: list[dict] = []
        self.sent_bytes: list[bytes] = []
        self.closed_code: int | None = None

    async def send(self, data) -> None:
        if isinstance(data, bytes):
            self.sent_bytes.append(data)
        else:
            self.sent.append(json.loads(data))

    async def close(self, code: int = 1000) -> None:
        self.closed_code = code


class HubRegistryTests(unittest.TestCase):
    def test_two_mock_clients_and_esp32_connect_simultaneously_without_collision(self) -> None:
        registry = HubRegistry(default_room="office")

        ws_esp32 = MockWS("192.168.1.41")
        ws_mirror = MockWS("192.168.1.42")
        ws_dash = MockWS("192.168.1.43")

        # ESP32 connects via V2 `hello` then sends Phase 1 `register`
        esp, rep1 = registry.register(ws_esp32, room_id="office", device_type="desk_robot", peer="192.168.1.41", fw="0.4.4", legacy=True)
        self.assertEqual(rep1, [])
        esp_upgraded, rep1b = registry.register(
            ws_esp32,
            room_id="office",
            device_type="desk_robot",
            capabilities=["oled", "servos", "camera", "speaker", "mic"],
            peer="192.168.1.41",
            fw="0.4.4",
            legacy=False,
        )
        self.assertIs(esp, esp_upgraded)
        self.assertEqual(rep1b, [])

        # Two mock clients connect simultaneously (one in another room, one in same room)
        mirror, rep2 = registry.register(ws_mirror, room_id="hallway", device_type="magic_mirror", capabilities=["display", "speaker", "mic"], peer="192.168.1.42")
        dash, rep3 = registry.register(ws_dash, room_id="office", device_type="dashboard", capabilities=["display", "touch"], peer="192.168.1.43")

        self.assertEqual(rep2, [])
        self.assertEqual(rep3, [])
        self.assertEqual(len(registry.all_clients()), 3)
        self.assertEqual(set(registry.rooms()), {"office", "hallway"})
        self.assertEqual(len(registry.room_clients("office")), 2)
        self.assertEqual(len(registry.room_clients("hallway")), 1)
        self.assertEqual(registry.active_room, "office")
        self.assertIs(registry.active_robot(), esp)
        self.assertEqual({mirror.client_id, dash.client_id, esp.client_id}.__len__(), 3)

    def test_esp32_reconnect_replaces_only_stale_robot(self) -> None:
        registry = HubRegistry()
        ws_esp_old = MockWS("192.168.1.41")
        ws_esp_new = MockWS("192.168.1.41")
        ws_mirror = MockWS("192.168.1.42")

        old_c, _ = registry.register(ws_esp_old, room_id="office", device_type="desk_robot", peer="192.168.1.41")
        registry.register(ws_mirror, room_id="office", device_type="magic_mirror", peer="192.168.1.42")

        new_c, replaced = registry.register(ws_esp_new, room_id="office", device_type="desk_robot", peer="192.168.1.41")
        self.assertEqual(replaced, [old_c])
        self.assertEqual(len(registry.all_clients()), 2)
        self.assertIs(registry.active_robot(), new_c)

    def test_active_room_handoff_and_state_sync(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_office = MockWS("192.168.1.41")
            ws_kitchen = MockWS("192.168.1.42")
            registry.register(ws_office, room_id="office", device_type="desk_robot", peer="192.168.1.41")
            registry.register(ws_kitchen, room_id="kitchen", device_type="magic_mirror", peer="192.168.1.42")

            self.assertEqual(registry.active_room, "office")
            self.assertTrue(registry.set_active_room("kitchen"))
            self.assertEqual(registry.active_room, "kitchen")
            self.assertEqual(registry.previous_room, "office")

            sent = await registry.broadcast_state_sync()
            self.assertEqual(sent, 2)
            for ws in (ws_office, ws_kitchen):
                self.assertEqual(ws.sent[-1]["type"], "state_sync")
                self.assertEqual(ws.sent[-1]["payload"]["active_room"], "kitchen")

            # Disconnect active room -> falls back to remaining connected room
            registry.unregister(ws_kitchen)
            self.assertEqual(registry.active_room, "office")

        asyncio.run(run())


class WakeArbitrationTests(unittest.TestCase):
    def test_two_clients_within_200ms_grants_only_higher_snr(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_kitchen = MockWS("192.168.1.50")
            ws_office = MockWS("192.168.1.51")

            c_kitchen, _ = registry.register(ws_kitchen, room_id="kitchen", device_type="magic_mirror", peer="192.168.1.50")
            c_office, _ = registry.register(ws_office, room_id="office", device_type="desk_robot", peer="192.168.1.51")

            arb = WakeArbitrator(registry, window_ms=300.0)
            t0 = time.monotonic()

            # Kitchen reports first with lower SNR
            fut = arb.submit(c_kitchen, rms=0.40, snr=8.5)
            # 120 ms later (< 200 ms), office reports higher SNR
            await asyncio.sleep(0.12)
            fut2 = arb.submit(c_office, rms=0.35, snr=14.2)
            self.assertIs(fut, fut2)

            result = await asyncio.wait_for(fut, timeout=1.0)
            elapsed_ms = (time.monotonic() - t0) * 1000.0

            self.assertEqual(result.winner.room_id, "office")
            self.assertEqual([l.room_id for l in result.losers], ["kitchen"])
            self.assertEqual(registry.active_room, "office")
            # Arbitration resolved around the 300ms window
            self.assertGreaterEqual(elapsed_ms, 270.0)
            self.assertLess(elapsed_ms, 600.0)

            office_types = [m["type"] for m in ws_office.sent]
            kitchen_types = [m["type"] for m in ws_kitchen.sent]
            self.assertIn("wake_grant", office_types)
            self.assertNotIn("wake_cancel", office_types)
            self.assertIn("wake_cancel", kitchen_types)
            self.assertNotIn("wake_grant", kitchen_types)

            cancel_msg = next(m for m in ws_kitchen.sent if m["type"] == "wake_cancel")
            self.assertEqual(cancel_msg["payload"]["winner_room"], "office")

        asyncio.run(run())

    def test_equal_snr_tiebreaks_by_higher_rms(self) -> None:
        async def run():
            registry = HubRegistry()
            ws_a = MockWS("192.168.1.60")
            ws_b = MockWS("192.168.1.61")
            ca, _ = registry.register(ws_a, room_id="bedroom", device_type="magic_mirror", peer="192.168.1.60")
            cb, _ = registry.register(ws_b, room_id="office", device_type="desk_robot", peer="192.168.1.61")

            arb = WakeArbitrator(registry, window_ms=80.0)
            fut = arb.submit(ca, rms=0.20, snr=10.0)
            await asyncio.sleep(0.02)
            arb.submit(cb, rms=0.55, snr=10.0)

            res = await asyncio.wait_for(fut, timeout=1.0)
            self.assertEqual(res.winner.room_id, "office")
            self.assertEqual(registry.active_room, "office")

        asyncio.run(run())


class EnvelopeParserTests(unittest.TestCase):
    def test_parse_envelope_and_legacy_v2(self) -> None:
        env = make_envelope("wake_detected", "office", {"rms": 0.42, "snr": 12.5}, ts=1700000000.0)
        parsed = parse_message(json.dumps(env))
        self.assertIsNotNone(parsed)
        assert parsed is not None
        msg_type, room_id, payload, _ = parsed
        self.assertEqual(msg_type, "wake_detected")
        self.assertEqual(room_id, "office")
        self.assertEqual(payload["snr"], 12.5)

        legacy = json.dumps({"type": "hello", "who": "desk-robot", "room_id": "office", "fw": "0.4.4", "token": "abc"})
        parsed_legacy = parse_message(legacy)
        self.assertIsNotNone(parsed_legacy)
        assert parsed_legacy is not None
        l_type, l_room, l_payload, _ = parsed_legacy
        self.assertEqual(l_type, "hello")
        self.assertEqual(l_room, "office")
        self.assertEqual(l_payload["fw"], "0.4.4")


class EndToEndPhase1FlowTests(unittest.TestCase):
    """Integrated Phase 1 acceptance test (runs with stdlib only, no external deps required)."""

    def test_full_phase1_acceptance_pipeline(self) -> None:
        async def run():
            registry = HubRegistry(default_room="office")
            arbitrator = WakeArbitrator(registry, window_ms=300.0)
            reflex = ReflexDispatcher(registry, ReflexConfig(emo="thinking", tilt=10, sfx="chirp_01"))
            barge_in = BargeInController(registry)

            # 1. One ESP32 + two mock WS clients connect simultaneously without collision
            ws_esp = MockWS("192.168.1.41")
            ws_mirror = MockWS("192.168.1.42")
            ws_dash = MockWS("192.168.1.43")

            esp, r1 = registry.register(ws_esp, room_id="office", device_type="desk_robot", peer="192.168.1.41", fw="0.4.4")
            mirror, r2 = registry.register(ws_mirror, room_id="kitchen", device_type="magic_mirror", peer="192.168.1.42")
            dash, r3 = registry.register(ws_dash, room_id="living_room", device_type="dashboard", peer="192.168.1.43")
            self.assertEqual((r1, r2, r3), ([], [], []))
            self.assertEqual(len(registry.all_clients()), 3)

            # 2. Two clients send wake_detected within 200ms -> higher SNR wins
            fut = arbitrator.submit(mirror, rms=0.45, snr=8.0)
            await asyncio.sleep(0.12)
            arbitrator.submit(esp, rms=0.38, snr=15.5)
            arb_res = await asyncio.wait_for(fut, timeout=1.0)
            self.assertEqual(arb_res.winner.room_id, "office")
            self.assertEqual(registry.active_room, "office")
            self.assertTrue(any(m["type"] == "wake_grant" for m in ws_esp.sent))
            self.assertTrue(any(m["type"] == "wake_cancel" for m in ws_mirror.sent))
            self.assertTrue(any(m["type"] == "state_sync" and m["payload"]["active_room"] == "office" for m in ws_dash.sent))

            # 3. vad_end triggers reflex in <100ms
            ws_esp.sent.clear()
            env, elapsed_ms = await reflex.dispatch_vad_end("office")
            self.assertLess(elapsed_ms, 100.0)
            self.assertEqual(env["type"], "reflex")
            self.assertEqual(ws_esp.sent[-1]["type"], "reflex")
            self.assertEqual(ws_esp.sent[-1]["payload"]["emo"], "thinking")

            # 4. barge_in stops playback immediately and sends abort_audio
            stopped = asyncio.Event()
            token = barge_in.register_playback(stopped.set, room_id="office")
            res = await barge_in.handle_barge_in("office", reason="speech_detected")
            barge_in.clear_playback(token)
            self.assertTrue(stopped.is_set())
            self.assertTrue(res["aborted"])
            self.assertLess(res["elapsed_ms"], 100.0)
            self.assertEqual(ws_esp.sent[-1]["type"], "abort_audio")

        asyncio.run(run())


class LiveWebSocketIntegrationTests(unittest.TestCase):
    """End-to-end loopback WebSocket test against `brain.main.handle_robot` when `websockets` is installed."""

    def test_three_live_ws_clients_arbitration_reflex_and_barge_in(self) -> None:
        try:
            import websockets
            from brain import main
        except ModuleNotFoundError:
            self.skipTest("optional runtime deps (websockets/numpy/cv2) not installed in this Python env")

        token = "phase1-test-token-1234567890"

        async def run():
            old_token = os.environ.get("ROBOT_TOKEN")
            os.environ["ROBOT_TOKEN"] = token
            # Reset hub state cleanly for the test
            main.hub_registry = HubRegistry(default_room="office")
            main.wake_arbitrator = WakeArbitrator(main.hub_registry, window_ms=300.0)
            main.reflex_dispatcher.registry = main.hub_registry
            main.barge_in_controller.registry = main.hub_registry
            main.robot_socket = None

            async with websockets.serve(main.handle_robot, "127.0.0.1", 0) as srv:
                port = srv.sockets[0].getsockname()[1]
                uri = f"ws://127.0.0.1:{port}"

                async with (
                    websockets.connect(uri) as ws_esp,
                    websockets.connect(uri) as ws_mirror,
                    websockets.connect(uri) as ws_dash,
                ):
                    # 1. ESP32 legacy hello + register
                    await ws_esp.send(json.dumps({
                        "type": "hello", "who": "desk-robot", "room_id": "office",
                        "fw": "0.4.4", "token": token,
                    }))
                    await ws_esp.send(json.dumps(make_envelope("register", "office", {
                        "token": token, "device_type": "desk_robot",
                        "capabilities": ["oled", "servos", "camera", "speaker", "mic"],
                    })))
                    # 2. Two mock WS clients register simultaneously
                    await ws_mirror.send(json.dumps(make_envelope("register", "kitchen", {
                        "token": token, "device_type": "magic_mirror",
                        "capabilities": ["display", "speaker", "mic"],
                    })))
                    await ws_dash.send(json.dumps(make_envelope("register", "living_room", {
                        "token": token, "device_type": "dashboard",
                        "capabilities": ["display", "touch"],
                    })))

                    await asyncio.sleep(0.08)
                    self.assertEqual(len(main.hub_registry.all_clients()), 3)

                    async def drain(ws):
                        msgs = []
                        while True:
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=0.05)
                                if isinstance(raw, str):
                                    msgs.append(json.loads(raw))
                            except asyncio.TimeoutError:
                                break
                        return msgs

                    await drain(ws_esp)
                    await drain(ws_mirror)
                    await drain(ws_dash)

                    # 3. Wake arbitration within 200ms: kitchen (SNR 9) vs office (SNR 15)
                    await ws_mirror.send(json.dumps(make_envelope("wake_detected", "kitchen", {"rms": 0.4, "snr": 9.0})))
                    await asyncio.sleep(0.1)
                    await ws_esp.send(json.dumps(make_envelope("wake_detected", "office", {"rms": 0.35, "snr": 15.0})))
                    await asyncio.sleep(0.32)

                    esp_msgs = await drain(ws_esp)
                    mirror_msgs = await drain(ws_mirror)
                    self.assertTrue(any(m.get("type") == "wake_grant" for m in esp_msgs))
                    self.assertTrue(any(m.get("type") == "wake_cancel" for m in mirror_msgs))
                    self.assertEqual(main.hub_registry.active_room, "office")

                    # 4. vad_end -> <100ms reflex
                    t0 = time.perf_counter()
                    await ws_esp.send(json.dumps(make_envelope("vad_end", "office", {})))
                    reflex_msg = None
                    while True:
                        raw = await asyncio.wait_for(ws_esp.recv(), timeout=0.2)
                        if isinstance(raw, str):
                            parsed = json.loads(raw)
                            if parsed.get("type") == "reflex":
                                reflex_msg = parsed
                                break
                    reflex_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertIsNotNone(reflex_msg)
                    self.assertLess(reflex_ms, 100.0)
                    self.assertEqual(reflex_msg["payload"]["emo"], "thinking")

                    # 5. barge_in -> immediate abort_audio
                    aborted_flag = False
                    token_pb = main.barge_in_controller.register_playback(lambda: nonlocal_set(), room_id="office")

                    def nonlocal_set():
                        nonlocal aborted_flag
                        aborted_flag = True

                    await ws_esp.send(json.dumps(make_envelope("barge_in", "office", {"reason": "speech"})))
                    abort_msg = None
                    while True:
                        raw = await asyncio.wait_for(ws_esp.recv(), timeout=0.2)
                        if isinstance(raw, str):
                            parsed = json.loads(raw)
                            if parsed.get("type") == "abort_audio":
                                abort_msg = parsed
                                break
                    self.assertTrue(aborted_flag)
                    self.assertIsNotNone(abort_msg)
                    main.barge_in_controller.clear_playback(token_pb)
            if old_token is None:
                os.environ.pop("ROBOT_TOKEN", None)
            else:
                os.environ["ROBOT_TOKEN"] = old_token

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
