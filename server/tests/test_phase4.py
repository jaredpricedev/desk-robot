"""Phase 4 tests: stage directions, SQLite memory/mood persistence, recognition, proactive cooldowns/mute, and guest modes."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.stage_directions import emit_timed_choreography, parse_stage_directions, strip_stage_directions
from hub import HubRegistry
from memory import MemoryStore, MoodVector, contextual_mode
from tools import TaskTracker
from vision import GuestModeManager, IdentityRecognizer, ProactiveTriggerEngine, ShowAndTellPipeline


class MockWS:
    def __init__(self, ip: str = "192.168.1.95") -> None:
        self.remote_address = (ip, 52000)
        self.sent: list[dict] = []

    async def send(self, data) -> None:
        if isinstance(data, str):
            self.sent.append(json.loads(data))

    async def close(self, code: int = 1000) -> None:
        pass


class StageDirectionTests(unittest.TestCase):
    def test_inline_tags_stripped_and_emit_valid_choreography_frames(self) -> None:
        raw = "[emo:happy] Nice work on that build! [nod] Let me take a closer look [tilt:-15] [sfx:chirp] right now."
        spoken, cues = parse_stage_directions(raw)

        # Inline tags are never left in spoken text for TTS
        self.assertEqual(spoken, "Nice work on that build! Let me take a closer look right now.")
        for forbidden in ("[emo:", "[nod]", "[tilt:", "[sfx:"):
            self.assertNotIn(forbidden, spoken)
        self.assertEqual(strip_stage_directions(raw), spoken)

        self.assertEqual(len(cues), 4)
        self.assertEqual(cues[0].payload["emo"], "happy")
        self.assertEqual(cues[1].payload["gesture"], "nod")
        self.assertEqual(cues[2].payload["tilt"], -15.0)
        self.assertEqual(cues[3].payload["sfx"], "chirp")

        async def run():
            registry = HubRegistry()
            ws_esp = MockWS("192.168.1.41")
            ws_mirror = MockWS("192.168.1.42")
            registry.register(ws_esp, room_id="office", device_type="desk_robot", peer="192.168.1.41")
            registry.register(ws_mirror, room_id="hallway", device_type="magic_mirror", peer="192.168.1.42")

            emitted = await emit_timed_choreography(registry, "office", cues, duration_s=0.05)
            self.assertEqual(len(emitted), 4)
            for env in emitted:
                self.assertEqual(env["type"], "choreography")
                self.assertEqual(env["room_id"], "office")
                self.assertIn("duration_ms", env["payload"])
            self.assertEqual(len(ws_esp.sent), 4)
            self.assertEqual(len(ws_mirror.sent), 4)

        asyncio.run(run())

    def test_choreography_stops_on_cancel(self) -> None:
        _, cues = parse_stage_directions("[emo:curious] Hello [tilt:10] world [nod]")
        cancel = threading.Event()
        cancel.set()

        async def run():
            registry = HubRegistry()
            ws = MockWS()
            registry.register(ws, room_id="office", device_type="desk_robot", peer="192.168.1.41")
            emitted = await emit_timed_choreography(registry, "office", cues, duration_s=0.5, cancel_event=cancel)
            self.assertEqual(emitted, [])
            self.assertEqual(ws.sent, [])

        asyncio.run(run())


class MemoryAndMoodPersistenceTests(unittest.TestCase):
    def test_tasks_profiles_memories_and_mood_persist_and_inject_into_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "companion.db"

            # Session 1: write tasks, profile, episodic summary, inside joke, commitment, mood
            tasks1 = TaskTracker(db)
            tasks1.add_task("Flash ESP32 firmware", room_id="office")
            tasks1.add_task("Wire smart plug", room_id="office")
            tasks1.complete_task("Wire smart plug", room_id="office")
            tasks1.close()

            mem1 = MemoryStore(db)
            mem1.upsert_user_profile("Jared", role="household", notes="Builds desk robots", embedding=[1.0, 0.0, 0.0])
            mem1.add_memory("episode", "Built the whole-home companion hub together.", user_name="Jared", room_id="office")
            mem1.add_memory("inside_joke", "Calls every servo jitter a dance move.", user_name="Jared", room_id="office")
            mem1.add_memory("commitment", "Test Rocky on the Mac after Phase 4.", user_name="Jared", room_id="office")
            mood1 = MoodVector(energy=0.8, curiosity=0.9, sass=0.6, focus_strictness=0.75)
            mem1.save_mood(mood1)
            mem1.close()

            # Session 2 (simulating restart): verify everything persisted and injects into morning & evening prompts
            tasks2 = TaskTracker(db)
            mem2 = MemoryStore(db)
            loaded_mood = mem2.load_mood()
            self.assertEqual(loaded_mood.to_dict(), mood1.to_dict())

            morning = mem2.build_context_prompt(task_tracker=tasks2, active_user="Jared", now_hour=8)
            self.assertIn("Morning Launch", morning)
            self.assertIn("Jared [household]", morning)
            self.assertIn("Flash ESP32 firmware", morning)
            self.assertIn("Wire smart plug", morning)
            self.assertIn("Built the whole-home companion hub together.", morning)
            self.assertIn("Calls every servo jitter a dance move.", morning)
            self.assertIn("Test Rocky on the Mac after Phase 4.", morning)

            evening = mem2.build_context_prompt(task_tracker=tasks2, active_user="Jared", now_hour=20)
            self.assertIn("Evening Wind-Down", evening)
            self.assertIn("1 completed in last 24h", evening)

            self.assertEqual(contextual_mode(14).mode, "office_focus")

            tasks2.close()
            mem2.close()


class VisionRecognitionProactiveAndGuestTests(unittest.TestCase):
    def test_identity_recognizer_household_vs_guest(self) -> None:
        store = MemoryStore(":memory:")
        rec = IdentityRecognizer(store, threshold=0.8)
        rec.enroll("Jared", [0.9, 0.4, 0.1, 0.0], role="household", notes="Owner")

        hit = rec.identify([0.88, 0.42, 0.09, 0.01])
        self.assertTrue(hit.known)
        self.assertEqual(hit.name, "Jared")
        self.assertEqual(hit.role, "household")

        guest = rec.identify([0.0, 0.0, 0.2, 0.98])
        self.assertFalse(guest.known)
        self.assertEqual(guest.role, "guest")
        store.close()

    def test_show_and_tell_pipeline_from_b64_and_capture_fn(self) -> None:
        async def run():
            pipe = ShowAndTellPipeline(capture_fn=lambda room: b"\xff\xd8\xff\xd9")
            from_capture = await pipe.prepare("office", question="What resistor is this?", user_name="Jared")
            self.assertIsNotNone(from_capture)
            assert from_capture is not None
            self.assertEqual(from_capture.frame_jpeg, b"\xff\xd8\xff\xd9")
            self.assertIn("What resistor is this?", from_capture.prompt)

            b64 = base64.b64encode(b"FAKEJPEG").decode()
            from_b64 = await pipe.prepare("kitchen", frame_b64=b64)
            self.assertIsNotNone(from_b64)
            assert from_b64 is not None
            self.assertEqual(from_b64.frame_jpeg, b"FAKEJPEG")

        asyncio.run(run())

    def test_proactive_triggers_enforce_cooldowns_and_per_room_mute(self) -> None:
        async def run():
            eng = ProactiveTriggerEngine(cooldowns={"wave": 60.0, "phone_detected": 30.0})
            fired_log: list[tuple[str, str]] = []

            async def on_fire(room, trig, prompt):
                fired_log.append((room, trig))

            # First wave fires at t=100
            r1 = await eng.handle_trigger("office", "wave", handler=on_fire, now=100.0)
            self.assertTrue(r1["fired"])

            # Second wave at t=120 is blocked by 60s cooldown
            r2 = await eng.handle_trigger("office", "wave", handler=on_fire, now=120.0)
            self.assertFalse(r2["fired"])
            self.assertEqual(r2["reason"], "cooldown_active")
            self.assertAlmostEqual(r2["cooldown_remaining_s"], 40.0, places=1)

            # After cooldown (t=165), fires again
            r3 = await eng.handle_trigger("office", "wave", handler=on_fire, now=165.0)
            self.assertTrue(r3["fired"])

            # Mute office -> suppresses office triggers while kitchen still fires
            eng.mute_room("office", True)
            self.assertTrue(eng.is_muted("office"))
            r4 = await eng.handle_trigger("office", "phone_detected", handler=on_fire, now=200.0)
            self.assertFalse(r4["fired"])
            self.assertEqual(r4["reason"], "room_muted")

            r5 = await eng.handle_trigger("kitchen", "wave", handler=on_fire, now=200.0)
            self.assertTrue(r5["fired"])
            self.assertEqual(fired_log, [("office", "wave"), ("office", "wave"), ("kitchen", "wave")])

        asyncio.run(run())

    def test_guest_modes_lifecycle(self) -> None:
        gm = GuestModeManager()
        self.assertEqual(gm.detect_command("Let's play 20 questions"), ("start", "twenty_questions"))
        self.assertEqual(gm.detect_command("Hey roast me"), ("start", "light_roast"))
        self.assertEqual(gm.detect_command("Start desk DJ mode"), ("start", "desk_dj"))
        self.assertEqual(gm.detect_command("stop party mode"), ("stop", ""))

        info = gm.activate("twenty_questions", room_id="living_room")
        self.assertEqual(info["mode"], "twenty_questions")
        self.assertEqual(gm.record_turn(), 1)
        self.assertIn("1/20", gm.prompt_overlay())
        self.assertEqual(gm.stop(), "twenty_questions")
        self.assertIsNone(gm.active_mode)


if __name__ == "__main__":
    unittest.main()
