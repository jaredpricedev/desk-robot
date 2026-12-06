"""Music and sleep sounds, on the robot or a screen: the radio, and rain, ocean or noise made right here.

Sleep sounds are generated, not downloaded: a few seconds of shaped noise made with an FFT, which loops with no
seam (an inverse FFT is periodic by nature), plus droplets, waves or thunder placed around the loop. 16 kHz mono,
like his voice, so they go to the robot and the screens the same way his voice does.

Radio is an internet stream. A screen plays the stream itself (better sound); for the robot, ffmpeg turns it into
16 kHz frames here, if ffmpeg is installed.

`Jukebox` plays one thing at a time and pauses it while his voice uses the same speaker (the robot can't mix two
sounds). The brain gives it a place to play ("sink"): main.py has one for the robot and one for screens.
"""

from __future__ import annotations

import asyncio
import queue
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field

import numpy as np

RATE = 16000
FRAME = 1600            # samples: 100 ms
FRAME_BYTES = FRAME * 2
FADE_S = 15.0           # a sleep timer fades out over this long
AHEAD_S = 1.0           # how far ahead of real time frames are sent

# Free, listener-supported internet radio (somafm.com). Add your own in config.RADIO_STATIONS.
STATIONS: dict[str, dict] = {
    "groove salad": {"url": "https://ice2.somafm.com/groovesalad-128-mp3",
                     "words": ["chill", "chillout", "lo-fi", "lofi", "lo fi", "downtempo", "music", "radio",
                               "something", "background music"]},
    "sonic universe": {"url": "https://ice2.somafm.com/sonicuniverse-128-mp3", "words": ["jazz"]},
    "drone zone": {"url": "https://ice2.somafm.com/dronezone-128-mp3",
                   "words": ["ambient", "focus", "focus music", "study", "study music", "calm", "relaxing"]},
    "deep space one": {"url": "https://ice2.somafm.com/deepspaceone-128-mp3", "words": ["space", "space music"]},
    "indie pop rocks": {"url": "https://ice2.somafm.com/indiepop-128-mp3", "words": ["indie", "pop", "indie pop"]},
    "folk forward": {"url": "https://ice2.somafm.com/folkfwd-128-mp3", "words": ["folk", "acoustic"]},
    "secret agent": {"url": "https://ice2.somafm.com/secretagent-128-mp3", "words": ["lounge", "spy", "spy music"]},
    "underground 80s": {"url": "https://ice2.somafm.com/u80s-128-mp3",
                        "words": ["80s", "eighties", "synthwave", "synth", "new wave"]},
    "metal detector": {"url": "https://ice2.somafm.com/metal-128-mp3", "words": ["metal", "heavy metal"]},
}

SLEEP_SOUNDS: dict[str, list[str]] = {
    "rain": ["rain", "rainfall", "rain sounds", "sleep sounds", "sleep", "relaxing sounds"],
    "thunderstorm": ["thunderstorm", "thunder", "storm"],
    "ocean": ["ocean", "waves", "ocean waves", "sea", "beach"],
    "fan": ["fan", "fan noise", "box fan"],
    "white noise": ["white noise", "static", "noise"],
    "pink noise": ["pink noise"],
    "brown noise": ["brown noise", "brownian noise", "red noise"],
}

_FILLER = re.compile(r"\b(?:some|the|a|an|my|of|music|songs?|radio|station|sounds?|noises?|stream|please|"
                     r"for me|on|channel|playlist)\b", re.I)


def resolve(what: str, stations: dict[str, dict] | None = None) -> tuple[str, str] | None:
    """'some jazz' → ('radio', 'sonic universe'); 'rain sounds' → ('sleep', 'rain'); unknown → None."""
    stations = stations if stations is not None else STATIONS
    said = " ".join(what.lower().replace("-", " ").split()).strip(" .!?")
    if not said:
        return None
    bare = " ".join(_FILLER.sub(" ", said).split())
    for name, words in SLEEP_SOUNDS.items():   # first: "rain sounds" isn't a station
        if said == name or bare == name or said in words or (bare and bare in words):
            return "sleep", name
    for name, info in stations.items():
        words = [w.lower() for w in info.get("words", [])]
        if said == name or bare == name or said in words or (bare and bare in words):
            return "radio", name
    if bare == "" and re.search(r"\b(?:music|radio)\b", said):   # "play some music", "play the radio"
        return "radio", next(iter(stations))
    return None


