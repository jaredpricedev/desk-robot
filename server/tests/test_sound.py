"""Music and sleep sounds: what you asked for, the sounds themselves, and the player. No network, no robot."""

import asyncio
import time
import unittest

import numpy as np

from brain import sound
from brain.fast_path import FastPathRouter
from tools.home_assistant import HomeAssistantClient
from tools.tasks import TaskTracker
from tools.timers import TimerManager


class NameTests(unittest.TestCase):
    def test_what_you_might_say(self):
        for said, want in (("some jazz", ("radio", "sonic universe")), ("rain sounds", ("sleep", "rain")),
                           ("sleep sounds", ("sleep", "rain")), ("the radio", ("radio", "groove salad")),
                           ("ocean waves", ("sleep", "ocean")), ("brown noise", ("sleep", "brown noise")),
                           ("lo-fi", ("radio", "groove salad")), ("Groove Salad", ("radio", "groove salad"))):
            self.assertEqual(sound.resolve(said), want, said)
        for said in ("pictionary", "a game", "twenty questions", "Bohemian Rhapsody"):
            self.assertIsNone(sound.resolve(said), said)


class LoopTests(unittest.TestCase):
    def test_every_sleep_sound_loops_without_a_click(self):
        for name in sound.SLEEP_SOUNDS:
            x = sound.make_loop(name, seconds=6)
            self.assertLess(np.abs(x).max(), 0.95, name)
            self.assertGreater(np.sqrt(np.mean(x ** 2)), 0.05, name)               # audible
            step = np.mean(np.abs(np.diff(x)))
            self.assertLess(abs(float(x[0]) - float(x[-1])), 4 * step + 0.01, name)   # the wrap is like any step

    def test_frames(self):
        frames = sound.sleep_frames("pink noise")
        a, b = next(frames), next(frames)
        self.assertEqual(len(a), sound.FRAME_BYTES)
        self.assertNotEqual(a, b)


class FakeSink(sound.Sink):
    name = "robot"

    def __init__(self, plays_urls=False) -> None:
        self.plays_urls = plays_urls
        self.log: list = []

    async def start(self, playing, volume):
        self.log.append(("start", playing.name))

    async def frame(self, pcm):
        self.log.append(("frame", len(pcm)))

    async def stop(self):
        self.log.append(("stop",))

    async def volume(self, level):
        self.log.append(("volume", level))


