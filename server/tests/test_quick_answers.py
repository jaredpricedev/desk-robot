"""Answers without the model: party modes before the home's scenes, and Home Assistant never on the event loop."""

import asyncio
import threading
import time
import unittest
from unittest.mock import patch

from brain import main


class QuickAnswerTests(unittest.TestCase):
    def run_quick(self, text: str, try_handle):
        said: list[str] = []

        async def fake_say(line, *a, **kw):
            said.append(line)

        async def nothing(*a, **kw):
            return None

        with patch.object(main, "say", fake_say), patch.object(main, "send_to_robot", nothing), \
                patch.object(main, "_broadcast_hub_state", nothing), patch.object(main, "_play_fast_path_trick", nothing), \
                patch.object(main.fast_path_router, "try_handle", try_handle):
            answered = asyncio.run(main._quick_answer(text, "office"))
        return answered, said

    def test_dj_mode_is_the_party_mode_not_a_home_scene(self):
        def never(*a, **kw):
            raise AssertionError("went to the home's scenes")

        try:
            answered, said = self.run_quick("start DJ mode", never)
            self.assertTrue(answered)
            self.assertEqual(main.guest_modes.active_mode, "desk_dj")
            self.assertIn("DJ", said[0])
        finally:
            main.guest_modes.stop()

    def test_a_slow_home_assistant_doesnt_freeze_him(self):
        where: list = []

        def slow(text, room_id="default"):
            where.append(threading.current_thread() is threading.main_thread())
            time.sleep(0.3)
            return None

        ticks: list[float] = []

        async def run():
            async def tick():
                for _ in range(5):
                    ticks.append(time.time())
                    await asyncio.sleep(0.05)
            with patch.object(main.fast_path_router, "try_handle", slow):
                _, answered = await asyncio.gather(tick(), main._quick_answer("turn on the porch light", "office"))
            return answered

        self.assertFalse(asyncio.run(run()))
        self.assertEqual(where, [False])
        self.assertEqual(len(ticks), 5)
        self.assertLess(ticks[-1] - ticks[0], 0.29)   # the loop kept going while Home Assistant thought


if __name__ == "__main__":
    unittest.main()
