"""SQLite episodic memory, user profiles, and mood persistence (optional sqlite-vec)."""

from __future__ import annotations

import json
import math
import random
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .mood import MoodVector, contextual_mode, describe


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


_STOP = {"a", "an", "the", "is", "are", "was", "to", "of", "and", "in", "on", "for", "my", "his", "her", "their",
         "they", "he", "she", "it", "that", "has", "have", "with", "at"}


def _words(text: str) -> set[str]:
    return {w.strip(".,!?;:'\"()").lower() for w in text.split()} - _STOP - {""}


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / max(1, min(len(a), len(b)))


def _ago(seconds: float) -> str:
    days = int(seconds // 86400)
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{days // 30} months ago"


class MemoryStore:
    """Persistent local SQLite memory store for episodes, inside jokes, commitments, profiles, and mood."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.has_sqlite_vec = self._try_load_sqlite_vec()
        self._init_schema()

    def _try_load_sqlite_vec(self) -> bool:
        try:
            import sqlite_vec  # type: ignore
            self._conn.enable_load_extension(True)
            sqlite_vec.load(self._conn)
            self._conn.enable_load_extension(False)
            return True
        except Exception:
            return False

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL DEFAULT 'episode',
                    content TEXT NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    room_id TEXT NOT NULL DEFAULT 'default',
                    embedding_json TEXT,
                    importance REAL NOT NULL DEFAULT 0.5,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL DEFAULT 'household',
                    embedding_json TEXT,
                    notes TEXT NOT NULL DEFAULT '',
                    preferences_json TEXT NOT NULL DEFAULT '{}',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    interactions INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS relationship (
                    name TEXT PRIMARY KEY,
                    first_met REAL NOT NULL,
                    last_talk REAL NOT NULL,
                    last_day TEXT NOT NULL DEFAULT '',
                    talk_days INTEGER NOT NULL DEFAULT 0,
                    turns INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS mood_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    energy REAL NOT NULL,
                    curiosity REAL NOT NULL,
                    sass REAL NOT NULL,
                    focus_strictness REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            # Columns added since the first version: a follow-up's due time, and whether it's been dealt with.
            have = {r["name"] for r in self._conn.execute("PRAGMA table_info(memories)").fetchall()}
            if "due_at" not in have:
                self._conn.execute("ALTER TABLE memories ADD COLUMN due_at REAL")
            if "done" not in have:
                self._conn.execute("ALTER TABLE memories ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()

    # ── Episodic memory, inside jokes & commitments ──────────────────────────

    def add_memory(
        self,
        kind: str,
        content: str,
        *,
        user_name: str = "",
        room_id: str = "default",
        embedding: list[float] | None = None,
        importance: float = 0.5,
        due_at: float | None = None,
    ) -> dict[str, Any]:
        clean = " ".join(content.split()).strip()
        if not clean:
            raise ValueError("Memory content cannot be empty.")
        norm_kind = (kind or "episode").strip().lower()
        now = time.time()
        emb_json = json.dumps([float(x) for x in embedding]) if embedding else None
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO memories (kind, content, user_name, room_id, embedding_json, importance, created_at, due_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (norm_kind, clean, user_name.strip(), room_id or "default", emb_json, float(importance), now, due_at),
            )
            self._conn.commit()
            mid = int(cur.lastrowid)
        return {
            "id": mid,
            "kind": norm_kind,
            "content": clean,
            "user_name": user_name.strip(),
            "room_id": room_id or "default",
            "importance": float(importance),
            "created_at": now,
            "due_at": due_at,
        }

    def list_memories(
        self,
        *,
        kind: str | None = None,
        user_name: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["done = 0"]
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind.lower().strip())
        if user_name:
            clauses.append("LOWER(user_name) = LOWER(?)")
            params.append(user_name.strip())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id, kind, content, user_name, room_id, importance, created_at, due_at FROM memories {where} "
                "ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def search_memories(
        self,
        query: str = "",
        *,
        embedding: list[float] | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, kind, content, user_name, room_id, embedding_json, importance, created_at FROM memories"
            ).fetchall()
        tokens = set(query.lower().split()) if query else set()
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            item = dict(r)
            emb_raw = item.pop("embedding_json", None)
            score = float(item["importance"]) * 0.2
            if embedding and emb_raw:
                try:
                    score += cosine_similarity(embedding, json.loads(emb_raw))
                except Exception:
                    pass
            if tokens:
                words = set(item["content"].lower().split())
                overlap = len(tokens & words) / max(1, len(tokens))
                score += overlap
            scored.append((score, item))
        scored.sort(key=lambda pair: (pair[0], pair[1]["created_at"]), reverse=True)
        return [item for _, item in scored[:limit]]

    def remember_fact(self, content: str, *, user_name: str = "", room_id: str = "default",
                      importance: float = 0.7) -> dict[str, Any]:
        """A fact about someone. One that says the same as an older one replaces it, so the same thing twice doesn't
        waste his attention. (A fact that changed, "moved to Denver", is retired by the journal, which knows.)"""
        words = _words(content)
        for old in self.list_memories(kind="fact", limit=200):
            if old["user_name"].lower() == user_name.strip().lower() and _overlap(words, _words(old["content"])) >= 0.85:
                self.resolve_memory(old["id"])
        return self.add_memory("fact", content, user_name=user_name, room_id=room_id, importance=importance)

    def resolve_memory(self, memory_id: int) -> None:
        """Done with it: a follow-up he asked about, a fact replaced by a newer one."""
        with self._lock:
            self._conn.execute("UPDATE memories SET done = 1 WHERE id = ?", (int(memory_id),))
            self._conn.commit()

    def due_follow_ups(self, *, now: float | None = None, user_name: str | None = None) -> list[dict[str, Any]]:
        """Things to ask about whose time has come ("how did the interview go?"), oldest first."""
        t = time.time() if now is None else float(now)
        due = [m for m in self.list_memories(kind="commitment", limit=50)
               if m.get("due_at") is not None and float(m["due_at"]) <= t
               and (not user_name or not m["user_name"] or m["user_name"].lower() == user_name.lower())]
        stale = [m for m in due if t - float(m["due_at"]) > 7 * 86400]   # a week late: let it go
        for m in stale:
            self.resolve_memory(m["id"])
        return sorted((m for m in due if m not in stale), key=lambda m: float(m["due_at"]))

    def facts_about(self, user_name: str | None, limit: int = 8) -> list[dict[str, Any]]:
        """The facts worth having in mind: about this person or the house, most important and newest first."""
        facts = [m for m in self.list_memories(kind="fact", limit=200)
                 if not m["user_name"] or not user_name or m["user_name"].lower() == user_name.lower()]
        facts.sort(key=lambda m: (float(m["importance"]), float(m["created_at"])), reverse=True)
        return facts[:limit]

    # ── The relationship: how long he's known you, how often you talk ────────

    def note_talk(self, name: str, *, now: float | None = None) -> dict[str, Any]:
        """Someone talked to him. Returns how things stand, as of before this talk where it matters: whether it's
        the first talk today, how many days you've talked, and a milestone if today is one."""
        t = time.time() if now is None else float(now)
        clean = " ".join((name or "").split()).strip() or "friend"
        today = time.strftime("%Y-%m-%d", time.localtime(t))
        with self._lock:
            row = self._conn.execute("SELECT * FROM relationship WHERE LOWER(name) = LOWER(?)", (clean,)).fetchone()
            if row is None:
                first_met, last_talk, last_day, talk_days, turns = t, 0.0, "", 0, 0
            else:
                first_met, last_talk, last_day = float(row["first_met"]), float(row["last_talk"]), row["last_day"]
                talk_days, turns = int(row["talk_days"]), int(row["turns"])
            first_today = last_day != today
            if first_today:
                talk_days += 1
            turns += 1
            self._conn.execute(
                """INSERT INTO relationship (name, first_met, last_talk, last_day, talk_days, turns)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET last_talk = excluded.last_talk, last_day = excluded.last_day,
                       talk_days = excluded.talk_days, turns = excluded.turns""",
                (clean if row is None else row["name"], first_met, t, today, talk_days, turns))
            self._conn.commit()
        days_known = int((t - first_met) // 86400)
        milestone = None
        if first_today:
            if talk_days in (7, 30, 50, 100, 200, 365, 500, 1000):
                milestone = f"{talk_days} days of talking"
            elif days_known >= 365 and time.strftime("%m-%d", time.localtime(first_met)) == time.strftime("%m-%d", time.localtime(t)):
                milestone = f"{days_known // 365} year{'s' if days_known >= 730 else ''} since you met"
        return {"name": clean, "first_today": first_today, "talk_days": talk_days, "days_known": days_known,
                "turns": turns, "since_last": (t - last_talk) if last_talk else None, "milestone": milestone}

    def relationship(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM relationship WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
        return dict(row) if row is not None else None

    # ── User profiles (household members vs. guests) ─────────────────────────

    def upsert_user_profile(
        self,
        name: str,
        *,
        role: str = "household",
        notes: str = "",
        preferences: dict[str, Any] | None = None,
        embedding: list[float] | None = None,
    ) -> dict[str, Any]:
        clean_name = " ".join(name.split()).strip()
        if not clean_name:
            raise ValueError("Profile name cannot be empty.")
        clean_role = "guest" if (role or "").lower() == "guest" else "household"
        now = time.time()
        emb_json = json.dumps([float(x) for x in embedding]) if embedding else None
        prefs_json = json.dumps(preferences or {})
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM user_profiles WHERE LOWER(name) = LOWER(?)", (clean_name,)
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO user_profiles (name, role, embedding_json, notes, preferences_json, first_seen, last_seen, interactions)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (clean_name, clean_role, emb_json, notes.strip(), prefs_json, now, now),
                )
            else:
                new_notes = notes.strip() or existing["notes"]
                new_emb = emb_json if emb_json is not None else existing["embedding_json"]
                merged_prefs = json.loads(existing["preferences_json"] or "{}")
                if preferences:
                    merged_prefs.update(preferences)
                self._conn.execute(
                    """
                    UPDATE user_profiles
                    SET role = ?, embedding_json = ?, notes = ?, preferences_json = ?,
                        last_seen = ?, interactions = interactions + 1
                    WHERE id = ?
                    """,
                    (clean_role, new_emb, new_notes, json.dumps(merged_prefs), now, existing["id"]),
                )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM user_profiles WHERE LOWER(name) = LOWER(?)", (clean_name,)
            ).fetchone()
        return self._row_to_profile(row)

    def get_user_profile(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_profiles WHERE LOWER(name) = LOWER(?)", (name.strip(),)
            ).fetchone()
        return self._row_to_profile(row) if row is not None else None

    def list_user_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM user_profiles ORDER BY interactions DESC, last_seen DESC"
            ).fetchall()
        return [self._row_to_profile(r) for r in rows]

    @staticmethod
    def _row_to_profile(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "role": row["role"],
            "embedding": json.loads(row["embedding_json"]) if row["embedding_json"] else None,
            "notes": row["notes"],
            "preferences": json.loads(row["preferences_json"] or "{}"),
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "interactions": int(row["interactions"]),
        }

    # ── Dynamic Mood Vector persistence ──────────────────────────────────────

    def load_mood(self) -> MoodVector:
        return self.load_mood_state()[0]

    def load_mood_state(self) -> tuple[MoodVector, float | None]:
        """The saved mood and when it was saved (None: never)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT energy, curiosity, sass, focus_strictness, updated_at FROM mood_state WHERE id = 1"
            ).fetchone()
        if row is None:
            return MoodVector(), None
        return MoodVector(
            energy=float(row["energy"]),
            curiosity=float(row["curiosity"]),
            sass=float(row["sass"]),
            focus_strictness=float(row["focus_strictness"]),
        ), float(row["updated_at"])

    def save_mood(self, mood: MoodVector) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO mood_state (id, energy, curiosity, sass, focus_strictness, updated_at)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    energy = excluded.energy,
                    curiosity = excluded.curiosity,
                    sass = excluded.sass,
                    focus_strictness = excluded.focus_strictness,
                    updated_at = excluded.updated_at
                """,
                (mood.energy, mood.curiosity, mood.sass, mood.focus_strictness, now),
            )
            self._conn.commit()

    # ── Morning / Focus / Evening prompt injection ───────────────────────────

    def build_context_prompt(
        self,
        *,
        task_tracker: Any | None = None,
        active_user: str | None = None,
        now_hour: int | None = None,
        mood: MoodVector | None = None,
        today_note: str = "",
    ) -> str:
        """Build a concise contextual system block combining time mode, mood, profile, tasks, and memories."""
        ctx = contextual_mode(now_hour)
        mv = mood or self.load_mood()
        lines = [
            f"[Companion Context — {ctx.label} ({ctx.mode})]",
            f"Mode guidance: {ctx.guidance}",
            describe(mv),
        ]

        if active_user:
            prof = self.get_user_profile(active_user)
            if prof is not None:
                note = f" ({prof['notes']})" if prof["notes"] else ""
                lines.append(f"Active person: {prof['name']} [{prof['role']}]{note}")
            else:
                lines.append(f"Active person: {active_user} [guest]")

        if task_tracker is not None:
            mom = task_tracker.momentum_summary()
            open_tasks = task_tracker.list_tasks(include_done=False)[:3]
            lines.append(
                f"Task momentum: {mom['completed_recent']} completed in last 24h "
                f"({mom['completed_total']} all-time), {mom['open_count']} open."
            )
            if open_tasks:
                lines.append("Top priorities: " + "; ".join(t["title"] for t in open_tasks))
            if mom["recent_completions"]:
                lines.append(
                    "Recently finished: " + "; ".join(c["title"] for c in mom["recent_completions"][:3])
                )

        now = time.time()
        who = active_user or ""
        rel = self.relationship(who) if who else None
        if rel is not None:
            days = int(rel["talk_days"])
            if days < 4:
                stage = "You are still getting to know each other: be curious about them, ask about their life."
            elif days < 30:
                stage = "You are friends now: warm and easy, with a callback now and then."
            else:
                stage = ("You are old crewmates: shorthand, teasing, callbacks to things you did together. "
                         "Never stiff or formal with them.")
            known = int((now - float(rel["first_met"])) // 86400)
            lines.append(f"You and {rel['name']}: you have talked on {days} day{'s' if days != 1 else ''}, "
                         f"known each other {known} day{'s' if known != 1 else ''}. {stage}")
        if today_note:
            lines.append(today_note)

        facts = self.facts_about(who or None)
        if facts:
            lines.append("What you know (use it when it fits, never recite it): "
                         + " | ".join(m["content"] for m in facts))

        follow = self.due_follow_ups(now=now, user_name=who or None)[:2]
        if follow:
            lines.append("Ask how this went, once, when it fits (not if they are busy with something): "
                         + " | ".join(m["content"] for m in follow))

        episodes = self.list_memories(kind="episode", limit=4)
        if episodes:
            lines.append("What you did together lately: "
                         + " | ".join(f"({_ago(now - float(m['created_at']))}) {m['content']}" for m in episodes))

        commitments = [m for m in self.list_memories(kind="commitment", limit=6) if m.get("due_at") is None][:3]
        if commitments:
            lines.append("Open commitments: " + " | ".join(m["content"] for m in commitments))

        jokes = self.list_memories(kind="inside_joke", limit=6)
        if jokes:
            picked = random.sample(jokes, min(2, len(jokes)))   # not always the same two
            lines.append("Running jokes between you (bring one back only when it really lands): "
                         + " | ".join(m["content"] for m in picked))

        return "\n".join(lines)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
