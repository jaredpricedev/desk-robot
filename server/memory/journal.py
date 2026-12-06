"""His journal: after a conversation winds down, one short model call reads it back and writes down what's worth
keeping. That's a line about what you did together, new facts about the people in the house, a running joke if one
started, and anything to ask about later ("job interview Thursday" becomes "ask how the interview went", due
Thursday evening). The next conversation has all of it in mind (MemoryStore.build_context_prompt).

The call is the same model he talks with, not streamed, a few hundred tokens, once per conversation. It answers in
JSON; anything it gets wrong is dropped rather than saved.
"""

from __future__ import annotations

import datetime
import json
import re
import time
from typing import Any

from .store import MemoryStore

MIN_HUMAN_TURNS = 2        # "what time is it" and nothing else isn't worth a journal entry
MAX_TRANSCRIPT_CHARS = 6000

PROMPT = """You keep the journal of {robot}, a robot who lives in {human}'s house. Below is a conversation that just \
ended. Lines in parentheses are events the house told {robot} about, not people talking.

Write down only what is worth remembering weeks from now. Reply with JSON only, no other text:
{{"episode": "one short line, past tense, what you two did or talked about (from {robot}'s view, e.g. 'Helped {human} \
fix the 3D printer bed; it was the Z offset'), or empty if it was only small requests like timers or lights",
 "facts": ["durable facts about the people here or the house: names, family, pets, likes, work, plans. One short \
sentence each, with the person's name. At most 4. Empty if none. Not what was just done (timers, lights)."],
 "outdated": [ids of facts below that a new fact replaces or that turned out wrong],
 "joke": "a running joke or nickname that came up and could come back later, or empty",
 "follow_up": {{"about": "something to ask about later, like 'how {human}'s job interview went'", \
"date": "YYYY-MM-DD when to ask"}} or null,
 "resolved": [ids of follow-ups below that came up in this conversation]}}

Today is {today}. The person talking is {human}.

Facts already known:
{facts}

Follow-ups waiting:
{follow_ups}

Conversation:
{transcript}"""


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):   # a question with a picture: keep the words
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def transcript(messages: list[dict], robot: str, human: str) -> tuple[str, int]:
    """The spoken lines of a stretch of history, and how many of them were the human's."""
    lines: list[str] = []
    turns = 0
    for m in messages:
        role = m.get("role")
        text = " ".join(_text_of(m.get("content")).split())
        if not text or role not in ("user", "assistant"):
            continue
        if role == "user":
            text = re.sub(r"^\[[^\]]*\]\s*", "", text)   # a note in brackets ahead of the question
            if not text.startswith("("):
                turns += 1
            lines.append(f"{human}: {text}" if not text.startswith("(") else text)
        else:
            lines.append(robot + ": " + re.sub(r"^\[\w+\]\s*", "", text))
    out = "\n".join(lines)
    return out[-MAX_TRANSCRIPT_CHARS:], turns


def parse(reply: str) -> dict[str, Any] | None:
    """The JSON in the model's reply, or None."""
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _date_due(value: Any, now: float) -> float:
    """When to ask: the evening of the given day (the thing has happened by then), or tomorrow evening."""
    today = datetime.date.fromtimestamp(now)
    try:
        day = datetime.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        day = today + datetime.timedelta(days=1)
    if day < today:
        day = today
    due = datetime.datetime.combine(day, datetime.time(17, 0)).timestamp()
    return max(due, now + 3600)   # never in the same breath


def apply(store: MemoryStore, data: dict[str, Any], *, human: str, room_id: str = "default",
          now: float | None = None) -> dict[str, Any]:
    """Save what the journal wrote. Returns what was saved, for the log."""
    t = time.time() if now is None else float(now)
    saved: dict[str, Any] = {"episode": None, "facts": [], "joke": None, "follow_up": None, "retired": []}
    known = {m["id"] for m in store.list_memories(limit=500)}
    for key in ("outdated", "resolved"):
        for mid in data.get(key) or []:
            if isinstance(mid, int) and mid in known:
                store.resolve_memory(mid)
                saved["retired"].append(mid)
    episode = str(data.get("episode") or "").strip()
    if 8 <= len(episode) <= 300:
        saved["episode"] = store.add_memory("episode", episode, user_name=human, room_id=room_id)["content"]
    for fact in (data.get("facts") or [])[:4]:
        fact = str(fact).strip()
        if 6 <= len(fact) <= 200:
            saved["facts"].append(store.remember_fact(fact, user_name=human, room_id=room_id)["content"])
    joke = str(data.get("joke") or "").strip()
    if 6 <= len(joke) <= 200:
        saved["joke"] = store.add_memory("inside_joke", joke, user_name=human, room_id=room_id, importance=0.6)["content"]
    fu = data.get("follow_up")
    if isinstance(fu, dict) and 6 <= len(str(fu.get("about") or "").strip()) <= 200:
        rec = store.add_memory("commitment", str(fu["about"]).strip(), user_name=human, room_id=room_id,
                               importance=0.7, due_at=_date_due(fu.get("date"), t))
        saved["follow_up"] = (rec["content"], time.strftime("%a %d %b", time.localtime(rec["due_at"])))
    return saved


class Journal:
    """Knows which part of the conversation it has already written up."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store
        self._last: dict | None = None   # the last history message written up (by identity: history gets trimmed)
        self.busy = False

    def pending(self, history: list[dict]) -> list[dict]:
        """The history since the last entry."""
        if self._last is not None:
            for i in range(len(history) - 1, -1, -1):
                if history[i] is self._last:
                    return history[i + 1:]
        return list(history)

    def write(self, client: Any, model: str, history: list[dict], *, robot: str, human: str,
              room_id: str = "default", now: float | None = None,
              extra_body: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Write up the conversation since the last entry. Blocking (one model call): run it off the event loop.
        None if there was nothing worth a call."""
        msgs = self.pending(history)
        if not msgs:
            return None
        if not (human or "").strip() or human.strip().lower() == "a guest":
            self._last = msgs[-1]   # don't save unrecognized guest chatter under "a guest"
            return None
        text, turns = transcript(msgs, robot, human)
        if turns < MIN_HUMAN_TURNS:
            self._last = msgs[-1]
            return None
        t = time.time() if now is None else float(now)
        facts = self.store.facts_about(human, limit=20)
        follow = [m for m in self.store.list_memories(kind="commitment", limit=50) if m.get("due_at") is not None]
        prompt = PROMPT.format(
            robot=robot, human=human, today=time.strftime("%A %Y-%m-%d", time.localtime(t)),
            facts="\n".join(f"{m['id']}: {m['content']}" for m in facts) or "(none)",
            follow_ups="\n".join(f"{m['id']}: {m['content']}" for m in follow) or "(none)",
            transcript=text)
        kwargs: dict[str, Any] = {"model": model, "max_tokens": 400,
                                  "messages": [{"role": "user", "content": prompt}]}
        if extra_body:
            kwargs["extra_body"] = extra_body
        reply = client.chat.completions.create(**kwargs)
        self._last = msgs[-1]   # written up, even if the answer is no use: don't pay for it twice
        data = parse(reply.choices[0].message.content or "")
        if data is None:
            return None
        return apply(self.store, data, human=human, room_id=room_id, now=t)
