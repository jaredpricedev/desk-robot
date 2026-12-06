"""Who's talking: voice prints, face prints, introductions. No models here (they download on first use): made-up
prints stand in for them, and the features are checked by what they must do."""

import asyncio
import time
import unittest
from unittest.mock import patch

import numpy as np

from brain import main, people
from brain.people import People, Speakers, fbank, introduction
from memory.store import MemoryStore

RNG = np.random.default_rng(7)


def person(dims: int = 256) -> np.ndarray:
    v = RNG.normal(size=dims)
    return v / np.linalg.norm(v)


def clip_of(who: np.ndarray, noise: float = 0.35) -> np.ndarray:
    """Another clip of the same voice: close to theirs, not the same."""
    v = who + noise * RNG.normal(size=who.shape) / np.sqrt(len(who))
    return v / np.linalg.norm(v)


class FbankTests(unittest.TestCase):
    def test_frames_and_bins(self):
        f = fbank(np.zeros(16000) + 1e-3 * RNG.normal(size=16000))
        self.assertEqual(f.shape, (98, 80))           # 25 ms frames every 10 ms over one second
        self.assertEqual(fbank(np.zeros(300)).shape, (0, 80))

    def test_mean_normalized_so_loudness_does_not_matter(self):
        t = np.arange(16000) / 16000
        quiet = 0.05 * np.sin(2 * np.pi * 440 * t) + 1e-3 * RNG.normal(size=16000)
        f = fbank(quiet)
        self.assertLess(np.abs(f.mean(axis=0)).max(), 1e-3)
        np.testing.assert_allclose(fbank(quiet * 8), f, atol=1e-3)

    def test_a_tone_lands_in_its_band(self):
        t = np.arange(16000) / 16000
        for hz in (300, 1000, 3000):
            audio = 1e-3 * RNG.normal(size=32000)
            audio[16000:] += 0.3 * np.sin(2 * np.pi * hz * t)          # quiet, then a tone
            f = fbank(audio)
            rise = f[110:].mean(axis=0) - f[:90].mean(axis=0)
            want = int(np.argmax(people._BANKS[:, round(hz * 512 / 16000)]))   # the mel band over that frequency
            self.assertLessEqual(abs(int(np.argmax(rise)) - want), 1, hz)


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.book = People(MemoryStore(":memory:"))
        self.sam, self.alex = person(), person()

    def test_match_and_margin(self):
        for _ in range(3):
            self.book.add("Sam", "voice", clip_of(self.sam), role="household")
            self.book.add("Alex", "voice", clip_of(self.alex))
        m = self.book.match("voice", clip_of(self.sam))
        self.assertEqual((m.name, m.role), ("Sam", "household"))
        self.assertTrue(m.learn)
        self.assertEqual(self.book.match("voice", clip_of(self.alex)).role, "guest")
        self.assertIsNone(self.book.match("voice", person()).name)         # a stranger
        halfway = self.sam + self.alex
        self.assertIsNone(self.book.match("voice", halfway).name)          # too close to call

    def test_prints_are_capped_and_forgotten(self):
        for _ in range(people.MAX_PRINTS + 5):
            self.book.add("Sam", "voice", clip_of(self.sam))
        self.assertEqual(self.book.count("Sam", "voice"), people.MAX_PRINTS)
        self.book.add("Sam", "face", person(128))
        self.assertEqual(self.book.forget("sam"), people.MAX_PRINTS + 1)
        self.assertEqual(self.book.names(), [])


