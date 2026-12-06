"""Routines: "good morning" and "good night" doing several things, and yours from routines.json. No network."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brain import routines
from brain.fast_path import FastPathRouter
from tools.home_assistant import HomeAssistantClient
from tools.reminders import ReminderManager
from tools.tasks import TaskTracker
from tools.timers import TimerManager


class FakeHA(HomeAssistantClient):
    def __init__(self):
        super().__init__(url="http://ha.invalid:8123", token="x")
        self.calls = []

    def call_service(self, domain, service, data=None):
        self.calls.append((domain, service, data))
        return {"ok": True, "status": 200}


class BookTests(unittest.TestCase):
    def test_built_in_and_yours(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "routines.json"
            path.write_text(json.dumps({"movie night": {"say": ["movie time"], "steps": ["dim the lights to 20%"]},
                                        "leaving": {"off": True},
                                        "good morning": {"news": True}}))
            book = routines.load(path)
        self.assertNotIn("leaving", book)
        self.assertTrue(book["good morning"]["news"])
        self.assertEqual(book["good morning"]["steps"], ["turn on the lights"])   # the rest stays
        self.assertEqual(routines.match("Hey Rocky, movie time!", book), "movie night")
        self.assertEqual(routines.match("run the movie night routine", book), "movie night")
        self.assertEqual(routines.match("Good night, Rocky.", book), "good night")
        self.assertIsNone(routines.match("good morning to you too, what's 2 plus 2", book))

    def test_a_broken_file_keeps_the_built_in_ones(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "routines.json"
            path.write_text("{nope")
            self.assertIn("good night", routines.load(path))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA()
        self.reminders = ReminderManager(":memory:")
        self.router = FastPathRouter(self.ha, TimerManager(), TaskTracker(":memory:"), reminders=self.reminders,
                                     routines=lambda: routines.load(Path("/nonexistent")), human=lambda: "Sam")

    def test_good_night(self):
        import time
        self.reminders.add_reminder("Alarm", time.time() + 3600, kind="alarm")
        r = self.router.try_handle("good night", room_id="bedroom")
        self.assertEqual(r.intent, "routine")
        self.assertTrue(r.data["sleep"])
        self.assertEqual([c[:2] for c in self.ha.calls], [("light", "turn_off"), ("lock", "lock")])
        self.assertEqual(self.ha.calls[0][2], {"entity_id": "all"})
        self.assertIn("Alarm set for", " ".join(r.data["facts"]))
        self.assertIn('Sam said "good night"', r.data["prompt"])
        self.assertIn("Do not use any abilities", r.data["prompt"])

    def test_a_step_that_fails_is_left_out(self):
        router = FastPathRouter(HomeAssistantClient(), TimerManager(), TaskTracker(":memory:"),
                                routines=lambda: routines.load(Path("/nonexistent")))
        r = router.try_handle("good morning", room_id="kitchen")
        self.assertEqual(r.data["done"], [])
        self.assertEqual(r.data["failed"], ["turn on the lights"])   # Home Assistant isn't set up here

    def test_spoken_plainly_then_asleep(self):
        from brain import main

        said, slept = [], []

        async def fake_say(line, *a, **kw):
            said.append(line)

        async def nothing(*a, **kw):
            return None

        async def fake_sleep():
            slept.append(True)

        fp = self.router.try_handle("good night", room_id="bedroom")
        with patch.object(main.config, "ROUTINES_IN_HIS_WORDS", False), patch.object(main, "say", fake_say), \
                patch.object(main, "send_to_robot", nothing), patch.object(main, "_broadcast_hub_state", nothing), \
                patch.object(main, "fall_asleep", fake_sleep):
            asyncio.run(main._routine_done(fp))
        self.assertTrue(said[0].startswith("Good night."))
        self.assertEqual(slept, [True])
        self.assertEqual(main.awake_until, 0.0)


if __name__ == "__main__":
    unittest.main()
