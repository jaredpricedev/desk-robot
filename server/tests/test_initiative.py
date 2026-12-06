"""When he speaks up on his own, and the many times he doesn't. No network, no robot."""

import asyncio
import time
import unittest
from unittest.mock import patch

from brain import initiative
from brain.initiative import Initiative, State
from memory.store import MemoryStore

NOON = time.mktime((2026, 12, 7, 12, 0, 0, 0, 0, -1))
HOUR = 3600.0


def calm(now: float = NOON, **kw) -> State:
    """Someone's around, nothing going on."""
    base = dict(now=now, hour=time.localtime(now).tm_hour, present=True, since_human_s=1e9)
    base.update(kw)
    return State(**base)


class RuleTests(unittest.TestCase):
    def test_quiet_hours_wrap_past_midnight(self):
        i = Initiative(quiet_hours=(22, 7))
        for hour, quiet in ((23, True), (3, True), (6, True), (7, False), (12, False), (21, False)):
            self.assertEqual(i.quiet_reason(calm(hour=hour)) == "quiet hours", quiet, hour)

    def test_every_reason_to_keep_quiet(self):
        i = Initiative()
        self.assertIsNone(i.quiet_reason(calm()))
        for kw, why in (({"sent_to_sleep": True}, "told to sleep"), ({"focus": True}, "focus session"),
                        ({"busy": True}, "busy"), ({"since_human_s": 30}, "mid-conversation"),
                        ({"muted": True}, "muted")):
            self.assertEqual(i.quiet_reason(calm(**kw)), why)

    def test_gaps_between_lines(self):
        i = Initiative(min_gap_s=1200)
        self.assertTrue(i.may("follow_up", calm()))
        i.spoke("follow_up", NOON)
        self.assertFalse(i.may("arrival", calm(NOON + 600)))       # one line every twenty minutes
        self.assertTrue(i.may("arrival", calm(NOON + 1300)))
        self.assertFalse(i.may("follow_up", calm(NOON + 1300)))    # its own wait is longer
        self.assertTrue(i.may("follow_up", calm(NOON + 2 * HOUR + 1)))

    def test_the_switch(self):
        with patch.object(initiative.config, "PROACTIVE", False):
            self.assertFalse(Initiative().may("arrival", calm()))

    def test_arrivals(self):
        i = Initiative()
        self.assertIsNone(i.arrival(True, NOON))                   # just started: no idea how long it's been
        self.assertIsNone(i.arrival(True, NOON + HOUR))            # still around
        self.assertIsNone(i.arrival(False, NOON + 2 * HOUR))
        self.assertIsNone(i.arrival(False, NOON + 4 * HOUR))
        self.assertAlmostEqual(i.arrival(True, NOON + 5 * HOUR), 4 * HOUR)   # last seen at NOON + 1h

    def test_rain(self):
        i = Initiative()
        self.assertFalse(i.rain_turned(20, NOON))                  # the morning's baseline
        self.assertFalse(i.rain_turned(45, NOON + HOUR))           # up, but not likely
        self.assertTrue(i.rain_turned(70, NOON + 2 * HOUR))
        self.assertFalse(i.rain_turned(70, NOON + 3 * HOUR))       # once per jump
        self.assertFalse(i.rain_turned(90, NOON + 24 * HOUR))      # a new day: a new baseline

    def test_first_hello_has_the_brief(self):
        p = initiative.arrival_prompt("Sam", 9 * HOUR, True, "Sunny, high of 70.", "Dentist at 3:00 PM")
        self.assertIn("after 9 hours, the first time today", p)
        self.assertIn("Dentist at 3:00 PM", p)
        self.assertIn("Sunny", p)
        self.assertNotIn("calendar", initiative.arrival_prompt("Sam", 3 * HOUR, False))
        self.assertIn("after 3 days", initiative.arrival_prompt("Sam", 72 * HOUR, True))


class TickTests(unittest.TestCase):
    """The brain's side: a due follow-up gets asked once, and not while you're mid-conversation."""

    def test_follow_up_asked_once(self):
        from brain import main

        said: list[tuple[str, str]] = []

        async def fake_speak_up(kind, prompt):
            main.speaking_up.spoke(kind, NOON)
            said.append((kind, prompt))

        store = MemoryStore(":memory:")
        store.add_memory("commitment", "how the job interview went", user_name=main.active_user_name,
                         due_at=NOON - HOUR)
        saved = (main.memory_store, main.speaking_up, main._last_human_at, main._sent_to_sleep, main._weather_checked)
        try:
            main.memory_store, main.speaking_up = store, Initiative(min_gap_s=1200, quiet_hours=(22, 7))
            main.speaking_up.last_present_at = NOON - 60   # around a minute ago: not an arrival
            main._sent_to_sleep, main._weather_checked = False, NOON
            with patch.object(main, "_speak_up", fake_speak_up):
                main._last_human_at = NOON - 30            # talking right now: not now
                self.assertIsNone(asyncio.run(main.initiative_tick(NOON)))
                main._last_human_at = NOON - 300           # a few minutes ago: still around, not busy
                self.assertEqual(asyncio.run(main.initiative_tick(NOON)), "follow_up")
                self.assertIn("how the job interview went", said[0][1])
                later = NOON + 3 * HOUR
                main._last_human_at, main._weather_checked = later - 300, later   # around, weather just checked
                main.speaking_up.last_present_at = later - 15                     # (all along: not an arrival)
                self.assertIsNone(asyncio.run(main.initiative_tick(later)))   # asked once: gone
                self.assertEqual(len(said), 1)
        finally:
            (main.memory_store, main.speaking_up, main._last_human_at, main._sent_to_sleep,
             main._weather_checked) = saved


if __name__ == "__main__":
    unittest.main()
