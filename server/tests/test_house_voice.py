"""Rocky's words for the house's quick replies, and the note that tells him where he is. No network."""

import random
import unittest

from brain import house_voice
from brain.fast_path import FastPathRouter
from tools.home_assistant import HomeAssistantClient
from tools.reminders import ReminderManager
from tools.tasks import TaskTracker
from tools.timers import TimerManager


class HouseVoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.router = FastPathRouter(HomeAssistantClient(), TimerManager(), TaskTracker(":memory:"),
                                     reminders=ReminderManager(":memory:"))
        self.rng = random.Random(7)

    def said(self, cmd: str) -> tuple[str, str]:
        fp = self.router.try_handle(cmd, room_id="kitchen")
        self.assertIsNotNone(fp, cmd)
        return fp.reply, house_voice.voice(fp.intent, fp.data, fp.reply, fp.emotion, self.rng)

    def test_he_says_the_facts_his_way(self):
        plain, rocky = self.said("set a timer for 12 minutes for pasta")
        self.assertEqual(plain, "Timer set for 12 minutes for pasta.")   # the label parses cleanly now
        self.assertIn("12 minutes", rocky)
        self.assertIn("pasta", rocky)
        self.assertNotEqual(rocky, plain)
        plain, rocky = self.said("add milk to my shopping list")
        self.assertIn("ilk", rocky)
        self.assertIn("shopping", rocky)
        plain, rocky = self.said("wake me up at 7am")
        self.assertIn("7:00 AM", rocky)

    def test_a_failure_stays_plain(self):
        plain, rocky = self.said("turn off the kitchen lights")   # Home Assistant isn't set up here
        self.assertEqual(rocky, plain)

    def test_not_the_same_line_twice_in_a_row(self):
        lines = [self.said("set a timer for 5 minutes")[1] for _ in range(12)]
        self.assertTrue(all(a != b for a, b in zip(lines, lines[1:])))

    def test_list_names(self):
        self.assertEqual(self.said("add call mom to my list")[0], "Added call mom to your tasks list.")

    def test_timer_done(self):
        self.assertIn("Pasta", house_voice.timer_done("pasta", self.rng))
        self.assertNotIn("timer timer", house_voice.timer_done("5 minutes timer", self.rng).lower())


class WhereNoteTests(unittest.TestCase):
    def test_the_mirror_knows_the_robot_is_elsewhere(self):
        from brain import main

        class C:
            def __init__(self, room, kind):
                self.room_id, self.device_type = room, kind

        robot, mirror = C("office", "desk_robot"), C("hallway", "magic_mirror")
        reg = main.hub_registry
        old = (reg.active_robot, reg.all_clients, main._turn_source)
        try:
            reg.active_robot = lambda: robot
            reg.all_clients = lambda: [robot, mirror]
            main._turn_source = ("hallway", "magic_mirror")
            note = main.where_note()
            self.assertIn("the hallway, asked through the mirror", note)
            self.assertIn("robot body is in the office", note)
            main._turn_source = None
            note = main.where_note()
            self.assertIn("the office, asked through the desk robot", note)
            self.assertIn("mirror in the hallway", note)
        finally:
            reg.active_robot, reg.all_clients, main._turn_source = old


class MainNamesTests(unittest.TestCase):
    def test_no_top_level_name_is_defined_twice(self):
        """main.py is long: a new global with an old one's name (a connection counter and a greeting were both
        "_greeting" once) silently breaks the older code."""
        import ast
        import collections
        from pathlib import Path

        tree = ast.parse((Path(__file__).resolve().parents[1] / "brain" / "main.py").read_text())
        seen = collections.defaultdict(list)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [node.name]
            elif isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names = [node.target.id]
            else:
                names = []
            for n in names:
                seen[n].append(node.lineno)
        self.assertEqual({k: v for k, v in seen.items() if len(v) > 1}, {})


if __name__ == "__main__":
    unittest.main()
