"""Eye tricks: the brain's messages, the stage-direction tags, and that the brain, firmware and web faces agree on
the list. No network."""

import re
import unittest
from pathlib import Path

from brain import eye_tricks
from brain.stage_directions import parse_stage_directions

ROOT = Path(__file__).resolve().parents[2]


class MessageTests(unittest.TestCase):
    def test_spell_keeps_what_the_font_has(self):
        self.assertEqual(eye_tricks.message("spell", "Hello, world!"),
                         {"type": "trick", "name": "spell", "arg": "Hello, world!"})
        self.assertEqual(eye_tricks.message("spell", "hi 🎉 ~there")["arg"], "hi there")
        self.assertEqual(len(eye_tricks.message("spell", "A" * 200)["arg"]), eye_tricks.MAX_TEXT)

    def test_objects_are_checked(self):
        self.assertEqual(eye_tricks.message("icon", "Sun, MOON")["arg"], "sun moon")
        self.assertEqual(eye_tricks.message("icon", "sun moon star")["arg"], "sun moon")   # one per eye
        self.assertEqual(eye_tricks.message("icon", "banana")["arg"], "heart")
        self.assertEqual(eye_tricks.message("pupils", "star heart")["arg"], "star")

    def test_count_is_a_small_number(self):
        self.assertEqual(eye_tricks.message("count", "go 5")["arg"], "5")
        self.assertEqual(eye_tricks.message("count", "500")["arg"], "99")
        self.assertEqual(eye_tricks.message("count")["arg"], "3")

    def test_hold_only_for_tricks_that_hold(self):
        self.assertEqual(eye_tricks.message("loading", ms=-1)["ms"], -1)
        self.assertEqual(eye_tricks.message("spell", "HI", ms=10 ** 9)["ms"], 60000)
        self.assertNotIn("ms", eye_tricks.message("orbit", ms=5000))
        self.assertNotIn("arg", eye_tricks.message("orbit", "whatever"))

    def test_stop_and_unknown(self):
        self.assertEqual(eye_tricks.message("STOP"), {"type": "trick", "name": "stop"})
        with self.assertRaises(ValueError):
            eye_tricks.message("cartwheel")


class ReactionTests(unittest.TestCase):
    def test_every_emotion_has_its_reactions_and_they_are_real(self):
        from brain.faces import EMOTIONS
        self.assertEqual(sorted(eye_tricks.REACTIONS), sorted(EMOTIONS))
        for emotion, options in eye_tricks.REACTIONS.items():
            for name, arg in options:
                msg = eye_tricks.message(name, arg)   # raises for a trick that doesn't exist
                self.assertEqual(msg.get("arg", ""), arg, (emotion, name))   # nothing cleaned away

    def test_reaction_picks_one_of_the_emotions(self):
        import random
        rng = random.Random(1)
        picks = {(m["name"], m.get("arg", "")) for m in (eye_tricks.reaction("love", rng) for _ in range(40))}
        self.assertEqual(picks, set(eye_tricks.REACTIONS["love"]))
        self.assertIsNone(eye_tricks.reaction("neutral"))
        self.assertIsNone(eye_tricks.reaction("no such emotion"))


class StageTagTests(unittest.TestCase):
    def test_tags_become_cues_and_are_never_spoken(self):
        spoken, cues = parse_stage_directions("[happy] [icon:bulb] Idea! Use magnet. [trick:count 5] Go.")
        self.assertEqual(spoken, "[happy] Idea! Use magnet. Go.")
        self.assertEqual([c.payload["trick"] for c in cues], ["icon", "count"])
        self.assertEqual(cues[0].payload["arg"], "bulb")
        self.assertEqual(cues[1].payload["arg"], "5")

    def test_spell_and_pupils(self):
        spoken, cues = parse_stage_directions("Yes yes yes. [spell:YES] [pupils:heart]")
        self.assertEqual(spoken, "Yes yes yes.")
        self.assertEqual([(c.payload["trick"], c.payload["arg"]) for c in cues], [("spell", "YES"), ("pupils", "heart")])

    def test_bad_tags_are_dropped_silently(self):
        for raw in ("Hi [trick:cartwheel] there", "Hi [spell:] there", "Hi [spell:🎉] there", "Hi [trick] there"):
            spoken, cues = parse_stage_directions(raw)
            self.assertEqual(spoken, "Hi there", raw)
            self.assertEqual(cues, [], raw)


