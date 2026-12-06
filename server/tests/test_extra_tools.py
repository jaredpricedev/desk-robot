"""Unit tests for all 7 companion tools: memory, web search, reminders/alarms, .ics calendar, HA extras, conversions, intercom."""

from __future__ import annotations

import asyncio
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.fast_path import FastPathRouter
from memory import MemoryStore
from tools import (
    CalendarClient,
    HomeAssistantClient,
    ReminderManager,
    TOOL_SCHEMAS,
    TaskTracker,
    TimerManager,
    WebLookupClient,
    build_tool_actions,
    parse_clock_time,
    parse_ics_events,
    try_convert_or_math,
)


class FakeHAHttp:
    def __init__(self, states=None) -> None:
        self.calls: list[dict] = []
        self.states = states or {}

    def __call__(self, method, url, body, headers, timeout):
        self.calls.append({"method": method, "url": url, "body": body})
        if method == "GET" and "/api/states/" in url:
            ent = url.rsplit("/", 1)[-1]
            if ent in self.states:
                return 200, self.states[ent]
            return 404, {"error": "not found"}
        return 200, []


class ConversionAndMathTests(unittest.TestCase):
    def test_kitchen_workshop_temperature_tip_and_math(self) -> None:
        c1 = try_convert_or_math("How many tablespoons in a third of a cup?")
        self.assertIsNotNone(c1)
        assert c1 is not None
        self.assertAlmostEqual(c1["value"], 5.3333, places=2)

        c2 = try_convert_or_math("Convert 375 F to C")
        self.assertIsNotNone(c2)
        assert c2 is not None
        self.assertAlmostEqual(c2["value"], 190.5556, places=1)

        c3 = try_convert_or_math("18% tip on $64")
        self.assertIsNotNone(c3)
        assert c3 is not None
        self.assertEqual(c3["value"], 11.52)
        self.assertEqual(c3["total"], 75.52)

        c4 = try_convert_or_math("What is 17 times 24?")
        self.assertIsNotNone(c4)
        assert c4 is not None
        self.assertEqual(c4["value"], 408.0)

        c5 = try_convert_or_math("Convert 2.5 inches to mm")
        self.assertIsNotNone(c5)
        assert c5 is not None
        self.assertAlmostEqual(c5["value"], 63.5, places=1)


