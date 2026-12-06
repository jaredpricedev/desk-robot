"""Forecasts, the news, adding to the calendar, and the locks. No network: fake services."""

import datetime
import unittest

from brain.fast_path import FastPathRouter
from tools.calendar_ics import CalendarClient, LocalEvents, parse_event_when
from tools.home_assistant import HomeAssistantClient
from tools.news import NewsClient
from tools.tasks import TaskTracker
from tools.timers import TimerManager
from tools.weather import WeatherClient

TODAY = datetime.date.today()
DATES = [(TODAY + datetime.timedelta(days=i)).isoformat() for i in range(7)]


def weather_http(url, timeout):
    return 200, {"current": {"temperature_2m": 61, "weather_code": 2}, "daily": {
        "time": DATES, "temperature_2m_max": [64, 58, 55, 60, 70, 72, 66],
        "temperature_2m_min": [48, 45, 44, 47, 52, 55, 50],
        "precipitation_probability_max": [10, 80, 40, 5, 0, 0, 30], "weather_code": [2, 63, 3, 1, 0, 0, 80]}}


RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Big storm heads east</title></item><item><title>Markets &amp; more</title></item>
<item><title>Big storm heads east</title></item><item><title>Probe reaches Saturn</title></item>
</channel></rss>"""
PODCAST = b"""<?xml version="1.0"?><rss><channel><item><title>News: 9 AM</title>
<enclosure url="https://example.invalid/news.mp3" type="audio/mpeg"/></item></channel></rss>"""


class FakeHA(HomeAssistantClient):
    def __init__(self):
        super().__init__(url="http://ha.invalid:8123", token="x")
        self.calls = []

    def call_service(self, domain, service, data=None):
        self.calls.append((domain, service, data))
        return {"ok": True, "status": 200}


def router(**kw):
    base = dict(weather=WeatherClient(lat=1, lon=2, http_fn=weather_http),
                calendar=CalendarClient(sources=[], local=LocalEvents(":memory:")),
                news=NewsClient(fetch=lambda url, t: PODCAST if "500005" in url else RSS))
    base.update(kw)
    ha = base.pop("ha", HomeAssistantClient())
    return FastPathRouter(ha, TimerManager(), TaskTracker(":memory:"), **base)


class ForecastTests(unittest.TestCase):
    def test_tomorrow_and_named_days(self):
        r = router().try_handle("what's the weather tomorrow")
        self.assertEqual(r.reply, "Tomorrow: rainy, a high of 58 and a low of 45, 80 percent chance of rain.")
        self.assertIn("percent chance of rain", router().try_handle("will it rain tomorrow?").reply)
        friday = (4 - TODAY.weekday()) % 7
        r = router().try_handle("what's the forecast for friday")
        self.assertTrue(r.reply.startswith("Friday:"))
        self.assertIn(f"high of {[64, 58, 55, 60, 70, 72, 66][friday]}", r.reply)
        self.assertTrue(router().try_handle("what's the weather this weekend").handled)
        self.assertIn("61 degrees", router().try_handle("what's the weather").reply)   # today, as before

    def test_the_mirror_gets_days(self):
        w = WeatherClient(lat=1, lon=2, http_fn=weather_http).get_weather()
        self.assertEqual(len(w["days"]), 7)
        self.assertEqual(w["days"][1]["condition"], "rainy")


class NewsTests(unittest.TestCase):
    def test_headlines(self):
        r = router().try_handle("what's the news")
        self.assertEqual(r.reply, "Top stories from NPR. Big storm heads east. Markets & more. Probe reaches Saturn.")
        self.assertTrue(router().try_handle("tell me the tech news").reply.startswith("Technology news from NPR."))
        self.assertIsNone(router().try_handle("what's the gossip news"))   # no such feed: the model can search

    def test_play_the_news(self):
        played = []
        r = router(sound=lambda cmd, room: played.append(cmd) or {"ok": True}).try_handle("play the news")
        self.assertEqual(r.intent, "news_play")
        self.assertEqual(played[0]["url"], "https://example.invalid/news.mp3")
        self.assertEqual(played[0]["label"], "NPR News Now")

    def test_a_feed_with_entities_is_refused(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
        res = NewsClient(fetch=lambda url, t: evil).headlines()
        self.assertFalse(res["ok"])


class CalendarTests(unittest.TestCase):
    def test_add_and_ask(self):
        r = router()
        res = r.try_handle("add dentist appointment to my calendar on tuesday at 3")
        self.assertEqual(res.intent, "calendar_add")
        self.assertIn("dentist appointment", res.reply)
        self.assertIn("3:00 PM", res.reply)
        tue = TODAY + datetime.timedelta(days=(1 - TODAY.weekday()) % 7)
        events = r.calendar.events_for_day(tue)
        self.assertEqual([e["summary"] for e in events], ["dentist appointment"])
        self.assertEqual(events[0]["start"].hour, 15)
        r.try_handle("put lunch with Sam on my calendar tomorrow at noon")
        ans = r.try_handle("what's on my calendar tomorrow")
        self.assertIn("lunch with Sam at 12:00 PM", ans.reply)
        self.assertIn("lunch with Sam", [e["summary"] for e in r.calendar.snapshot(now=datetime.datetime.combine(
            TODAY + datetime.timedelta(days=1), datetime.time(8)))])

    def test_no_day_asks(self):
        self.assertIn("When is it", router().try_handle("add the party to my calendar").reply)

    def test_to_home_assistant_when_named(self):
        ha = FakeHA()
        r = router(ha=ha, ha_calendar="calendar.family")
        r.try_handle("add pay rent to my calendar on the 1st")
        domain, service, data = ha.calls[-1]
        self.assertEqual((domain, service, data["entity_id"], data["summary"]), ("calendar", "create_event",
                                                                               "calendar.family", "pay rent"))
        self.assertIn("start_date", data)                       # all day
        self.assertEqual(r.calendar.local.events(), [])         # not twice

    def test_dates(self):
        now = datetime.datetime(2026, 12, 6, 10, 0)
        start, all_day, rest = parse_event_when("party on march 4th", now)
        self.assertEqual((start.date(), all_day, rest), (datetime.date(2027, 3, 4), True, "party"))
        start, all_day, rest = parse_event_when("call mom at 5:30 pm", now)
        self.assertEqual((start, all_day, rest), (datetime.datetime(2026, 12, 6, 17, 30), False, "call mom"))
        self.assertIsNone(parse_event_when("buy milk", now))


class LockTests(unittest.TestCase):
    def test_locking(self):
        ha = FakeHA()
        r = router(ha=ha)
        self.assertEqual(r.try_handle("lock the front door").reply, "Locked front door.")
        self.assertEqual(ha.calls[-1], ("lock", "lock", {"entity_id": "lock.front_door"}))
        self.assertEqual(r.try_handle("lock up").reply, "Locked all the doors.")
        self.assertEqual(ha.calls[-1][2], {"entity_id": "all"})
        self.assertIsNone(r.try_handle("lock in"))

    def test_unlocking_is_off_unless_set(self):
        ha = FakeHA()
        self.assertEqual(router(ha=ha).try_handle("unlock the front door").intent, "unlock_refused")
        self.assertEqual(ha.calls, [])
        self.assertIsNone(router(ha=ha).try_handle("unlock my phone"))

    def test_with_a_pin(self):
        ha = FakeHA()
        r = router(ha=ha, unlock_by_voice="pin", lock_pin="4321")
        self.assertEqual(r.try_handle("unlock the front door").intent, "unlock_refused")
        self.assertEqual(r.try_handle("unlock the front door, 1 2 3 4").reply, "That's not the code.")
        self.assertEqual(r.try_handle("unlock the front door, code 4 3 2 1").reply, "Unlocked front door.")
        self.assertEqual(ha.calls, [("lock", "unlock", {"entity_id": "lock.front_door"})])

    def test_by_known_voice(self):
        ha = FakeHA()
        who = {"role": "guest"}
        r = router(ha=ha, unlock_by_voice="household", speaker_role=lambda: who["role"])
        self.assertEqual(r.try_handle("unlock the back door").intent, "unlock_refused")
        who["role"] = "household"
        self.assertEqual(r.try_handle("unlock the back door").intent, "unlock")


if __name__ == "__main__":
    unittest.main()