class SpeakersTests(unittest.TestCase):
    def setUp(self):
        self.book = People(MemoryStore(":memory:"))
        self.who = Speakers(self.book, "Jordan", ["Jordan", "Riley"])
        self.jordan, self.sam, self.riley = person(), person(), person()

    def meet(self, name, voice, t):
        self.assertEqual(self.who.introduce(name, None, now=t), "new")
        for i in range(people.ENROLL_CLIPS):
            self.assertEqual(self.who.heard(clip_of(voice), now=t + 10 + i).name.lower(), name.lower())
        self.assertIsNone(self.who.enrolling)

    def test_nobody_known_is_the_old_behaviour(self):
        turn = self.who.heard(person(), now=0)
        self.assertEqual((turn.name, turn.role, turn.known), ("Jordan", "unknown", False))

    def test_meeting_people(self):
        self.meet("jordan", self.jordan, 0)               # the first one is household
        self.assertEqual(self.book.role("Jordan"), "household")
        self.meet("Sam", self.sam, 1000)                   # not on the household list: a guest
        self.assertEqual(self.book.role("Sam"), "guest")
        self.meet("Riley", self.riley, 2000)               # on the list
        self.assertEqual(self.book.role("Riley"), "household")

        turn = self.who.heard(clip_of(self.jordan), now=5000)
        self.assertEqual((turn.name, turn.role, turn.known), ("Jordan", "household", True))
        turn = self.who.heard(None, now=5030)              # "yes": too short to tell, but it's still them
        self.assertEqual((turn.name, turn.role), ("Jordan", "unknown"))
        turn = self.who.heard(clip_of(self.sam), now=5040)
        self.assertEqual((turn.name, turn.role), ("Sam", "guest"))
        turn = self.who.heard(person(), now=5050)          # nobody he knows
        self.assertEqual((turn.name, turn.role, turn.known), ("a guest", "guest", False))
        turn = self.who.heard(None, now=5060)              # and no assuming after that
        self.assertEqual((turn.name, turn.known), ("Jordan", False))

    def test_a_name_is_not_a_key(self):
        self.meet("Jordan", self.jordan, 0)
        self.assertEqual(self.who.introduce("Jordan", clip_of(self.sam), now=100), "not_you")
        self.assertEqual(self.who.introduce("Jordan", clip_of(self.jordan), now=200), "known")
        self.assertEqual(self.who.introduce("Jordan", None, now=300), "again")

    def test_someone_else_talking_during_enrollment_is_left_out(self):
        self.meet("Jordan", self.jordan, 0)
        self.who.introduce("Sam", None, now=100)
        before = self.book.count("Jordan", "voice")
        self.assertEqual(self.who.heard(clip_of(self.jordan, 0.1), now=110).name, "Jordan")
        self.assertEqual(self.book.count("Sam", "voice"), 0)
        self.assertGreaterEqual(self.book.count("Jordan", "voice"), before)


class IntroductionTests(unittest.TestCase):
    def test_what_counts(self):
        for said, want in (("My name is Sam.", ("name", "Sam")), ("my name is sam", ("name", "Sam")),
                           ("Hi, I'm Sam.", ("name", "Sam")), ("I'm Mary Jane", ("name", "Mary Jane")),
                           ("call me Jo, Rocky.", ("name", "Jo")), ("It's Sam", ("name", "Sam")),
                           ("Who am I?", ("who", "")), ("do you know who I am", ("who", "")),
                           ("learn my voice", ("learn", "")), ("Forget my voice.", ("forget", ""))):
            self.assertEqual(introduction(said), want, said)
        for said in ("I'm tired.", "I'm home", "I'm going to bed", "This is great", "I am Leaving", "call me later",
                     "i'm sam", "I'm Rocky"):
            self.assertIsNone(introduction(said), said)


