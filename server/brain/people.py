"""Who's talking, and who's in front of the camera: voice prints and face prints, matched against the people he knows.

Voice: WeSpeaker's ResNet34 speaker model (trained on VoxCeleb) turns a few seconds of speech into 256 numbers; two
clips of the same voice point the same way. Its input is Kaldi-style log mel filterbank features, made here with
numpy (`fbank`). Face: OpenCV's YuNet finds faces (its model is already in models/ for face tracking) and SFace
turns each into 128 numbers.

Both models are downloaded on first use into server/models/. Neither is pinned by checksum here: the first download
is trusted, its SHA-256 is written next to it, and a later file that doesn't match is refused. To pin one, put its
hash in VOICE_MODEL_SHA256 / FACE_MODEL_SHA256 below.

Each person keeps several prints (tables `prints` in the memory database); a new clip is compared with the average
of a person's prints. Nothing leaves this computer.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import ssl
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

MODELS = Path(__file__).resolve().parent.parent / "models"
VOICE_MODEL = ("voxceleb_resnet34_LM.onnx",
               "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx")
FACE_MODEL = ("face_recognition_sface_2021dec.onnx",
              "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
              "face_recognition_sface_2021dec.onnx")
FACE_DETECTOR = MODELS / "face_detection_yunet_2023mar.onnx"
VOICE_MODEL_SHA256 = ""
FACE_MODEL_SHA256 = ""

RATE = 16000
MIN_VOICE_S = 1.2        # shorter clips say too little about a voice to judge it

# How alike two prints must be (cosine). A voice in a room through a small mic is noisier than the clips the model
# learned from, so these are on the careful side: better "I don't know your voice" than the wrong person.
VOICE_MATCH = 0.50
VOICE_LEARN = 0.62       # this sure, the clip also joins that person's prints (voices drift with colds and mornings)
FACE_MATCH = 0.40        # (OpenCV's suggested threshold for SFace is 0.363)
FACE_LEARN = 0.55
MARGIN = 0.06            # the best match must beat the next person by this much
MAX_PRINTS = 24          # per person and kind: the newest are kept


# ── Features ─────────────────────────────────────────────────────────────────────────────────────────────────────

def _mel(f: np.ndarray) -> np.ndarray:
    return 1127.0 * np.log1p(f / 700.0)


def _mel_banks(num_bins: int = 80, fft: int = 512, low: float = 20.0, high: float = RATE / 2) -> np.ndarray:
    """Kaldi's triangular mel filters over the FFT bins below Nyquist: (num_bins, fft // 2)."""
    mel_lo, mel_hi = _mel(np.array(low)), _mel(np.array(high))
    delta = (mel_hi - mel_lo) / (num_bins + 1)
    bin_mel = _mel(np.arange(fft // 2) * RATE / fft)
    banks = np.zeros((num_bins, fft // 2))
    for b in range(num_bins):
        left, center, right = mel_lo + b * delta, mel_lo + (b + 1) * delta, mel_lo + (b + 2) * delta
        up = (bin_mel - left) / (center - left)
        down = (right - bin_mel) / (right - center)
        banks[b] = np.maximum(0.0, np.minimum(up, down))
    return banks


_BANKS = _mel_banks()
_WINDOW = np.power(0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399), 0.85)   # Kaldi's "povey" window


def fbank(audio: np.ndarray) -> np.ndarray:
    """80 log mel filterbank energies every 10 ms over 25 ms frames (Kaldi's defaults, no dither), mean-normalized
    over the clip, from 16 kHz float audio in -1..1: (frames, 80)."""
    x = np.asarray(audio, dtype=np.float64) * 32768.0      # Kaldi works in 16-bit sample units
    n = 1 + (len(x) - 400) // 160
    if n < 1:
        return np.zeros((0, 80), dtype=np.float32)
    idx = np.arange(400)[None, :] + 160 * np.arange(n)[:, None]
    frames = x[idx]
    frames = frames - frames.mean(axis=1, keepdims=True)                         # remove DC
    frames = np.concatenate([frames[:, :1] * (1 - 0.97), frames[:, 1:] - 0.97 * frames[:, :-1]], axis=1)  # pre-emphasis
    frames = frames * _WINDOW
    power = np.abs(np.fft.rfft(frames, n=512, axis=1)[:, :256]) ** 2
    feats = np.log(np.maximum(power @ _BANKS.T, np.finfo(np.float32).eps))
    feats -= feats.mean(axis=0, keepdims=True)
    return feats.astype(np.float32)


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32).ravel()
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


# ── Models ───────────────────────────────────────────────────────────────────────────────────────────────────────

def _fetch(name: str, url: str, sha256: str) -> Path:
    """The model file, downloaded once. See the module's note on checksums."""
    MODELS.mkdir(exist_ok=True)
    path, mark = MODELS / name, MODELS / (name + ".sha256")
    if not path.exists():
        print(f"people: downloading {name} (first time only)...")
        ctx = None
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass
        req = urllib.request.Request(url, headers={"User-Agent": "desk-robot"})
        with urllib.request.urlopen(req, timeout=120, context=ctx) as r:
            data = r.read()
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    want = sha256 or (mark.read_text().strip() if mark.exists() else "")
    if want and got != want:
        raise RuntimeError(f"{name} has SHA-256 {got}, expected {want}: refusing to use it")
    if not mark.exists():
        mark.write_text(got + "\n")
    return path


class VoiceModel:
    def __init__(self) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(_fetch(*VOICE_MODEL, VOICE_MODEL_SHA256)), opts,
                                            providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.lock = threading.Lock()

    def embed(self, audio: np.ndarray) -> np.ndarray | None:
        """A voice print of a clip, or None if it's too short to say much."""
        if len(audio) < MIN_VOICE_S * RATE:
            return None
        feats = fbank(audio)[None, :, :]
        with self.lock:
            out = self.session.run(None, {self.input: feats})[0]
        return _unit(out)


class FaceModel:
    def __init__(self) -> None:
        import cv2

        self.cv2 = cv2
        self.detector = cv2.FaceDetectorYN.create(str(FACE_DETECTOR), "", (320, 320), 0.8, 0.3, 50)
        self.recognizer = cv2.FaceRecognizerSF.create(str(_fetch(*FACE_MODEL, FACE_MODEL_SHA256)), "")
        self.lock = threading.Lock()

    def embed(self, jpeg: bytes) -> list[tuple[list[float], np.ndarray]]:
        """Each face big enough to recognize in a camera picture: (box x, y, w, h; its face print)."""
        cv2 = self.cv2
        img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return []
        h, w = img.shape[:2]
        out = []
        with self.lock:
            self.detector.setInputSize((w, h))
            _, faces = self.detector.detect(img)
            for f in faces if faces is not None else []:
                if f[2] < 60 or f[3] < 60:      # too small (too far away) to tell people apart
                    continue
                crop = self.recognizer.alignCrop(img, f)
                out.append(([float(v) for v in f[:4]], _unit(self.recognizer.feature(crop))))
        return out


# ── The people he knows ──────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class Match:
    name: str | None       # None: nobody he knows
    score: float           # how alike, to the best match
    role: str = "guest"    # "household" or "guest"
    learn: bool = False    # sure enough to keep the clip as one more print


class People:
    """Prints in the memory database, next to the people's profiles (MemoryStore.user_profiles)."""

    def __init__(self, store) -> None:
        self.store = store
        self._lock = threading.Lock()
        if store.db_path == ":memory:":   # (tests) one connection: share its lock too
            self._conn, self._lock = store._conn, store._lock
        else:
            self._conn = sqlite3.connect(store.db_path, check_same_thread=False)
        with self._lock:
            self._conn.execute("CREATE TABLE IF NOT EXISTS prints (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT "
                               "NOT NULL, kind TEXT NOT NULL, vec TEXT NOT NULL, created_at REAL NOT NULL)")
            self._conn.commit()
        self._centroids: dict[str, dict[str, np.ndarray]] | None = None

    # profiles
    def role(self, name: str) -> str:
        prof = self.store.get_user_profile(name)
        return prof["role"] if prof else "guest"

    def names(self, kind: str | None = None) -> list[str]:
        with self._lock:
            q = "SELECT DISTINCT name FROM prints" + (" WHERE kind = ?" if kind else "")
            rows = self._conn.execute(q, (kind,) if kind else ()).fetchall()
        return sorted(r[0] for r in rows)

    def household(self) -> list[str]:
        return [p["name"] for p in self.store.list_user_profiles() if p["role"] == "household"]

    def set_role(self, name: str, role: str) -> None:
        self.store.upsert_user_profile(name, role=role)

    def forget(self, name: str) -> int:
        with self._lock:
            n = self._conn.execute("DELETE FROM prints WHERE LOWER(name) = LOWER(?)", (name,)).rowcount
            self._conn.commit()
        self._centroids = None
        return n

    # prints
    def add(self, name: str, kind: str, vec: np.ndarray, role: str | None = None) -> None:
        if self.store.get_user_profile(name) is None:
            self.store.upsert_user_profile(name, role=role or "guest")
        elif role is not None:
            self.store.upsert_user_profile(name, role=role)
        with self._lock:
            self._conn.execute("INSERT INTO prints (name, kind, vec, created_at) VALUES (?, ?, ?, ?)",
                               (name, kind, json.dumps([round(float(x), 5) for x in _unit(vec)]), time.time()))
            extra = self._conn.execute("SELECT id FROM prints WHERE name = ? AND kind = ? ORDER BY created_at DESC "
                                       "LIMIT -1 OFFSET ?", (name, kind, MAX_PRINTS)).fetchall()
            for (pid,) in extra:
                self._conn.execute("DELETE FROM prints WHERE id = ?", (pid,))
            self._conn.commit()
        self._centroids = None

    def count(self, name: str, kind: str) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM prints WHERE LOWER(name) = LOWER(?) AND kind = ?",
                                      (name, kind)).fetchone()[0]

    def _all(self) -> dict[str, dict[str, np.ndarray]]:
        if self._centroids is None:
            with self._lock:
                rows = self._conn.execute("SELECT name, kind, vec FROM prints").fetchall()
            sums: dict[str, dict[str, list]] = {}
            for name, kind, vec in rows:
                sums.setdefault(kind, {}).setdefault(name, []).append(np.array(json.loads(vec), dtype=np.float32))
            self._centroids = {k: {n: _unit(np.mean(v, axis=0)) for n, v in by.items()} for k, by in sums.items()}
        return self._centroids

    def match(self, kind: str, vec: np.ndarray, only: str | None = None) -> Match:
        """The person `vec` belongs to, if anyone (or how alike it is to `only`)."""
        threshold, learn = (VOICE_MATCH, VOICE_LEARN) if kind == "voice" else (FACE_MATCH, FACE_LEARN)
        people = self._all().get(kind, {})
        if only is not None:
            people = {n: c for n, c in people.items() if n.lower() == only.lower()}
        scores = sorted(((float(np.dot(c, _unit(vec))), n) for n, c in people.items()), reverse=True)
        if not scores:
            return Match(None, 0.0)
        best, name = scores[0]
        second = scores[1][0] if len(scores) > 1 else -1.0
        if best < threshold or best - second < MARGIN:
            return Match(None, best)
        return Match(name, best, self.role(name), best >= learn)


# ── Who said that ────────────────────────────────────────────────────────────────────────────────────────────────

ENROLL_CLIPS = 4          # after "I'm Sam", this many more clips of their voice
ENROLL_WINDOW_S = 300.0
STICKY_S = 120.0          # a short "yes" from the person he was just talking to is still them


@dataclass
class Turn:
    name: str             # who he's talking to, for his memory: a name, or the house's main human by default
    role: str             # "household", "guest" or "unknown": "household" only from this clip's own voice
    known: bool           # recognized (or just introduced), not assumed
    score: float = 0.0


class Speakers:
    """Decides who each thing heard came from: by voice when the clip is long enough, else the person he was just
    talking to, else the main human (`default`). Off until someone has introduced themselves."""

    def __init__(self, people: People, default: str, household: list[str] | None = None) -> None:
        self.people = people
        self.default = default
        self.household_names = {h.lower() for h in (household or [])}
        self.current: tuple[str, float] | None = None       # (name, until)
        self.enrolling: tuple[str, float, int] | None = None  # (name, until, clips left)

    def active(self) -> bool:
        return bool(self.people.names("voice")) or self.enrolling is not None

    def heard(self, vec: np.ndarray | None, now: float | None = None) -> Turn:
        now = time.time() if now is None else now
        if self.enrolling is not None:
            name, until, left = self.enrolling
            if now > until:
                self.enrolling = None
            elif vec is not None:
                others = self.people.match("voice", vec)
                if others.name is None or others.name == name:   # not clearly someone else
                    self.people.add(name, "voice", vec)
                    left -= 1
                    self.enrolling = (name, until, left) if left > 0 else None
                    self.current = (name, now + STICKY_S)
                    return Turn(name, self.people.role(name), True)
        if vec is None:
            if self.current is not None and now < self.current[1]:
                name = self.current[0]
                self.current = (name, now + STICKY_S)
                return Turn(name, "unknown", True)
            return Turn(self.default, "unknown", False)
        if not self.active():
            return Turn(self.default, "unknown", False)
        m = self.people.match("voice", vec)
        if m.name is None:
            self.current = None
            return Turn("a guest", "guest", False, m.score)
        if m.learn:
            self.people.add(m.name, "voice", vec)
        self.current = (m.name, now + STICKY_S)
        return Turn(m.name, m.role, True, m.score)

    def introduce(self, name: str, vec: np.ndarray | None, now: float | None = None) -> str:
        """"I'm Sam": returns what happened: "new", "known", "not_you" or "again" (say more)."""
        now = time.time() if now is None else now
        name = " ".join(w.capitalize() for w in name.split())
        if name.lower() == self.default.lower():
            name = self.default   # the house's human, spelled as they're known everywhere else
        if self.people.count(name, "voice"):
            if vec is None:
                return "again"
            m = self.people.match("voice", vec, only=name)
            if m.name is None:
                return "not_you"   # a name is not a key: someone else's voice can't join their prints
            self.people.add(name, "voice", vec)
            self.current = (name, now + STICKY_S)
            return "known"
        first = not self.people.household()
        role = "household" if first or name.lower() in self.household_names else "guest"
        if vec is not None:
            self.people.add(name, "voice", vec, role=role)
        else:
            self.people.store.upsert_user_profile(name, role=role)
        self.enrolling = (name, now + ENROLL_WINDOW_S, ENROLL_CLIPS)
        self.current = (name, now + STICKY_S)
        return "new"


# ── What people say about who they are ──────────────────────────────────────────────────────────────────────────

_NAME = r"(?P<name>[A-Za-z][A-Za-z'\-]{1,20}(?:\s+[A-Za-z][A-Za-z'\-]{1,20})?)"
_MY_NAME_RE = re.compile(rf"^(?:hi|hello|hey)?[\s,]*(?:my name is|my name's|call me|you can call me)\s+{_NAME}[.!]?$",
                         re.I)
_IM_RE = re.compile(rf"^(?:hi|hello|hey)?[\s,]*(?:i'm|i am|it's|it is|this is)\s+{_NAME}[.!]?$", re.I)
_WHO_RE = re.compile(r"^(?:who am i|who's talking|who is talking|who is this|who's this|do you know who i am|"
                     r"do you know me|do you know my voice|whose voice is this)\??$", re.I)
_LEARN_RE = re.compile(r"^(?:learn|remember|get to know)\s+my (?:voice|face)$", re.I)
_FORGET_RE = re.compile(r"^forget (?:my voice|my face|me|who i am)$", re.I)
# "I'm Sam" vs "I'm tired": a name is capitalized in the transcript and isn't one of these.
_NOT_NAMES = {
    "back", "home", "here", "up", "done", "fine", "good", "great", "ok", "okay", "ready", "sorry", "sure", "tired",
    "hungry", "cold", "hot", "bored", "busy", "leaving", "going", "off", "out", "in", "awake", "sleepy", "late",
    "early", "just", "not", "so", "very", "really", "still", "the", "a", "an", "me", "that", "this", "it", "what",
    "your", "my", "his", "her", "their", "fun", "nice", "cool", "fine", "well", "sick", "alright", "all", "about",
    "later", "tomorrow", "tonight", "soon", "now", "maybe", "when", "if", "at", "on", "for", "to",
    "rocky", "trying", "looking", "thinking", "talking", "working", "listening", "kidding", "joking", "serious",
}


def introduction(said: str, robot_name: str = "rocky") -> tuple[str, str] | None:
    """What a line says about who's talking: ("name", "Sam"), ("who", ""), ("learn", ""), ("forget", ""), or None.
    `said` is the transcript as heard (its capitals tell "I'm Sam" from "I'm tired"), without the wake word."""
    text = " ".join((said or "").replace("’", "'").split()).strip()
    text = re.sub(rf"[\s,.!]+{robot_name}[.!?]?$", "", text, flags=re.I)   # "...my name is Sam, Rocky."
    bare = text.rstrip(".!?").strip()
    if _WHO_RE.match(bare + "?") or _WHO_RE.match(bare):
        return ("who", "")
    if _LEARN_RE.match(bare):
        return ("learn", "")
    if _FORGET_RE.match(bare):
        return ("forget", "")
    m = _MY_NAME_RE.match(bare)
    capital = False
    if m is None:
        m = _IM_RE.match(bare)
        capital = True
    if m is None:
        return None
    name = m.group("name").strip()
    words = name.split()
    if any(w.lower() in _NOT_NAMES for w in words) or words[0].lower() == robot_name:
        return None
    if capital and not all(w[0].isupper() for w in words):
        return None
    return ("name", " ".join(w[:1].upper() + w[1:] for w in words))
