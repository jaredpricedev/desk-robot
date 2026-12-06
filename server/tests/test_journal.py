"""His journal and the relationship: what he writes down after a conversation, what comes back in his context, and
how he counts the days. No network: the model is a fake."""

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from memory import journal
from memory.store import MemoryStore

DAY = 86400.0


class FakeClient:
    """Answers every call with the same text, and keeps the prompts."""

    def __init__(self, answer: str) -> None:
        self.answer, self.prompts, self.kwargs = answer, [], []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.prompts.append(kw["messages"][0]["content"])
        self.kwargs.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.answer))])


HISTORY = [
    {"role": "user", "content": "I have a job interview at Acme on Thursday"},
    {"role": "assistant", "content": "[excited] Amaze! Question: what job?"},
    {"role": "user", "content": [{"type": "text", "text": "Robotics engineer. My cat Miso is nervous too."},
                                 {"type": "image_url", "image_url": {"url": "data:..."}}]},
    {"role": "assistant", "content": "[happy] Good job for human. Miso is brave cat."},
    {"role": "user", "content": "(Someone just walked into the kitchen.)"},
]


class TranscriptAndParseTests(unittest.TestCase):
    def test_transcript_keeps_words_and_counts_the_human(self):
        text, turns = journal.transcript(HISTORY, "Rocky", "Sam")
        self.assertEqual(turns, 2)   # the event in parentheses isn't Sam
        self.assertIn("Sam: Robotics engineer.", text)
        self.assertIn("Rocky: Amaze! Question: what job?", text)   # no emotion tag
        self.assertIn("(Someone just walked into the kitchen.)", text)
        self.assertNotIn("data:", text)

    def test_parse_finds_the_json(self):
        self.assertEqual(journal.parse('Sure! {"episode": "x"} hope that helps'), {"episode": "x"})
        self.assertIsNone(journal.parse("no json here"))
        self.assertIsNone(journal.parse("{broken"))


class ApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = MemoryStore(":memory:")
        self.now = time.mktime((2026, 12, 7, 10, 0, 0, 0, 0, -1))   # a Monday morning

    def test_saves_episode_facts_joke_and_follow_up(self):
        saved = journal.apply(self.store, {
            "episode": "Cheered Sam on about the Acme interview",
            "facts": ["Sam is interviewing for a robotics job at Acme", "Sam's cat is called Miso", ""],
            "joke": "Miso is the real engineer",
            "follow_up": {"about": "how Sam's Acme interview went", "date": "2026-12-10"},
        }, human="Sam", now=self.now)
        self.assertEqual(len(saved["facts"]), 2)
        self.assertEqual(saved["joke"], "Miso is the real engineer")
        fu = self.store.list_memories(kind="commitment")[0]
        self.assertEqual(time.localtime(fu["due_at"])[:4], (2026, 12, 10, 17))   # Thursday evening
        self.assertEqual(self.store.due_follow_ups(now=self.now, user_name="Sam"), [])
        self.assertEqual(len(self.store.due_follow_ups(now=self.now + 4 * DAY, user_name="Sam")), 1)

    def test_outdated_and_resolved_ids_are_retired(self):
        old = self.store.remember_fact("Sam lives in Austin", user_name="Sam")
        fu = self.store.add_memory("commitment", "how the move went", user_name="Sam", due_at=self.now - 10)
        journal.apply(self.store, {"facts": ["Sam lives in Denver now"], "outdated": [old["id"]],
                                   "resolved": [fu["id"], 9999, "x"]}, human="Sam", now=self.now)
        self.assertEqual([f["content"] for f in self.store.facts_about("Sam")], ["Sam lives in Denver now"])
        self.assertEqual(self.store.due_follow_ups(now=self.now, user_name="Sam"), [])

    def test_a_bad_date_means_tomorrow_and_never_the_past(self):
        journal.apply(self.store, {"follow_up": {"about": "how the dentist went", "date": "someday"}},
                      human="Sam", now=self.now)
        journal.apply(self.store, {"follow_up": {"about": "how the exam went", "date": "2020-01-01"}},
                      human="Sam", now=self.now)
        due = sorted(m["due_at"] for m in self.store.list_memories(kind="commitment"))
        self.assertGreaterEqual(due[0], self.now + 3600)
        self.assertEqual(time.localtime(due[1])[:3], (2026, 12, 8))

    def test_the_same_fact_twice_is_kept_once(self):
        self.store.remember_fact("Sam likes jazz", user_name="Sam")
        self.store.remember_fact("Sam likes pizza", user_name="Sam")   # different: both stay
        self.store.remember_fact("Sam likes jazz.", user_name="Sam")
        self.assertEqual(sorted(f["content"] for f in self.store.facts_about("Sam")),
                         ["Sam likes jazz.", "Sam likes pizza"])


