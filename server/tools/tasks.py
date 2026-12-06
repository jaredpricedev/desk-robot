"""Local SQLite shared task & momentum tracker.

Persists quick-captured tasks/lists across restarts and logs completed items
for momentum tracking (and Phase 4 morning/evening briefings).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class TaskTracker:
    """Thread-safe SQLite task list + completed-item momentum log."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.on_complete = None   # called with the task's dict when one is done (main.py: his mood)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    list_name TEXT NOT NULL DEFAULT 'tasks',
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at REAL NOT NULL,
                    completed_at REAL,
                    room_id TEXT NOT NULL DEFAULT 'default'
                );
                CREATE TABLE IF NOT EXISTS completions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER,
                    title TEXT NOT NULL,
                    list_name TEXT NOT NULL DEFAULT 'tasks',
                    completed_at REAL NOT NULL,
                    room_id TEXT NOT NULL DEFAULT 'default'
                );
                """
            )
            self._conn.commit()

    def add_task(self, title: str, *, list_name: str = "tasks", room_id: str = "default") -> dict[str, Any]:
        clean_title = " ".join(title.split()).strip()
        if not clean_title:
            raise ValueError("Task title cannot be empty.")
        clean_list = " ".join(list_name.lower().split()).strip() or "tasks"
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO tasks (list_name, title, status, created_at, room_id) VALUES (?, ?, 'open', ?, ?)",
                (clean_list, clean_title, now, room_id or "default"),
            )
            self._conn.commit()
            task_id = int(cur.lastrowid)
        return {
            "id": task_id,
            "list_name": clean_list,
            "title": clean_title,
            "status": "open",
            "created_at": now,
            "completed_at": None,
            "room_id": room_id or "default",
        }

    def complete_task(self, query: str, *, room_id: str = "default") -> dict[str, Any] | None:
        """Mark the best-matching open task complete and log it in completions."""
        needle = " ".join(query.lower().split()).strip()
        if not needle:
            return None
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE status = 'open' ORDER BY created_at DESC"
            ).fetchall()
            match = None
            for r in rows:
                if r["title"].lower() == needle:
                    match = r
                    break
            if match is None:
                for r in rows:
                    if needle in r["title"].lower() or r["title"].lower() in needle:
                        match = r
                        break
            if match is None:
                return None
            self._conn.execute(
                "UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?",
                (now, match["id"]),
            )
            self._conn.execute(
                "INSERT INTO completions (task_id, title, list_name, completed_at, room_id) VALUES (?, ?, ?, ?, ?)",
                (match["id"], match["title"], match["list_name"], now, room_id or match["room_id"]),
            )
            self._conn.commit()
            done = {
                "id": int(match["id"]),
                "list_name": match["list_name"],
                "title": match["title"],
                "status": "done",
                "created_at": match["created_at"],
                "completed_at": now,
                "room_id": room_id or match["room_id"],
            }
        if self.on_complete is not None:
            self.on_complete(done)
        return done

    def list_tasks(self, *, list_name: str | None = None, include_done: bool = False) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_done:
            clauses.append("status = 'open'")
        if list_name:
            clauses.append("list_name = ?")
            params.append(list_name.lower().strip())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at ASC",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def momentum_summary(self, *, since_hours: float = 24.0) -> dict[str, Any]:
        cutoff = time.time() - since_hours * 3600.0
        with self._lock:
            open_count = int(
                self._conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'open'").fetchone()[0]
            )
            completed_recent = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM completions WHERE completed_at >= ?", (cutoff,)
                ).fetchone()[0]
            )
            completed_total = int(
                self._conn.execute("SELECT COUNT(*) FROM completions").fetchone()[0]
            )
            recent_rows = self._conn.execute(
                "SELECT title, list_name, completed_at, room_id FROM completions ORDER BY completed_at DESC LIMIT 5"
            ).fetchall()
        return {
            "open_count": open_count,
            "completed_recent": completed_recent,
            "completed_total": completed_total,
            "recent_completions": [dict(r) for r in recent_rows],
        }

    def snapshot(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.list_tasks(include_done=False)[:limit]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
