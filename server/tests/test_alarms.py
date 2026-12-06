"""Alarms that come back every weekday, alarms on a named day, and an alarm that rings until you're up."""

import asyncio
import datetime
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from brain.fast_path import FastPathRouter
from tools.home_assistant import HomeAssistantClient
from tools.reminders import (ReminderManager, describe_repeat, next_on_days, parse_repeat, parse_when, repeat_days,
                             when_words)
from tools.tasks import TaskTracker
from tools.timers import TimerManager


class RepeatTests(unittest.TestCase):
    def test_what_you_might_say(self):
        for said, want in (("7am every weekday", "weekdays"), ("every day at 6", "daily"), ("daily at 8", "daily"),
                           ("every monday and thursday at 6", "0,3"), ("mondays at 7", "0"),
                           ("at 9 on weekends", "weekends"), ("on saturday at 9am", ""), ("tomorrow at 7", "")):
            self.assertEqual(parse_repeat(said), want, said)
        self.assertEqual(describe_repeat("0,3"), "every Monday and Thursday")
        self.assertEqual(repeat_days("weekends"), {5, 6})

    def test_next_on_days_keeps_the_clock_time(self):
        friday_7 = datetime.datetime(2026, 12, 11, 7, 0).timestamp()      # a Friday
        nxt = datetime.datetime.fromtimestamp(next_on_days(friday_7, repeat_days("weekdays"), after=friday_7))
        self.assertEqual((nxt.weekday(), nxt.hour, nxt.minute), (0, 7, 0))   # Monday, 7:00

    def test_a_named_day(self):
        at = datetime.datetime.fromtimestamp(parse_when("saturday at 9am"))
        self.assertEqual((at.weekday(), at.hour), (5, 9))
        self.assertGreater(at.timestamp(), time.time())
        self.assertLessEqual(at.timestamp() - time.time(), 7 * 86400)

    def test_when_words(self):
        now = datetime.datetime(2026, 12, 7, 12, 0).timestamp()
        self.assertEqual(when_words(datetime.datetime(2026, 12, 7, 18, 0).timestamp(), now=now), "6:00 PM")
        self.assertEqual(when_words(datetime.datetime(2026, 12, 8, 7, 0).timestamp(), now=now), "tomorrow at 7:00 AM")
        self.assertEqual(when_words(datetime.datetime(2026, 12, 12, 9, 0).timestamp(), now=now), "Saturday at 9:00 AM")


class StoreTests(unittest.TestCase):
    def test_a_repeating_alarm_comes_back(self):
        mgr = ReminderManager(":memory:")
        rec = mgr.add_reminder("Alarm", time.time() + 60, kind="alarm", repeat="daily")
        self.assertIn("every day", rec["when_str"])
        fired = asyncio.run(mgr.check_due(now=rec["fire_at"] + 1))
        self.assertEqual(len(fired), 1)
        self.assertIn("next_str", fired[0])
        pending = mgr.list_pending()
        self.assertEqual(len(pending), 1)                             # still there
        self.assertAlmostEqual(pending[0]["fire_at"] - rec["fire_at"], 86400, delta=3700)   # (a DST day is 23/25 h)
        once = mgr.add_reminder("Dentist", time.time() + 60)
        asyncio.run(mgr.check_due(now=once["fire_at"] + 1))
        self.assertEqual([r["title"] for r in mgr.list_pending()], ["Alarm"])

    def test_an_older_database_gets_the_column(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.db"
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, "
                        "kind TEXT NOT NULL DEFAULT 'reminder', fire_at REAL NOT NULL, room_id TEXT NOT NULL DEFAULT "
                        "'default', status TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL)")
            con.execute("INSERT INTO reminders (title, fire_at, created_at) VALUES ('old one', ?, ?)",
                        (time.time() + 600, time.time()))
            con.commit()
            con.close()
            mgr = ReminderManager(path)
            self.assertEqual(mgr.list_pending()[0]["title"], "old one")
            mgr.add_reminder("Alarm", time.time() + 60, kind="alarm", repeat="weekdays")
            mgr.close()


class SpokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ringing = False
        self.calls: list[dict] = []

        def fake_sound(cmd, room):
            self.calls.append(cmd)
            if cmd["action"] == "status":
                return {"ok": self.ringing, "kind": "alarm", "title": "Alarm"}
            if cmd["action"] == "snooze":
                self.ringing = False
                return {"ok": True, "until_str": "7:09 AM"}
            if cmd["action"] == "stop":
                self.ringing = False
                return {"ok": True, "next_str": "tomorrow at 7:00 AM"}
            return {"ok": False}

        self.reminders = ReminderManager(":memory:")
        self.router = FastPathRouter(HomeAssistantClient(), TimerManager(), TaskTracker(":memory:"),
                                     reminders=self.reminders, sound=fake_sound)

    def say(self, text):
        return self.router.try_handle(text, room_id="bedroom")

    def test_setting_them(self):
        r = self.say("wake me up every weekday at 7am")
        self.assertEqual(r.reply, "Alarm set for 7:00 AM every weekday.")
        r = self.say("set an alarm for saturday at 9am")
        self.assertEqual(datetime.datetime.fromtimestamp(r.data["reminder"]["fire_at"]).weekday(), 5)
        r = self.say("remind me to take out the trash every tuesday at 7pm")
        self.assertEqual(r.data["reminder"]["title"], "take out the trash")
        self.assertEqual(r.data["reminder"]["repeat"], "1")
        self.assertIn("every Tuesday", r.reply)

    def test_snooze_and_up(self):
        self.assertEqual(self.say("snooze").reply, "No alarm is ringing.")
        self.ringing = True
        r = self.say("snooze for 5 minutes")
        self.assertEqual(self.calls[-1], {"action": "snooze", "seconds": 300})
        self.assertIn("7:09 AM", r.reply)
        self.ringing = True
        self.say("ten more minutes")
        self.assertEqual(self.calls[-1]["seconds"], 600)
        self.ringing = True
        r = self.say("I'm up")
        self.assertEqual(r.reply, "Alarm off. Next one tomorrow at 7:00 AM.")
        self.ringing = True
        self.assertEqual(self.say("stop").intent, "alarm_off")


class RingTests(unittest.TestCase):
    def test_it_rings_then_snoozes(self):
        from brain import main, sound

        class Sink(sound.Sink):
            name = "robot"

            def __init__(self):
                self.log = []

            async def start(self, playing, volume):
                self.log.append(("start", playing.kind))

            async def frame(self, pcm):
                self.log.append(("frame",))

            async def stop(self):
                self.log.append(("stop",))

        sink = Sink()
        said: list[str] = []

        async def fake_say(line, *a, **kw):
            said.append(line)

        async def nothing(*a, **kw):
            return None

        async def run():
            item = {"id": 1, "title": "Alarm", "kind": "alarm", "next_str": "tomorrow at 7:00 AM"}
            await main._on_reminder_fire(item, "bedroom")
            await asyncio.sleep(0.3)
            ringing = main.jukebox.status()
            res = await main._sound_request({"action": "snooze", "seconds": 300}, "bedroom")
            return ringing, res

        mgr = ReminderManager(":memory:")
        with patch.object(main, "_sound_sink", lambda: sink), patch.object(main, "say", fake_say), \
                patch.object(main, "wake_up", nothing), patch.object(main, "send_to_robot", nothing), \
                patch.object(main, "play_trick", nothing), patch.object(main, "_broadcast_hub_state", nothing), \
                patch.object(main, "reminder_manager", mgr):
            ringing, res = asyncio.run(run())
        self.assertEqual(ringing["kind"], "alarm")
        self.assertIn(("start", "alarm"), sink.log)
        self.assertTrue(said and "larm" in said[0])
        self.assertTrue(res["ok"])
        snoozed = mgr.list_pending()
        self.assertEqual(len(snoozed), 1)
        self.assertAlmostEqual(snoozed[0]["fire_at"] - time.time(), 300, delta=5)
        self.assertIsNone(main.jukebox.now)
        self.assertIsNone(main.jukebox.paused_at)      # "resume" can't bring an alarm back


if __name__ == "__main__":
    unittest.main()