class BrainTests(unittest.TestCase):
    """In the brain: each turn's speaker, introductions, faces."""

    def setUp(self):
        self.book = People(MemoryStore(":memory:"))
        self.saved = {k: getattr(main, k) for k in ("people_book", "speakers", "active_user_name", "speaker_role",
                                                    "_turn_voice", "_turn_source", "faces_seen", "_voice_known",
                                                    "_face_learned", "_speaker_known", "voice_model")}
        main.people_book = self.book
        main.speakers = Speakers(self.book, main.config.HUMAN_NAME, [main.config.HUMAN_NAME])
        main.faces_seen, main._face_learned, main._voice_known = {}, {}, ("", 0.0)
        main._turn_source, main._turn_voice = None, None
        self.me, self.sam = person(), person()
        self.said: list[str] = []

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(main, k, v)

    def introduce(self, text, voice=None):
        async def fake_say(line, *a, **kw):
            self.said.append(line)

        main._turn_voice = voice
        with patch.object(main, "say", fake_say), patch.object(main, "brain", None):
            main._who_is_talking()
            return asyncio.run(main._introductions(text))

    def test_introductions_then_recognized(self):
        me = main.config.HUMAN_NAME
        self.assertTrue(self.introduce(f"My name is {me}"))
        self.assertIn("Nice to meet you", self.said[-1])
        for _ in range(people.ENROLL_CLIPS):
            main._turn_voice = clip_of(self.me)
            main._who_is_talking()
        main._turn_voice = clip_of(self.me)
        main._who_is_talking()
        self.assertEqual((main.active_user_name, main.speaker_role), (me, "household"))   # unlock-worthy

        self.introduce("I'm Sam")
        for _ in range(people.ENROLL_CLIPS):
            main._turn_voice = clip_of(self.sam)
            main._who_is_talking()
        main._turn_voice = clip_of(self.sam)
        main._who_is_talking()
        self.assertEqual((main.active_user_name, main.speaker_role), ("Sam", "guest"))
        self.assertEqual(main._said_by("what's on my calendar"), "[Sam] what's on my calendar")
        self.assertIn("Sam", main._who_note())

        self.assertTrue(self.introduce("who am I?", clip_of(self.sam)))
        self.assertEqual(self.said[-1], "You're Sam.")
        self.assertFalse(self.introduce("what's the weather"))

    def test_a_stranger(self):
        self.introduce(f"My name is {main.config.HUMAN_NAME}")
        for _ in range(people.ENROLL_CLIPS):
            main._turn_voice = clip_of(self.me)
            main._who_is_talking()
        main._turn_voice = person()
        main._who_is_talking()
        self.assertEqual((main.active_user_name, main.speaker_role), ("a guest", "guest"))
        self.assertIn("don't know", main._who_note())
        self.introduce("who am I", person())
        self.assertIn("What's your name", self.said[-1])

    def test_faces_learned_from_a_known_voice(self):
        main._voice_known = ("Sam", time.time())
        main.people_book.add("Sam", "voice", self.sam)
        face = person(128)
        names = main._note_faces([([0, 0, 90, 90], clip_of(face, 0.1))], time.time())
        self.assertEqual(names, ["Sam"])
        main._voice_known = ("", 0.0)
        main._face_learned.clear()
        main.faces_seen.clear()
        self.assertEqual(main._note_faces([([0, 0, 90, 90], clip_of(face, 0.1))], time.time()), ["Sam"])
        self.assertEqual(main._face_here(), "Sam")
        self.assertEqual(main._note_faces([([0, 0, 90, 90], person(128))], time.time()), [])   # someone else

    def test_the_voice_rides_with_what_was_heard(self):
        seen = []

        async def fake_handle(item):
            seen.append((item, main._turn_voice))
            if len(seen) == 2:
                raise asyncio.CancelledError

        async def run():
            main.heard = asyncio.Queue()
            main.heard.put_nowait(("hello there", 1.0, 2.0, 3.0, None, "print"))
            main.heard.put_nowait(("and you", 4.0, 5.0, 6.0))
            try:
                await main.voice_loop()
            except asyncio.CancelledError:
                pass

        saved = (main.heard, main._handle_heard)
        try:
            main._handle_heard = fake_handle
            main._last_heard_line = ("", None, 0.0)
            asyncio.run(run())
        finally:
            main.heard, main._handle_heard = saved
        self.assertEqual(seen, [(("hello there", 1.0, 2.0, 3.0), "print"), (("and you", 4.0, 5.0, 6.0), None)])


if __name__ == "__main__":
    unittest.main()