# ── Sleep sounds ────────────────────────────────────────────────────────────────────────────────────────────────

def _shaped_noise(n: int, rng: np.random.Generator, slope: float, lo: float = 20.0, hi: float = 7600.0) -> np.ndarray:
    """Periodic noise of n samples whose power falls as 1/f^slope (0 white, 1 pink, 2 brown), between lo and hi Hz."""
    freqs = np.fft.rfftfreq(n, 1 / RATE)
    mag = np.zeros_like(freqs)
    band = (freqs >= lo) & (freqs <= hi)
    mag[band] = 1.0 / np.power(freqs[band], slope / 2)
    spec = mag * np.exp(2j * np.pi * rng.random(len(freqs)))
    out = np.fft.irfft(spec, n)
    return out / (np.sqrt(np.mean(out ** 2)) + 1e-12)


def _place(loop: np.ndarray, at: int, sound: np.ndarray) -> None:
    """Add a short sound into the loop at `at`, wrapping past its end (so the loop stays seamless)."""
    idx = (at + np.arange(len(sound))) % len(loop)
    np.add.at(loop, idx, sound)


def _smooth_envelope(n: int, points: list[tuple[float, float]]) -> np.ndarray:
    """A loudness curve through (fraction of the loop, level) points, wrapping smoothly at the end."""
    xs = np.array([p[0] for p in points] + [points[0][0] + 1.0]) * n
    ys = np.array([p[1] for p in points] + [points[0][1]])
    t = np.arange(n)
    env = np.interp(t, xs, ys)
    k = np.zeros(n)
    half = np.hanning(RATE // 2)
    k[: len(half) // 2] = half[len(half) // 2:]          # centered on sample 0, wrapping: a circular blur
    k[-(len(half) // 2):] = half[: len(half) // 2]
    k /= k.sum()
    return np.fft.irfft(np.fft.rfft(env) * np.fft.rfft(k), n)


def make_loop(name: str, seconds: float = 24.0, seed: int = 7) -> np.ndarray:
    """One seamless loop of a sleep sound, float32 in -1..1."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    if name == "white noise":
        out = _shaped_noise(n, rng, 0.0) * 0.12
    elif name == "pink noise":
        out = _shaped_noise(n, rng, 1.0) * 0.16
    elif name == "brown noise":
        out = _shaped_noise(n, rng, 2.0, lo=25) * 0.22
    elif name == "fan":
        out = _shaped_noise(n, rng, 1.6, lo=40, hi=4000) * 0.18
        t = np.arange(n) / RATE
        hum = round(118 * seconds) / seconds   # whole cycles in the loop: no click where it wraps
        out += 0.025 * np.sin(2 * np.pi * hum * t) + 0.012 * np.sin(4 * np.pi * hum * t)
    elif name in ("rain", "thunderstorm"):
        out = _shaped_noise(n, rng, 0.8, lo=300, hi=7600) * 0.10       # the hiss of it falling
        out += _shaped_noise(n, rng, 1.8, lo=60, hi=1200) * 0.05        # and landing
        drop_t = np.arange(int(0.012 * RATE)) / RATE
        for _ in range(int(seconds * 45)):                                 # drops close by
            f = rng.uniform(1800, 5200)
            drop = np.sin(2 * np.pi * f * drop_t) * np.exp(-drop_t * rng.uniform(250, 500))
            _place(out, int(rng.integers(n)), drop * rng.uniform(0.02, 0.09))
        if name == "thunderstorm":
            for at in (0.18, 0.66):                                         # two rumbles a loop, far off
                length = int(rng.uniform(3.5, 5.0) * RATE)
                rumble = _shaped_noise(length, rng, 2.4, lo=25, hi=300)
                env = np.exp(-np.linspace(0, 4, length)) * np.minimum(1, np.linspace(0, 12, length))
                _place(out, int(at * n), rumble * env * 0.35)
    elif name == "ocean":
        body = _shaped_noise(n, rng, 1.4, lo=40, hi=6000) * 0.20
        wash = _shaped_noise(n, rng, 0.6, lo=800, hi=7600) * 0.06
        swells = [(0.0, 0.15), (0.12, 1.0), (0.24, 0.2), (0.38, 0.9), (0.52, 0.18), (0.64, 1.1), (0.78, 0.22),
                  (0.9, 0.85)]
        env = _smooth_envelope(n, swells)
        foam = _smooth_envelope(n, [(x + 0.03, max(0.0, y - 0.5) * 2) for x, y in swells])
        out = body * env + wash * foam
    else:
        raise KeyError(name)
    peak = np.max(np.abs(out))
    if peak > 0.9:
        out *= 0.9 / peak
    return out.astype(np.float32)


def make_chime(seconds: float = 6.0) -> np.ndarray:
    """The alarm: three rising bell notes, twice, then a breath. Loops."""
    n = int(seconds * RATE)
    out = np.zeros(n, dtype=np.float64)
    t = np.arange(int(1.2 * RATE)) / RATE
    for start, freq in ((0.0, 659.25), (0.32, 783.99), (0.64, 1046.5), (1.6, 659.25), (1.92, 783.99), (2.24, 1046.5)):
        bell = (np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(2 * np.pi * 2.76 * freq * t) * np.exp(-t * 9)
                + 0.2 * np.sin(2 * np.pi * 5.4 * freq * t) * np.exp(-t * 16))
        env = np.exp(-t * 3.2) * np.minimum(1, t * 400)       # a soft strike, then ringing out
        _place(out, int(start * RATE), bell * env * 0.22)
    return out.astype(np.float32)


_loops: dict[str, np.ndarray] = {}


def sleep_frames(name: str) -> Iterator[bytes]:
    """Endless 100 ms frames (s16le) of a sleep sound."""
    if name not in _loops:
        _loops[name] = make_chime() if name == "alarm" else make_loop(name)
    pcm = (np.clip(_loops[name], -1, 1) * 32767).astype("<i2")
    pos = 0
    while True:
        idx = (pos + np.arange(FRAME)) % len(pcm)
        yield pcm[idx].tobytes()
        pos = (pos + FRAME) % len(pcm)


# ── Radio for the robot ─────────────────────────────────────────────────────────────────────────────────────────

def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


class RadioFrames:
    """An internet stream as 100 ms frames of 16 kHz mono, through ffmpeg. Reads on its own thread and keeps only
    the newest few seconds: paused for his voice, it carries on live rather than from where it stopped."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.frames: queue.Queue[bytes | None] = queue.Queue(maxsize=40)
        self.proc = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-reconnect", "1", "-reconnect_streamed", "1",
             "-reconnect_delay_max", "5", "-i", url, "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._thread = threading.Thread(target=self._read, name="radio", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        out = self.proc.stdout
        while out is not None:
            data = out.read(FRAME_BYTES)
            if not data:
                break
            while True:
                try:
                    self.frames.put_nowait(data)
                    break
                except queue.Full:
                    try:
                        self.frames.get_nowait()   # drop the oldest
                    except queue.Empty:
                        pass
        self.frames.put(None)

    def next(self, timeout: float = 10.0) -> bytes | None:
        try:
            return self.frames.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass


# ── The player ──────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class Playing:
    kind: str                 # "radio", "sleep" or "alarm"
    name: str                 # "sonic universe", "rain"
    url: str = ""
    until: float = 0.0        # time.time() it stops (fading out first); 0: until stopped
    label: str = ""           # how to say it, when the name won't do ("NPR News Now")
    started: float = field(default_factory=time.time)

    @property
    def title(self) -> str:
        if self.label:
            return self.label
        return self.name.title() if self.kind == "radio" else self.name.capitalize()

    def to_dict(self) -> dict:
        return {"kind": self.kind, "name": self.name, "title": self.title, "until": self.until, "url": self.url}


class Sink:
    """Where it plays. Subclasses send to the robot or a screen."""

    name = "speaker"
    plays_urls = False         # a screen plays a radio stream itself

    async def start(self, playing: Playing, volume: float) -> None: ...
    async def frame(self, pcm: bytes) -> None: ...
    async def stop(self) -> None: ...
    async def volume(self, level: float) -> None: ...

    def alive(self) -> bool:
        return True


class Jukebox:
    def __init__(self, voice_busy: Callable[[Sink], bool] = lambda sink: False,
                 on_change: Callable[[], Awaitable[None]] | None = None) -> None:
        self.voice_busy = voice_busy      # his voice is using this sink's speaker right now
        self.on_change = on_change
        self.volume = 0.6
        self.now: Playing | None = None
        self.sink: Sink | None = None
        self.paused_at: Playing | None = None   # what "resume" brings back, with its sink
        self._paused_sink: Sink | None = None
        self._task: asyncio.Task | None = None
        self._radio: RadioFrames | None = None

    def status(self) -> dict | None:
        if self.now is None:
            return None
        return {**self.now.to_dict(), "where": self.sink.name if self.sink else ""}

    async def play(self, playing: Playing, sink: Sink) -> None:
        await self.stop(keep_for_resume=False)
        self.now, self.sink = playing, sink
        if playing.kind == "radio" and sink.plays_urls:
            await sink.start(playing, self.volume)                     # the screen streams it itself
            self._task = asyncio.create_task(self._wait_out(playing))
        else:
            if playing.kind == "radio":
                self._radio = await asyncio.to_thread(RadioFrames, playing.url)
            self._task = asyncio.create_task(self._pump(playing, sink))
        await self._changed()

    async def stop(self, keep_for_resume: bool = True) -> bool:
        """Stop what's playing. Returns whether anything was."""
        was, sink = self.now, self.sink
        self.now = self.sink = None
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if self._radio is not None:
            self._radio.close()
            self._radio = None
        if was is not None and sink is not None:
            keep = keep_for_resume and was.kind != "alarm"   # "resume" never brings an alarm back
            self.paused_at, self._paused_sink = (was, sink) if keep else (None, None)
            try:
                await sink.stop()
            except Exception:
                pass
            await self._changed()
        return was is not None

    async def resume(self) -> bool:
        if self.paused_at is None or self._paused_sink is None or not self._paused_sink.alive():
            return False
        playing = self.paused_at
        if playing.until and playing.until <= time.time():
            return False
        await self.play(Playing(playing.kind, playing.name, playing.url, playing.until, playing.label), self._paused_sink)
        return True

    async def set_volume(self, level: float) -> float:
        self.volume = float(min(1.0, max(0.05, level)))
        if self.sink is not None:
            await self.sink.volume(self.volume)
        return self.volume

    async def _changed(self) -> None:
        if self.on_change is not None:
            try:
                await self.on_change()
            except Exception:
                pass

    def _gain(self, playing: Playing, now: float) -> float:
        g = self.volume
        if playing.until:
            g *= min(1.0, max(0.0, (playing.until - now) / FADE_S))
        return g

    async def _wait_out(self, playing: Playing) -> None:
        """A screen streaming the radio itself: only the sleep timer to keep."""
        while self.now is playing:
            if playing.until and time.time() >= playing.until:
                await self.stop(keep_for_resume=False)
                return
            if self.sink is not None and not self.sink.alive():
                await self.stop()
                return
            await asyncio.sleep(1.0)

    async def _pump(self, playing: Playing, sink: Sink) -> None:
        frames = sleep_frames(playing.name) if playing.kind != "radio" else None
        started = False
        t0, sent = time.monotonic(), 0
        try:
            while self.now is playing:
                now = time.time()
                if playing.until and now >= playing.until:
                    await self.stop(keep_for_resume=False)
                    return
                if not sink.alive():
                    await self.stop()
                    return
                if self.voice_busy(sink):
                    started = False          # his voice took the speaker (and cleared its buffer): start again after
                    await asyncio.sleep(0.1)
                    continue
                if not started:
                    await sink.start(playing, self.volume)
                    started, t0, sent = True, time.monotonic(), 0
                ahead = sent / RATE - (time.monotonic() - t0)
                if ahead > AHEAD_S:
                    await asyncio.sleep(min(0.1, ahead - AHEAD_S))
                    continue
                if frames is not None:
                    pcm = next(frames)
                else:
                    radio = self._radio
                    pcm = await asyncio.to_thread(radio.next) if radio is not None else None
                    if pcm is None:
                        print(f"(the {playing.title} stream stopped)")
                        await self.stop(keep_for_resume=False)
                        return
                    if len(pcm) < FRAME_BYTES:
                        pcm += b"\x00" * (FRAME_BYTES - len(pcm))
                gain = self._gain(playing, now)
                samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) * gain
                await sink.frame(np.clip(samples, -32768, 32767).astype("<i2").tobytes())
                sent += FRAME
                if time.monotonic() - t0 - sent / RATE > 2.0:    # fell behind (a slow stream): catch up
                    t0, sent = time.monotonic(), 0
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"(sound player error: {e})")
            if self.now is playing:
                await self.stop(keep_for_resume=False)