class JukeboxTests(unittest.TestCase):
    def test_plays_pauses_for_his_voice_and_starts_again(self):
        busy = {"now": False}
        sink = FakeSink()

        async def run():
            box = sound.Jukebox(voice_busy=lambda s: busy["now"])
            await box.play(sound.Playing("sleep", "rain"), sink)
            await asyncio.sleep(0.3)
            busy["now"] = True
            await asyncio.sleep(0.3)
            paused_frames = sum(1 for x in sink.log if x[0] == "frame")
            await asyncio.sleep(0.3)
            self.assertEqual(paused_frames, sum(1 for x in sink.log if x[0] == "frame"))   # nothing while he talks
            busy["now"] = False
            await asyncio.sleep(0.3)
            self.assertTrue(await box.stop())
            return box

        box = asyncio.run(run())
        starts = [i for i, x in enumerate(sink.log) if x[0] == "start"]
        self.assertEqual(len(starts), 2)                  # once, and again after his voice cleared the speaker
        self.assertEqual(sink.log[-1], ("stop",))
        self.assertGreater(sum(1 for x in sink.log if x[0] == "frame"), 10)   # a second ahead, in 100 ms frames
        self.assertIsNone(box.now)
        self.assertIsNotNone(box.paused_at)               # "resume" brings it back

    def test_a_sleep_timer_fades_and_stops(self):
        sink = FakeSink()

        async def run():
            box = sound.Jukebox()
            await box.play(sound.Playing("sleep", "ocean", until=time.time() + 0.5), sink)
            self.assertLess(box._gain(box.now, box.now.until - 1.5), box.volume)   # fading by the end
            await asyncio.sleep(1.0)
            return box

        box = asyncio.run(run())
        self.assertIsNone(box.now)
        self.assertEqual(sink.log[-1], ("stop",))
        self.assertIsNone(box.paused_at)                  # it finished: nothing to resume

    def test_a_screen_streams_the_radio_itself(self):
        sink = FakeSink(plays_urls=True)

        async def run():
            box = sound.Jukebox()
            await box.play(sound.Playing("radio", "sonic universe", url="https://example.invalid/jazz"), sink)
            await asyncio.sleep(0.2)
            await box.set_volume(0.3)
            await box.stop()

        asyncio.run(run())
        self.assertEqual([x[0] for x in sink.log], ["start", "volume", "stop"])   # no frames from here


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[dict] = []
        self.playing = False

        def fake_sound(cmd, room):
            self.calls.append(cmd)
            act = cmd["action"]
            if act == "play":
                self.playing = True
                title = cmd["name"].title() if cmd["kind"] == "radio" else cmd["name"].capitalize()
                return {"ok": True, "kind": cmd["kind"], "name": cmd["name"], "title": title, "where": "robot",
                        "seconds": cmd.get("seconds") or (3600 if cmd["kind"] == "sleep" else 0)}
            if act == "status":
                return {"ok": self.playing, "kind": "radio", "title": "Sonic Universe"}
            if act == "stop":
                was, self.playing = self.playing, False
                return {"ok": was}
            if act == "volume":
                return {"ok": True, "volume": 0.75}
            return {"ok": False}

        self.router = FastPathRouter(HomeAssistantClient(), TimerManager(), TaskTracker(":memory:"), sound=fake_sound)

    def say(self, text):
        return self.router.try_handle(text, room_id="office")

    def test_play(self):
        r = self.say("play some jazz")
        self.assertEqual((r.intent, r.reply), ("sound_play", "Playing Sonic Universe."))
        r = self.say("play rain sounds for 30 minutes")
        self.assertEqual(self.calls[-1]["seconds"], 1800)
        self.assertEqual(r.reply, "Playing rain sounds for 30 minutes.")
        self.say("play white noise all night")
        self.assertEqual(self.calls[-1]["seconds"], 9 * 3600)
        self.assertIsNone(self.say("play pictionary"))

    def test_stop_only_takes_a_bare_stop_when_something_plays(self):
        self.assertIsNone(self.say("stop"))
        self.say("play the radio")
        self.assertEqual(self.say("stop").intent, "sound_stop")
        self.assertEqual(self.say("stop the music").reply, "Nothing's playing.")

    def test_volume(self):
        self.assertIsNone(self.say("turn it up"))     # nothing playing: not ours
        self.say("play some jazz")
        r = self.say("turn it down")
        self.assertEqual(self.calls[-1], {"action": "volume", "delta": -0.15})
        self.assertIn("75 percent", r.reply)
        self.say("volume 30 percent")
        self.assertEqual(self.calls[-1], {"action": "volume", "level": 0.3})
        self.say("set the music to half")
        self.assertEqual(self.calls[-1], {"action": "volume", "level": 0.5})

    def test_the_fan_is_still_the_fan(self):
        self.assertNotEqual(getattr(self.say("turn on the fan"), "intent", ""), "sound_play")


class WhereItPlaysTests(unittest.TestCase):
    def test_no_speaker_anywhere(self):
        from brain import main

        saved = (main.robot_socket, main.speaker_screen)
        try:
            main.robot_socket, main.speaker_screen = None, lambda: None
            res = asyncio.run(main._sound_request({"action": "play", "kind": "sleep", "name": "rain"}, "office"))
            self.assertEqual(res, {"ok": False, "error": "no_speaker"})
        finally:
            main.robot_socket, main.speaker_screen = saved


if __name__ == "__main__":
    unittest.main()
