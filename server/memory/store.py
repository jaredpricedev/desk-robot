"""SQLite episodic memory, user profiles, and mood persistence (optional sqlite-vec)."""

from __future__ import annotations

import json
import math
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
                INSERT INTO memories (kind, content, user_name, room_id, embedding_json, importance, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (norm_kind, clean, user_name.strip(), room_id or "default", emb_json, float(importance), now),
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
        }

    def list_memories(
        self,
        *,
        kind: str | None = None,
        user_name: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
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
                f"SELECT id, kind, content, user_name, room_id, importance, created_at FROM memories {where} "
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

        episodes = self.list_memories(kind="episode", limit=3)
        if episodes:
            lines.append("Recent memories: " + " | ".join(m["content"] for m in episodes))

        commitments = self.list_memories(kind="commitment", limit=3)
        if commitments:
            lines.append("Open commitments: " + " | ".join(m["content"] for m in commitments))

        jokes = self.list_memories(kind="inside_joke", limit=2)
        if jokes:
            lines.append("Inside jokes: " + " | ".join(m["content"] for m in jokes))

        return "\n".join(lines)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