class RemindersAndCalendarTests(unittest.TestCase):
    def test_clock_parsing_persistence_and_room_handoff_fire(self) -> None:
        base = datetime.datetime(2026, 12, 6, 13, 0, 0)
        ts_pm = parse_clock_time("at 4:30 pm", now=base)
        self.assertIsNotNone(ts_pm)
        assert ts_pm is not None
        dt_pm = datetime.datetime.fromtimestamp(ts_pm)
        self.assertEqual((dt_pm.hour, dt_pm.minute), (16, 30))

        ts_rel = parse_clock_time("in 20 minutes", now=base)
        self.assertIsNotNone(ts_rel)
        assert ts_rel is not None
        self.assertAlmostEqual(ts_rel - base.timestamp(), 1200.0, places=1)

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp) / "rem.db"
                r1 = ReminderManager(db)
                added = r1.add_reminder("Take out trash", base.timestamp() + 60, kind="reminder", room_id="kitchen")
                r1.close()

                fired: list[tuple[str, str]] = []

                async def on_fire(item, room):
                    fired.append((item["title"], room))

                # Reopen DB after "restart" and verify room handoff to office
                r2 = ReminderManager(db, on_fire=on_fire, active_room_provider=lambda: "office")
                self.assertEqual(len(r2.list_pending()), 1)
                self.assertEqual(r2.list_pending()[0]["id"], added["id"])
                due = await r2.check_due(now=base.timestamp() + 120)
                self.assertEqual(len(due), 1)
                self.assertEqual(fired, [("Take out trash", "office")])
                self.assertEqual(r2.list_pending(), [])
                r2.close()

        asyncio.run(run())

    def test_ics_calendar_parser_and_client(self) -> None:
        today = datetime.date.today().strftime("%Y%m%d")
        ics = (
            "BEGIN:VCALENDAR\r\n"
            "BEGIN:VEVENT\r\n"
            f"DTSTART:{today}T140000\r\n"
            f"DTEND:{today}T150000\r\n"
            "SUMMARY:Design Review\r\n"
            "LOCATION:Office\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            f"DTSTART:{today}T183000\r\n"
            f"DTEND:{today}T193000\r\n"
            "SUMMARY:Dinner with\r\n"
            "  Friends\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        evs = parse_ics_events(ics)
        self.assertEqual(len(evs), 2)
        self.assertEqual(evs[0]["summary"], "Design Review")
        self.assertEqual(evs[1]["summary"], "Dinner with Friends")

        cal = CalendarClient(sources=["https://example.com/cal.ics"], fetch_fn=lambda src, t: ics)
        self.assertIn("Design Review", cal.format_today())
        nxt = cal.next_event(now=datetime.datetime.combine(datetime.date.today(), datetime.time(13, 0)))
        self.assertIsNotNone(nxt)
        assert nxt is not None
        self.assertEqual(nxt["summary"], "Design Review")


class WebLookupHAExtrasMemoryAndIntercomTests(unittest.TestCase):
    def test_web_lookup_openai_and_duckduckgo_fallback(self) -> None:
        def fake_openai(method, url, body, headers, timeout):
            self.assertIn("api.openai.com/v1/responses", url)
            return 200, {"output_text": "The 49ers lead 14 to 10 in the third quarter."}

        wl = WebLookupClient(openai_api_key="sk-test", http_fn=fake_openai)
        res = wl.search("49ers score")
        self.assertTrue(res["ok"])
        self.assertIn("49ers", res["answer"])

        def fake_ddg(method, url, body, headers, timeout):
            self.assertIn("api.duckduckgo.com", url)
            return 200, {"AbstractText": "Python is a high-level programming language."}

        wl_free = WebLookupClient(openai_api_key="", http_fn=fake_ddg)
        res2 = wl_free.search("Python")
        self.assertTrue(res2["ok"])
        self.assertIn("Python", res2["answer"])

    def test_fast_path_and_llm_tools_all_integrated(self) -> None:
        http = FakeHAHttp(states={
            "cover.garage_door": {
                "entity_id": "cover.garage_door",
                "state": "closed",
                "attributes": {"friendly_name": "Garage Door"},
            }
        })
        ha = HomeAssistantClient(url="http://ha.local:8123", token="tok", http_fn=http)
        timers = TimerManager()
        tasks = TaskTracker(":memory:")
        reminders = ReminderManager(":memory:")
        mem = MemoryStore(":memory:")
        announced: list[tuple[str, str]] = []

        router = FastPathRouter(
            ha,
            timers,
            tasks,
            reminders=reminders,
            memory=mem,
            announce_fn=lambda room, msg: (announced.append((room, msg)), f"ok:{room}")[1],
        )

        # Conversions
        r_conv = router.try_handle("Convert 180 C to F")
        self.assertIsNotNone(r_conv)
        assert r_conv is not None
        self.assertEqual(r_conv.intent, "convert")
        self.assertIn("356", r_conv.reply)

        # Alarm & reminder
        r_alarm = router.try_handle("Set an alarm for 7 am", room_id="bedroom")
        self.assertIsNotNone(r_alarm)
        assert r_alarm is not None
        self.assertEqual(r_alarm.intent, "reminder_add")

        r_rem = router.try_handle("Remind me at 4:30 pm to check the oven", room_id="kitchen")
        self.assertIsNotNone(r_rem)
        assert r_rem is not None
        self.assertEqual(r_rem.intent, "reminder_add")
        self.assertEqual(len(reminders.list_pending()), 2)

        # Quick memory save
        r_mem = router.try_handle("Remember that the gate code is 4821", room_id="office")
        self.assertIsNotNone(r_mem)
        assert r_mem is not None
        self.assertEqual(r_mem.intent, "memory_save")

        # HA scene, switch, state check
        r_sc = router.try_handle("Activate movie mode")
        self.assertIsNotNone(r_sc)
        assert r_sc is not None
        self.assertEqual(r_sc.intent, "ha_scene")
        self.assertEqual(http.calls[-1]["url"], "http://ha.local:8123/api/services/scene/turn_on")

        r_sw = router.try_handle("Turn off the office fan")
        self.assertIsNotNone(r_sw)
        assert r_sw is not None
        self.assertEqual(r_sw.intent, "ha_switch")
        self.assertEqual(http.calls[-1]["url"], "http://ha.local:8123/api/services/fan/turn_off")

        r_chk = router.try_handle("Is the garage door closed?")
        self.assertIsNotNone(r_chk)
        assert r_chk is not None
        self.assertEqual(r_chk.intent, "ha_check")
        self.assertIn("closed", r_chk.reply.lower())

        # Room intercom
        r_ann = router.try_handle("Tell the kitchen dinner is ready")
        self.assertIsNotNone(r_ann)
        assert r_ann is not None
        self.assertEqual(r_ann.intent, "announce")
        self.assertEqual(announced[-1], ("kitchen", "dinner is ready"))

        # LLM tool actions verify memory recall & all 13 schemas present
        schema_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
        self.assertEqual(len(schema_names), 13)
        actions = build_tool_actions(
            ha, timers, tasks, memory=mem, reminders=reminders,
            announce_fn=lambda r, m: f"{r}:{m}",
        )
        recall_text, _ = actions["manage_memory"]({"action": "recall", "content": "gate code"})
        self.assertIn("4821", recall_text)

        timers.shutdown()
        tasks.close()
        reminders.close()
        mem.close()


class TimerFromAnotherThreadTests(unittest.TestCase):
    def test_a_timer_the_model_starts_still_rings(self):
        """The model's tools run in a worker thread with no event loop: the timer goes to the brain's loop."""
        import asyncio
        import threading
        from tools.timers import TimerManager

        fired: list[str] = []

        async def run():
            tm = TimerManager(on_fire=lambda rec, room: fired.append(rec.label))
            tm.loop = asyncio.get_running_loop()
            for label in ("pasta", "eggs"):
                t = threading.Thread(target=lambda lb=label: tm.start_timer(1, label=lb))
                t.start()
                t.join()
            t = threading.Thread(target=lambda: tm.cancel_timer(label="eggs"))
            t.start()
            t.join()
            await asyncio.sleep(1.3)

        asyncio.run(run())
        self.assertEqual(fired, ["pasta"])


if __name__ == "__main__":
    unittest.main()