class JournalWriteTests(unittest.TestCase):
    def test_writes_once_and_only_what_is_new(self):
        store = MemoryStore(":memory:")
        j = journal.Journal(store)
        client = FakeClient(json.dumps({"episode": "Talked about Sam's interview", "facts": ["Sam's cat is Miso"]}))
        saved = j.write(client, "m", HISTORY, robot="Rocky", human="Sam")
        self.assertEqual(saved["episode"], "Talked about Sam's interview")
        self.assertIn("Robotics engineer", client.prompts[0])
        self.assertIsNone(j.write(client, "m", HISTORY, robot="Rocky", human="Sam"))   # nothing new
        self.assertEqual(len(client.prompts), 1)
        more = HISTORY + [{"role": "user", "content": "what time is it"}, {"role": "assistant", "content": "[neutral] Ten."}]
        self.assertIsNone(j.write(client, "m", more, robot="Rocky", human="Sam"))   # one small question: no call
        self.assertEqual(len(client.prompts), 1)

    def test_known_facts_go_in_with_their_ids(self):
        store = MemoryStore(":memory:")
        fact = store.remember_fact("Sam lives in Austin", user_name="Sam")
        client = FakeClient("not json")
        self.assertIsNone(journal.Journal(store).write(client, "m", HISTORY, robot="Rocky", human="Sam"))
        self.assertIn(f"{fact['id']}: Sam lives in Austin", client.prompts[0])

    def test_skips_unrecognized_guest_and_passes_extra_body(self):
        store = MemoryStore(":memory:")
        j = journal.Journal(store)
        client = FakeClient(json.dumps({"episode": "Talked about robots", "facts": ["Sam builds robots"]}))
        self.assertIsNone(j.write(client, "m", HISTORY, robot="Rocky", human="a guest"))
        self.assertEqual(len(client.prompts), 0)
        self.assertEqual(store.list_memories(), [])

        j2 = journal.Journal(store)
        extra = {"reasoning": {"enabled": False}}
        j2.write(client, "m", HISTORY, robot="Rocky", human="Sam", extra_body=extra)
        self.assertEqual(client.kwargs[0].get("extra_body"), extra)


class RelationshipTests(unittest.TestCase):
    def test_days_first_talk_and_milestones(self):
        store = MemoryStore(":memory:")
        t0 = time.mktime((2026, 1, 1, 9, 0, 0, 0, 0, -1))
        first = store.note_talk("Sam", now=t0)
        self.assertTrue(first["first_today"])
        self.assertFalse(store.note_talk("Sam", now=t0 + 600)["first_today"])
        for d in range(1, 6):
            store.note_talk("Sam", now=t0 + d * DAY)
        seventh = store.note_talk("Sam", now=t0 + 6 * DAY)
        self.assertEqual(seventh["talk_days"], 7)
        self.assertEqual(seventh["milestone"], "7 days of talking")
        later = store.note_talk("sam", now=t0 + 20 * DAY)   # same person, whatever the case
        self.assertEqual(later["talk_days"], 8)
        self.assertGreater(later["since_last"], 13 * DAY)
        year = store.note_talk("Sam", now=t0 + 365 * DAY)
        self.assertEqual(year["milestone"], "1 year since you met")

    def test_context_has_the_relationship_facts_follow_ups_and_hello(self):
        store = MemoryStore(":memory:")
        store.note_talk("Sam")
        store.remember_fact("Sam's cat is called Miso", user_name="Sam")
        store.add_memory("commitment", "how Sam's interview went", user_name="Sam", due_at=time.time() - 60)
        store.add_memory("episode", "Fixed the printer together", user_name="Sam")
        ctx = store.build_context_prompt(active_user="Sam", today_note="First talk today.")
        self.assertIn("You and Sam: you have talked on 1 day", ctx)
        self.assertIn("still getting to know each other", ctx)
        self.assertIn("Miso", ctx)
        self.assertIn("Ask how this went", ctx)
        self.assertIn("(today) Fixed the printer together", ctx)
        self.assertIn("First talk today.", ctx)

    def test_an_older_database_gets_the_new_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "companion.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL DEFAULT "
                        "'episode', content TEXT NOT NULL, user_name TEXT NOT NULL DEFAULT '', room_id TEXT NOT NULL "
                        "DEFAULT 'default', embedding_json TEXT, importance REAL NOT NULL DEFAULT 0.5, created_at REAL "
                        "NOT NULL)")
            con.execute("INSERT INTO memories (kind, content, created_at) VALUES ('fact', 'Sam likes jazz', 1)")
            con.commit()
            con.close()
            store = MemoryStore(db)
            self.assertEqual([f["content"] for f in store.facts_about(None)], ["Sam likes jazz"])
            store.add_memory("commitment", "ask about it", due_at=5.0)
            store.close()


class FirstHelloTests(unittest.TestCase):
    def test_the_hello_note_comes_once(self):
        from brain import main
        old = (main.memory_store, main._hello_due, main._last_human_at)
        try:
            main.memory_store, main._hello_due = MemoryStore(":memory:"), None
            main._human_spoke()
            self.assertIn("first time you and", main._today_note())
            self.assertEqual(main._today_note(), "")   # used up by the reply it went into
            main._human_spoke()                        # the second talk today: no hello
            self.assertEqual(main._today_note(), "")
        finally:
            main.memory_store, main._hello_due, main._last_human_at = old


if __name__ == "__main__":
    unittest.main()