class SameListEverywhereTests(unittest.TestCase):
    def test_firmware_and_web_have_the_same_tricks_and_objects(self):
        cpp = (ROOT / "firmware/src/eye_tricks.cpp").read_text()
        js = (ROOT / "web/face.js").read_text()
        table = cpp[cpp.index("kTricks[T_COUNT_OF]"):]
        fw_tricks = re.findall(r'^\s*\{"(\w+)",', table[:table.index("};")], re.M)
        web_block = js[js.index("const TRICKS = {"):js.index("const IDLE_TRICKS")]
        web_tricks = re.findall(r"^    (\w+): \{", web_block, re.M)
        self.assertEqual(fw_tricks, list(eye_tricks.TRICKS))
        self.assertEqual(web_tricks, list(eye_tricks.TRICKS))

        fw_icons = re.findall(r'"(\w+)"', cpp[cpp.index("kIcons[]"):cpp.index("kIconCount")])
        web_icons = re.findall(r'"(\w+)"', js[js.index("const ICONS = ["):].split("]", 1)[0])
        self.assertEqual(fw_icons, eye_tricks.ICONS)
        self.assertEqual(web_icons, eye_tricks.ICONS)

    def test_prompt_names_only_real_tricks(self):
        for name in re.findall(r"\[(?:trick|icon|pupils|spell):(\w+)", eye_tricks.PROMPT):
            if name not in ("NAME", "WORD"):
                self.assertTrue(name in eye_tricks.TRICKS or name in eye_tricks.ICONS or name.isupper(), name)


class FastPathAndListenTrickTests(unittest.TestCase):
    def test_fast_path_intents_play_matching_eye_tricks(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch
        from brain import main

        played: list[tuple] = []

        async def fake_play(name, arg=None, ms=0):
            played.append((name, arg, ms))
            return True

        async def run():
            with patch.object(main, "play_trick", fake_play):
                await main._play_fast_path_trick(SimpleNamespace(intent="light_on", data={}))
                await main._play_fast_path_trick(SimpleNamespace(intent="light_off", data={}))
                await main._play_fast_path_trick(SimpleNamespace(intent="task_add", data={}))
                await main._play_fast_path_trick(SimpleNamespace(intent="task_complete", data={}))
                await main._play_fast_path_trick(SimpleNamespace(intent="timer_cancel", data={}))
                await main._play_fast_path_trick(SimpleNamespace(intent="climate_mode", data={"hvac_mode": "cool"}))

        asyncio.run(run())
        self.assertEqual(
            played,
            [
                ("icon", "bulb", 0),
                ("icon", "moon", 0),
                ("icon", "check", 0),
                ("icon", "star", 0),
                ("icon", "x", 0),
                ("icon", "cloud", 0),
            ],
        )

    def test_speech_began_and_turn_ended_toggle_listen_equalizer(self):
        import asyncio
        import time
        from unittest.mock import patch
        from brain import main

        played: list[tuple] = []

        async def fake_play(name, arg=None, ms=0):
            played.append((name, arg, ms))
            return True

        async def noop(*args, **kwargs):
            return None

        async def run():
            old_awake = main.awake_until
            main.awake_until = time.time() + 60.0
            main._listening_trick = False
            try:
                with patch.object(main, "play_trick", fake_play), \
                     patch.object(main.reflex_dispatcher, "dispatch_vad_end", noop), \
                     patch.object(main, "request_snapshot", noop):
                    main.speech_began()
                    await asyncio.sleep(0.01)
                    main.turn_ended()
                    await asyncio.sleep(0.01)
            finally:
                main.awake_until = old_awake
                main._listening_trick = False

        asyncio.run(run())
        self.assertEqual(played, [("listen", None, 4000), ("stop", None, 0)])


if __name__ == "__main__":
    unittest.main()
