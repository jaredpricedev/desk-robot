"""His mood: things nudge it, it settles back toward where it rests (energy following the time of day), it's kept
across restarts, and it reaches the model as words. No network."""

import tempfile
import unittest
from pathlib import Path

from memory import EVENTS, MemoryStore, Mood, MoodVector, describe, events_in_words
from memory.mood import HALF_LIFE_S, RESTING, resting_energy


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def noon(_t):
    return 12.0


class MoodTests(unittest.TestCase):
    def test_things_that_happen_nudge_it(self):
        clock = Clock()
        mood = Mood(MoodVector(), clock=clock, hour_at=noon)
        before = mood.now().to_dict()
        self.assertTrue(mood.feel("insulted"))
        self.assertAlmostEqual(mood.vector.sass, before["sass"] + EVENTS["insulted"]["sass"], places=3)
        self.assertLess(mood.vector.energy, before["energy"])
        self.assertEqual(mood.last_event, "insulted")
        self.assertFalse(mood.feel("no such thing"))

    def test_it_settles_back_by_half_each_half_life(self):
        clock = Clock()
        mood = Mood(MoodVector(sass=1.0), clock=clock, hour_at=noon)
        clock.t += HALF_LIFE_S
        self.assertAlmostEqual(mood.now().sass, RESTING["sass"] + (1.0 - RESTING["sass"]) / 2, places=2)
        clock.t += 10 * HALF_LIFE_S
        self.assertAlmostEqual(mood.now().sass, RESTING["sass"], places=2)

    def test_energy_follows_the_time_of_day(self):
        self.assertLess(resting_energy(3), resting_energy(10))
        self.assertLess(resting_energy(22), resting_energy(18))
        self.assertAlmostEqual(resting_energy(0), resting_energy(24))
        clock = Clock()
        hour = {"h": 3.0}
        mood = Mood(MoodVector(energy=0.9), clock=clock, hour_at=lambda _t: hour["h"])
        clock.t += 6 * 3600
        self.assertAlmostEqual(mood.now().energy, resting_energy(3), places=2)   # a night: tired
        hour["h"] = 10.0
        clock.t += 6 * 3600
        self.assertAlmostEqual(mood.now().energy, resting_energy(10), places=2)  # mid-morning: up again

    def test_many_nudges_stay_in_range(self):
        mood = Mood(MoodVector(), clock=Clock(), hour_at=noon)
        for _ in range(50):
            mood.feel("insulted")
            mood.feel("phone_caught")
        for k, v in mood.now().to_dict().items():
            self.assertTrue(0.0 <= v <= 1.0, k)
        self.assertEqual(mood.vector.sass, 1.0)

    def test_words(self):
        self.assertEqual(events_in_words("thanks Rocky, good job"), ["talked_to", "praised"])
        self.assertEqual(events_in_words("oh shut up"), ["talked_to", "insulted"])
        self.assertEqual(events_in_words("what's the weather"), ["talked_to"])
        self.assertEqual(events_in_words("   "), [])
        self.assertEqual(events_in_words("thanks for nothing, you're useless"), ["talked_to", "insulted"])

    def test_described_in_words_not_numbers(self):
        self.assertIn("your usual self", describe(MoodVector(energy=0.6, curiosity=0.7, sass=0.4,
                                                             focus_strictness=0.5)))
        tired_sassy = describe(MoodVector(energy=0.2, curiosity=0.7, sass=0.8, focus_strictness=0.5))
        self.assertIn("drowsy", tired_sassy)
        self.assertIn("sassy", tired_sassy)
        self.assertNotIn("0.", tired_sassy)

    def test_kept_across_restarts_and_settled_for_the_time_away(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "companion.db"
            store = MemoryStore(db)
            self.assertEqual(store.load_mood_state()[1], None)
            store.save_mood(MoodVector(sass=0.95))
            vector, saved_at = store.load_mood_state()
            store.close()
            self.assertEqual(vector.sass, 0.95)
            clock = Clock(saved_at + 3 * HALF_LIFE_S)   # back three half-lives later
            mood = Mood(vector, saved_at, clock=clock, hour_at=noon)
            self.assertAlmostEqual(mood.now().sass, RESTING["sass"] + (0.95 - RESTING["sass"]) / 8, places=2)

    def test_prompt_carries_the_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "companion.db")
            prompt = store.build_context_prompt(now_hour=9, mood=MoodVector(energy=0.9))
            store.close()
            self.assertIn("buzzing with energy", prompt)


if __name__ == "__main__":
    unittest.main()
