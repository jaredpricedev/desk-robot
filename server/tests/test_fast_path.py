"""Phase 2 tests: Fast-Path intent router (<300ms, no LLM), timer handoff, SQLite tasks, and mocked HA API."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.fast_path import FastPathRouter, parse_duration_seconds
from tools import HomeAssistantClient, TOOL_SCHEMAS, TaskTracker, TimerManager, WeatherClient, build_tool_actions


class FakeHAHttp:
    """Records Home Assistant REST calls and returns mocked responses."""

    def __init__(self, status: int = 200, response=None) -> None:
        self.status = status
        self.response = [] if response is None else response
        self.calls: list[dict] = []

    def __call__(self, method: str, url: str, body, headers: dict, timeout: float):
        self.calls.append({
            "method": method,
            "url": url,
            "body": body,
            "headers": headers,
            "timeout": timeout,
        })
        return self.status, self.response


class FastPathAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.http = FakeHAHttp()
        self.ha = HomeAssistantClient(
            url="http://homeassistant.local:8123",
            token="test-ha-token-1234",
            http_fn=self.http,
        )
        self.timers = TimerManager()
        self.tasks = TaskTracker(":memory:")
        self.router = FastPathRouter(self.ha, self.timers, self.tasks)

    def tearDown(self) -> None:
        self.timers.shutdown()
        self.tasks.close()

    def test_turn_off_kitchen_lights_fast_path_under_300ms(self) -> None:
        t0 = time.perf_counter()
        res = self.router.try_handle("Turn off kitchen lights", room_id="office")
        wall_ms = (time.perf_counter() - t0) * 1000.0

        self.assertIsNotNone(res)
        assert res is not None
        self.assertTrue(res.handled)
        self.assertEqual(res.intent, "light_off")
        self.assertLess(res.elapsed_ms, 300.0)
        self.assertLess(wall_ms, 300.0)
        self.assertIn("off", res.reply.lower())

        self.assertEqual(len(self.http.calls), 1)
        call = self.http.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "http://homeassistant.local:8123/api/services/light/turn_off")
        self.assertEqual(call["headers"]["Authorization"], "Bearer test-ha-token-1234")
        self.assertEqual(call["body"], {"area_id": "kitchen"})

    def test_set_5_minute_timer_fast_path_under_300ms(self) -> None:
        t0 = time.perf_counter()
        res = self.router.try_handle("Set a 5 minute timer", room_id="kitchen")
        wall_ms = (time.perf_counter() - t0) * 1000.0

        self.assertIsNotNone(res)
        assert res is not None
        self.assertTrue(res.handled)
        self.assertEqual(res.intent, "timer_start")
        self.assertLess(res.elapsed_ms, 300.0)
        self.assertLess(wall_ms, 300.0)
        self.assertIn("5 minutes", res.reply.lower())

        active = self.timers.active_timers()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].duration_s, 300.0)
        self.assertEqual(active[0].created_room, "kitchen")
        self.assertEqual(active[0].target_room, "kitchen")

    def test_light_dim_and_climate_and_task_capture_intents(self) -> None:
        # Dim light
        dim = self.router.try_handle("Dim bedroom lights to 40%", room_id="bedroom")
        self.assertIsNotNone(dim)
        assert dim is not None
        self.assertEqual(dim.intent, "light_dim")
        self.assertEqual(self.http.calls[-1]["url"], "http://homeassistant.local:8123/api/services/light/turn_on")
        self.assertEqual(self.http.calls[-1]["body"], {"area_id": "bedroom", "brightness_pct": 40})

        # Climate temp
        clim = self.router.try_handle("Set thermostat to 72 degrees", room_id="office")
        self.assertIsNotNone(clim)
        assert clim is not None
        self.assertEqual(clim.intent, "climate_temp")
        self.assertEqual(self.http.calls[-1]["url"], "http://homeassistant.local:8123/api/services/climate/set_temperature")
        self.assertEqual(self.http.calls[-1]["body"]["temperature"], 72.0)

        # Quick shopping list capture -> local SQLite + HA todo sync
        add = self.router.try_handle("Add oat milk to my shopping list", room_id="kitchen")
        self.assertIsNotNone(add)
        assert add is not None
        self.assertEqual(add.intent, "task_add")
        self.assertEqual(self.http.calls[-1]["url"], "http://homeassistant.local:8123/api/services/todo/add_item")
        self.assertEqual(self.http.calls[-1]["body"]["item"], "oat milk")

        # Complete task -> logs momentum
        done = self.router.try_handle("Check off oat milk", room_id="kitchen")
        self.assertIsNotNone(done)
        assert done is not None
        self.assertEqual(done.intent, "task_complete")
        self.assertEqual(done.data["momentum"]["completed_recent"], 1)

    def test_complex_and_compound_requests_fall_back_to_llm(self) -> None:
        self.assertIsNone(self.router.try_handle("Turn off kitchen lights and tell me a joke", room_id="office"))
        self.assertIsNone(self.router.try_handle("Why is the kitchen so bright right now?", room_id="office"))
        self.assertIsNone(self.router.try_handle("Explain how a buck converter works", room_id="office"))
        self.assertEqual(len(self.http.calls), 0)

    def test_duration_parser_variants(self) -> None:
        self.assertEqual(parse_duration_seconds("5 minute timer"), 300.0)
        self.assertEqual(parse_duration_seconds("1 hour and 15 minutes"), 4500.0)
        self.assertEqual(parse_duration_seconds("a minute"), 60.0)
        self.assertEqual(parse_duration_seconds("45 seconds"), 45.0)
        self.assertIsNone(parse_duration_seconds("no time here"))


class TimerHandoffTests(unittest.TestCase):
    def test_timer_started_in_kitchen_hands_off_and_fires_in_office(self) -> None:
        async def run():
            current_room = {"active": "kitchen"}
            fired_events: list[tuple[str, str]] = []

            async def on_fire(rec, room):
                fired_events.append((rec.timer_id, room))

            mgr = TimerManager(
                on_fire=on_fire,
                active_room_provider=lambda: current_room["active"],
            )
            rec = mgr.start_timer(1.0, label="tea", room_id="kitchen")
            # Override end time to fire quickly (80 ms) for deterministic fast test
            rec.ends_at = time.time() + 0.08
            # Reschedule with short delay
            mgr._tasks[rec.timer_id].cancel()
            mgr._schedule(rec)

            # User walks to office before timer fires -> room-to-room handoff
            current_room["active"] = "office"
            moved = mgr.handoff_room("office")
            self.assertEqual(len(moved), 1)
            self.assertEqual(rec.target_room, "office")

            await asyncio.sleep(0.15)
            self.assertEqual(fired_events, [(rec.timer_id, "office")])
            self.assertTrue(rec.fired)
            mgr.shutdown()

        asyncio.run(run())


class TaskTrackerAndLLMToolsTests(unittest.TestCase):
    def test_sqlite_task_and_momentum_persistence_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "companion.db"
            t1 = TaskTracker(db)
            t1.add_task("Order M2 screws", list_name="tasks", room_id="office")
            t1.add_task("Solder speaker amp", list_name="tasks", room_id="office")
            t1.complete_task("M2 screws", room_id="office")
            t1.close()

            # Reopen database to verify persistence
            t2 = TaskTracker(db)
            open_tasks = t2.list_tasks()
            self.assertEqual(len(open_tasks), 1)
            self.assertEqual(open_tasks[0]["title"], "Solder speaker amp")
            momentum = t2.momentum_summary()
            self.assertEqual(momentum["open_count"], 1)
            self.assertEqual(momentum["completed_total"], 1)
            t2.close()

    def test_llm_fallback_tool_schemas_and_handlers(self) -> None:
        http = FakeHAHttp()
        ha = HomeAssistantClient(url="http://ha.local:8123", token="tok-abc", http_fn=http)
        timers = TimerManager()
        tasks = TaskTracker(":memory:")

        schema_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
        self.assertTrue(
            {"control_lights", "set_climate", "manage_timer", "manage_tasks", "get_weather", "get_time_date"}.issubset(
                schema_names
            )
        )

        actions = build_tool_actions(ha, timers, tasks, room_provider=lambda: "office")
        out_light, img = actions["control_lights"]({"target": "kitchen", "on": False})
        self.assertIsNone(img)
        self.assertTrue(json.loads(out_light)["ok"])

        out_timer, _ = actions["manage_timer"]({"action": "start", "duration_seconds": 120, "label": "coffee"})
        self.assertIn("coffee", out_timer)
        self.assertEqual(len(timers.active_timers()), 1)

        out_add, _ = actions["manage_tasks"]({"action": "add", "title": "Review PR", "list_name": "tasks"})
        self.assertIn("Review PR", out_add)
        out_done, _ = actions["manage_tasks"]({"action": "complete", "title": "Review PR"})
        self.assertIn("Completed", out_done)

        timers.shutdown()
        tasks.close()


class WeatherAndTimeFastPathTests(unittest.TestCase):
    def test_weather_and_time_fast_path_and_llm_tool(self) -> None:
        def fake_get(url: str, timeout: float):
            if "geocoding-api.open-meteo.com" in url:
                return 200, {"results": [{"name": "Denver", "admin1": "Colorado", "latitude": 39.74, "longitude": -104.99}]}
            if "api.open-meteo.com" in url:
                return 200, {
                    "current": {"temperature_2m": 54.4, "weather_code": 61},
                    "daily": {"temperature_2m_max": [60.2], "temperature_2m_min": [38.1], "precipitation_probability_max": [70]},
                }
            return 404, {}

        weather = WeatherClient(lat=41.88, lon=-87.63, unit="f", location_name="Chicago", http_fn=fake_get)
        ha = HomeAssistantClient(url="", token="")
        timers = TimerManager()
        tasks = TaskTracker(":memory:")
        router = FastPathRouter(ha, timers, tasks, weather=weather)

        # Local weather
        w_local = router.try_handle("What's the weather outside?", room_id="office")
        self.assertIsNotNone(w_local)
        assert w_local is not None
        self.assertEqual(w_local.intent, "weather")
        self.assertEqual(w_local.data["icon"], "drop")
        self.assertIn("Chicago", w_local.reply)
        self.assertIn("54", w_local.reply)

        # Named city weather
        w_city = router.try_handle("What is the weather in Denver?", room_id="office")
        self.assertIsNotNone(w_city)
        assert w_city is not None
        self.assertIn("Denver, Colorado", w_city.reply)

        # Time & Date
        t_res = router.try_handle("What time is it?", room_id="office")
        self.assertIsNotNone(t_res)
        assert t_res is not None
        self.assertEqual(t_res.intent, "time_now")

        d_res = router.try_handle("What's today's date?", room_id="office")
        self.assertIsNotNone(d_res)
        assert d_res is not None
        self.assertEqual(d_res.intent, "date_now")

        # LLM tool handlers
        actions = build_tool_actions(ha, timers, tasks, weather=weather)
        wx_text, _ = actions["get_weather"]({"city": "Denver"})
        self.assertIn("Denver", wx_text)
        tm_text, _ = actions["get_time_date"]({})
        self.assertIn("It is", tm_text)

        timers.shutdown()
        tasks.close()


if __name__ == "__main__":
    unittest.main()
