"""Fast-Path deterministic intent router (Alexa replacement).

Intercepts deterministic smart-home, timer, and quick list/task commands before
the LLM so they execute in <300ms with cached/templated in-character replies.
Complex, multi-step, or open-ended requests return None to fall back to the LLM
(which exposes the exact same tools).
"""

from __future__ import annotations

import datetime
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tools.calendar_ics import CalendarClient, describe_when, parse_event_when
from tools.conversions import try_convert_or_math
from tools.home_assistant import HomeAssistantClient
from tools.news import NewsClient
from tools.news import spoken as news_spoken
from tools.reminders import REPEAT_WORDS_RE, ReminderManager, parse_repeat, parse_when
from tools.tasks import TaskTracker
from tools.timers import TimerManager, format_duration
from tools.weather import WeatherClient

_WORD_NUMBERS: dict[str, int] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "sixty": 60,
}

# Compound/open-ended phrasing should fall back to the LLM rather than being half-handled.
_COMPOUND_RE = re.compile(
    r"\b(?:and\s+(?:then|also|tell|explain|play|set|turn|add|check|ask|what|why|how)|"
    r"after\s+that|because\s+|if\s+it|when\s+i)\b",
    re.IGNORECASE,
)

# ── Light patterns ────────────────────────────────────────────────────────────
_LIGHT_ON_OFF_RE = re.compile(
    r"^(?:please\s+)?(?:turn|switch|shut)\s+(?P<state>on|off)\s+(?:the\s+)?(?P<target>.+?)(?:\s+please)?[.!?]*$"
    r"|^(?:please\s+)?(?:turn|switch|shut)\s+(?:the\s+)?(?P<target2>.+?)\s+(?P<state2>on|off)(?:\s+please)?[.!?]*$"
    r"|^(?:the\s+)?(?P<target3>[a-z0-9 ]*?\s*lights?)\s+(?P<state3>on|off)[.!?]*$",
    re.IGNORECASE,
)
_LIGHT_DIM_RE = re.compile(
    r"^(?:please\s+)?(?:dim|set|brighten)\s+(?:the\s+)?(?P<target>.+?\b(?:lights?|lamps?|bulbs?))\s+(?:to\s+)?(?P<pct>\d{1,3})\s*(?:%|percent)[.!?]*$",
    re.IGNORECASE,
)
_LIGHT_KEYWORD_RE = re.compile(r"\b(?:lights?|lamps?|bulbs?)\b", re.IGNORECASE)

# ── Climate patterns ──────────────────────────────────────────────────────────
_CLIMATE_TEMP_RE = re.compile(
    r"^(?:please\s+)?set\s+(?:the\s+)?(?:(?P<target>[a-z ]+?)\s+)?(?:thermostat|temperature|temp|ac|air\s*conditioning|heat|heater|climate)\s+(?:to\s+)?(?P<temp>\d{2}(?:\.\d)?)\s*(?:degrees?|°|f|c)?[.!?]*$",
    re.IGNORECASE,
)
_CLIMATE_MODE_RE = re.compile(
    r"^(?:please\s+)?(?:turn|switch)\s+(?P<state>on|off)\s+(?:the\s+)?(?:(?P<target>[a-z ]+?)\s+)?(?P<kind>ac|air\s*conditioning|heat|heater|thermostat|hvac)[.!?]*$"
    r"|^(?:please\s+)?set\s+(?:the\s+)?(?:(?P<target2>[a-z ]+?)\s+)?(?:thermostat|hvac|climate)\s+to\s+(?P<mode>heat|cool|auto|off)[.!?]*$",
    re.IGNORECASE,
)

# ── Timer patterns ────────────────────────────────────────────────────────────
_DURATION_PART_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty-five|forty|sixty)\s*"
    r"(?P<unit>hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.IGNORECASE,
)
_TIMER_START_RE = re.compile(
    r"^(?:please\s+)?(?:set|start|create|make|put)\s+(?:a\s+|an\s+|me\s+a\s+)?(?P<body>.+?\btimer\b.*?|\btimer\b.+)[.!?]*$",
    re.IGNORECASE,
)
_TIMER_CANCEL_RE = re.compile(
    r"^(?:please\s+)?(?:cancel|stop|delete|clear|kill)\s+(?:the\s+|my\s+)?(?:(?P<label>[a-z0-9 ]+?)\s+)?timers?[.!?]*$",
    re.IGNORECASE,
)
_TIMER_STATUS_RE = re.compile(
    r"^(?:how\s+much\s+time(?:\s+is)?\s+left(?:\s+on\s+(?:the|my)\s+timer)?|"
    r"(?:check|show|what(?:'s| is)\s+on)\s+(?:the\s+|my\s+)?timers?)[.!?]*$",
    re.IGNORECASE,
)

# ── Task / quick list capture patterns ────────────────────────────────────────
_TASK_ADD_RE = re.compile(
    r"^(?:please\s+)?(?:add|put)\s+(?P<item>.+?)\s+(?:to|on)\s+(?:my\s+|the\s+)?(?P<list>[a-z ]+?)(?:\s+list)?[.!?]*$"
    r"|^(?:please\s+)?(?:remind\s+me\s+to|capture\s+task:?|add\s+task:?)\s+(?P<item2>.+?)[.!?]*$",
    re.IGNORECASE,
)
_TASK_DONE_RE = re.compile(
    r"^(?:please\s+)?(?:check\s+off|complete|finish|mark\s+done|cross\s+off)\s+(?P<item>.+?)(?:\s+off(?:\s+my\s+list)?)?[.!?]*$"
    r"|^(?:please\s+)?mark\s+(?P<item2>.+?)\s+(?:as\s+)?(?:done|complete|completed)[.!?]*$",
    re.IGNORECASE,
)
_TASK_LIST_RE = re.compile(
    r"^(?:what(?:'s| is)\s+on|read|show|list)\s+(?:my\s+|the\s+)?(?P<list>shopping|grocery|groceries|to-?do|tasks?)(?:\s+list)?[.!?]*$",
    re.IGNORECASE,
)

# ── Weather & Time/Date patterns ──────────────────────────────────────────────
_WEATHER_RE = re.compile(
    r"^(?:what(?:'s| is)\s+(?:the\s+)?(?:weather|forecast|temperature|temp)|"
    r"how(?:'s| is)\s+(?:the\s+)?weather|"
    r"is\s+it\s+(?:raining|going\s+to\s+rain|snowing|cold|hot|warm)|"
    r"check\s+(?:the\s+)?weather)"
    r"(?:\s+(?:like|outside|today|right\s+now))*"
    r"(?:\s+in\s+(?P<city>[a-zA-Z0-9 .,'-]{2,40}))?"
    r"(?:\s+(?:today|right\s+now|outside))?[?!.]*$",
    re.IGNORECASE,
)
_FORECAST_RE = re.compile(
    r"^(?:what(?:'s|\s+is|\s+will)\s+(?:the\s+)?(?:weather|forecast)(?:\s+be)?(?:\s+like)?|"
    r"how(?:'s|\s+is|\s+will)\s+(?:the\s+)?weather(?:\s+be)?(?:\s+looking)?|"
    r"(?:is\s+it|will\s+it|is\s+it\s+going\s+to)\s+(?:rain|snow|be\s+(?:cold|hot|warm|nice|sunny))|"
    r"do\s+i\s+need\s+an?\s+(?:umbrella|jacket|coat))"
    r"\s+(?:for\s+|on\s+)?(?P<when>tomorrow|this\s+weekend|the\s+weekend|this\s+week|"
    r"(?:this\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))"
    r"(?:\s+in\s+(?P<city>[a-zA-Z .,'-]{2,40}?))?[?!.]*$"
    r"|^what(?:'s|\s+is)\s+the\s+(?P<when2>weekend|week|tomorrow's)\s+forecast[?!.]*$",
    re.IGNORECASE,
)
_TIME_RE = re.compile(
    r"^(?:what(?:'s| is)\s+(?:the\s+)?(?:current\s+)?time|what\s+time\s+is\s+it|"
    r"tell\s+me\s+the\s+time)[?!.]*$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"^(?:what(?:'s| is)\s+(?:today(?:'s)?\s+)?date|what\s+day\s+(?:is\s+it|of\s+the\s+week\s+is\s+it))[?!.]*$",
    re.IGNORECASE,
)

# ── Alarms, Clock Reminders, Calendar, Memory, HA Extras & Intercom ──────────
_ALARM_RE = re.compile(
    r"^(?:please\s+)?(?:set\s+(?:an?\s+)?alarm\s+(?:for\s+)?(?P<when>.+?)|"
    r"wake\s+me\s+up\s+(?P<when2>.+?))[.!?]*$",
    re.IGNORECASE,
)
_REMINDER_AT_RE = re.compile(
    r"^(?:please\s+)?remind\s+me\s+(?P<body>.*?\b(?:at\s+\d|tomorrow\s+at|in\s+\d+\s*(?:hour|hr|min|sec)|at\s+noon|at\s+midnight).*?)[.!?]*$",
    re.IGNORECASE,
)
_REMINDER_CANCEL_RE = re.compile(
    r"^(?:please\s+)?(?:cancel|delete|clear)\s+(?:my\s+|the\s+)?(?:(?P<query>[a-z0-9 ]+?)\s+)?(?P<kind>alarms?|reminders?)[.!?]*$",
    re.IGNORECASE,
)
_CALENDAR_TODAY_RE = re.compile(
    r"^(?:what(?:'s| is)\s+(?:on\s+)?my\s+(?:calendar|schedule|agenda)(?:\s+today)?|check\s+my\s+calendar)[?!.]*$",
    re.IGNORECASE,
)
_CALENDAR_NEXT_RE = re.compile(
    r"^(?:when(?:'s| is)\s+my\s+next\s+(?:meeting|event|appointment)|what(?:'s| is)\s+next\s+on\s+my\s+calendar)[?!.]*$",
    re.IGNORECASE,
)
_CALENDAR_DAY_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+(?:on\s+)?my\s+(?:calendar|schedule|agenda)|what\s+do\s+i\s+have(?:\s+going\s+on)?|"
    r"what(?:'s|\s+is)\s+happening|am\s+i\s+(?:free|busy))\s+(?:for\s+|on\s+)?"
    r"(?P<day>tomorrow|(?:this\s+|next\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))[?!.]*$",
    re.IGNORECASE,
)
_CALENDAR_ADD_RE = re.compile(
    r"^(?:please\s+)?(?:add|put|schedule|create|make|book)\s+(?:an?\s+)?(?:(?:event|appointment|meeting)\s+)?"
    r"(?:(?:called|for)\s+)?(?P<body>.+?)\s+(?:to|on|in|into)\s+(?:my\s+|the\s+|our\s+)?(?:calendar|schedule)"
    r"(?P<rest>(?:\s+.+?)?)[.!?]*$"
    r"|^(?:please\s+)?schedule\s+(?:an?\s+)?(?P<body2>.+?)[.!?]*$",
    re.IGNORECASE,
)
_NEWS_RE = re.compile(
    r"^(?:what(?:'s|\s+is)\s+(?:the\s+)?(?:latest\s+)?(?:(?P<topic>[a-z]+)\s+)?(?:news|headlines)(?:\s+today)?|"
    r"(?:give|tell|read)\s+me\s+(?:the\s+)?(?:latest\s+)?(?:(?P<topic2>[a-z]+)\s+)?(?:news|headlines)|"
    r"what(?:'s|\s+is)\s+(?:happening|going\s+on)\s+in\s+the\s+world|(?:the\s+)?(?:news|headlines))[?!.]*$",
    re.IGNORECASE,
)
_NEWS_PLAY_RE = re.compile(
    r"^(?:please\s+)?(?:play|put\s+on|start)\s+(?:the\s+)?(?:news|news\s+bulletin|npr|npr\s+news|"
    r"(?:my\s+|the\s+)?(?:flash|news)\s+briefing)(?:\s+please)?[.!?]*$|^(?:my\s+|the\s+)?(?:flash|news)\s+briefing[.!?]*$",
    re.IGNORECASE,
)
_LOCK_RE = re.compile(
    r"^(?:please\s+)?(?:(?P<act>lock|unlock)\s+(?P<target>.+?)|(?P<up>lock\s+up|lock\s+everything))"
    r"(?:[,\s]+(?:(?:the\s+)?(?:code|pin|passcode)(?:\s+is)?\s*)?(?P<pin>(?:\d[\s-]*){3,8}))?(?:\s+please)?[.!?]*$",
    re.IGNORECASE,
)
_REMEMBER_RE = re.compile(
    r"^(?:please\s+)?remember\s+(?:that\s+)?(?P<fact>.{3,200})[.!?]*$",
    re.IGNORECASE,
)
_HA_SCENE_RE = re.compile(
    r"^(?:please\s+)?(?:activate|run|start|set)\s+(?:the\s+)?(?P<scene>[a-z0-9 ]+?)\s+(?:scene|mode)[.!?]*$",
    re.IGNORECASE,
)
_HA_SWITCH_RE = re.compile(
    r"^(?:please\s+)?(?:turn|switch)\s+(?P<state>on|off)\s+(?:the\s+)?(?P<target>.+?\b(?:fan|plug|switch|outlet|coffee\s*maker|heater|humidifier)\b.*?)[.!?]*$",
    re.IGNORECASE,
)
_HA_CHECK_RE = re.compile(
    r"^is\s+(?:the\s+)?(?P<target>[a-z0-9 ]+?\b(?:garage\s*door|front\s*door|back\s*door|lock|door|window|sensor)\b.*?)\s+(?:open|closed|locked|unlocked|on|off)[?!.]*$",
    re.IGNORECASE,
)
_ANNOUNCE_RE = re.compile(
    r"^(?:please\s+)?(?:announce\s+(?:to\s+(?:the\s+)?(?P<room>[a-z0-9_ ]+?)\s+(?:that\s+)?)?|broadcast\s+(?:that\s+)?)(?P<msg>.{2,160})[.!?]*$"
    r"|^(?:please\s+)?tell\s+(?:the\s+)?(?P<room2>kitchen|office|bedroom|living\s*room|hallway|basement|garage|everyone|all\s*rooms)\s+(?:that\s+)?(?P<msg2>.{2,160})[.!?]*$",
    re.IGNORECASE,
)


# ── Music & sleep sounds (brain/sound.py plays them) ─────────────────────────
_PLAY_RE = re.compile(r"^(?:please\s+)?(?:play|put\s+on|start)\s+(?P<what>.+?)(?:\s+please)?[.!?]*$", re.IGNORECASE)
_SOUND_STOP_RE = re.compile(
    r"^(?:please\s+)?(?:stop|pause|turn\s+off|kill|end|cut)(?:\s+(?:the\s+|that\s+|this\s+)?"
    r"(?P<what>music|radio|song|station|sounds?|sleep\s+sounds|noise|white\s+noise|rain(?:\s+sounds)?|"
    r"ocean(?:\s+sounds)?|it|that))?(?:\s+please)?[.!?]*$",
    re.IGNORECASE,
)
_SOUND_RESUME_RE = re.compile(r"^(?:please\s+)?(?:resume|unpause|continue|keep\s+playing)(?:\s+(?:the\s+)?(?:music|radio|sounds?))?[.!?]*$",
                              re.IGNORECASE)
_SOUND_VOLUME_RE = re.compile(
    r"^(?:please\s+)?(?:(?:turn|crank)\s+(?:it|this|that|the\s+(?:music|radio|sound|volume))\s+(?P<dir>up|down)|"
    r"(?:make\s+(?:it|the\s+music)|music)\s+(?P<dir2>louder|quieter|softer)|(?:volume|music)\s+(?P<dir3>up|down)|"
    r"(?P<dir4>louder|quieter|softer)|"
    r"(?:(?:set|turn)\s+(?:the\s+)?(?:music|radio|volume|it)\s+(?:volume\s+)?(?:to|at)|(?:music\s+)?volume(?:\s+to|\s+at)?)\s+"
    r"(?P<level>\d{1,3}|half)(?:\s*(?:%|percent))?)(?:\s+please)?[.!?]*$",
    re.IGNORECASE,
)
_SNOOZE_RE = re.compile(
    r"^(?:please\s+)?(?:snooze(?:\s+(?:it|that|the\s+alarm|alarm))?(?:\s+for\s+(?P<dur>[a-z0-9 ]+?))?|"
    r"(?P<more>\d+|a\s+few|five|ten|two|three|fifteen)\s+more\s+minutes?)(?:\s+please)?[.!?]*$",
    re.IGNORECASE,
)
_ALARM_OFF_RE = re.compile(
    r"^(?:i'?m\s+(?:up|awake)(?:\s+now)?|(?:stop|turn\s+off|dismiss|silence|kill)\s+(?:the\s+|that\s+)?alarm|"
    r"alarm\s+off|okay\s+i'?m\s+up)[.!?]*$",
    re.IGNORECASE,
)
_SOUND_STATUS_RE = re.compile(r"^what(?:'s|\s+is)\s+(?:playing|this\s+(?:song|music|station)|(?:this\s+)?station)(?:\s+(?:now|right\s+now))?[?!.]*$",
                              re.IGNORECASE)


def parse_duration_seconds(text: str) -> float | None:
    """Parse spoken durations like '5 minutes', '1 hour 15 minutes', '30 sec', 'a minute'."""
    total = 0.0
    matched = False
    for m in _DURATION_PART_RE.finditer(text):
        raw_num = m.group("num").lower()
        val = float(_WORD_NUMBERS[raw_num]) if raw_num in _WORD_NUMBERS else float(raw_num)
        unit = m.group("unit").lower()
        if unit.startswith("h"):
            total += val * 3600.0
        elif unit.startswith("m"):
            total += val * 60.0
        else:
            total += val
        matched = True
    return total if matched and total > 0 else None


@dataclass
class FastPathResult:
    handled: bool
    intent: str
    reply: str
    emotion: str = "happy"
    data: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0


class FastPathRouter:
    """Deterministic sub-300ms intent router running ahead of the LLM."""

    def __init__(
        self,
        ha: HomeAssistantClient,
        timers: TimerManager,
        tasks: TaskTracker,
        weather: WeatherClient | None = None,
        reminders: ReminderManager | None = None,
        calendar: CalendarClient | None = None,
        memory: Any | None = None,
        announce_fn: Callable[[str, str], str] | None = None,
        sound: Callable[[dict, str], dict] | None = None,
        news: NewsClient | None = None,
        speaker_role: Callable[[], str] | None = None,
        unlock_by_voice: str = "never",
        lock_pin: str = "",
        ha_calendar: str = "",
        routines: Callable[[], dict] | None = None,
        human: Callable[[], str] | None = None,
    ) -> None:
        self.ha = ha
        self.timers = timers
        self.tasks = tasks
        self.weather = weather
        self.reminders = reminders
        self.calendar = calendar
        self.memory = memory
        self.announce_fn = announce_fn
        self.sound = sound   # sound(command, room_id) -> result: plays music and sleep sounds (main.py)
        self.news = news
        self.speaker_role = speaker_role or (lambda: "unknown")   # "household", "guest" or "unknown": who's talking
        self.unlock_by_voice = unlock_by_voice                     # "never", "pin" or "household"
        self.lock_pin = "".join(ch for ch in str(lock_pin or "") if ch.isdigit())
        self.ha_calendar = ha_calendar                             # a Home Assistant calendar to add events to
        self.routines = routines                                   # () -> the routines (brain/routines.py load)
        self.human = human or (lambda: "your human")
        self._local = threading.local()                            # (a routine's steps don't start routines)

    def try_handle(self, utterance: str, *, room_id: str = "default") -> FastPathResult | None:
        """Attempt deterministic handling. Returns FastPathResult or None for LLM fallback."""
        t0 = time.perf_counter()
        text = " ".join((utterance or "").strip().split())
        if not text:
            return None
        if _COMPOUND_RE.search(text):
            return None

        res = (
            self._try_routine(text, room_id)
            or self._try_timer(text, room_id)
            or self._try_reminder(text, room_id)
            or self._try_sound(text, room_id)
            or self._try_weather_or_time(text)
            or self._try_calendar(text, room_id)
            or self._try_news(text, room_id)
            or self._try_lock(text)
            or self._try_convert(text)
            or self._try_light(text, room_id)
            or self._try_ha_extras(text, room_id)
            or self._try_climate(text, room_id)
            or self._try_announce(text, room_id)
            or self._try_memory(text, room_id)
            or self._try_tasks(text, room_id)
        )
        if res is not None:
            res.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return res

    # ── Routines ──────────────────────────────────────────────────────────────

    _GREETING = {"good morning": "Good morning.", "good night": "Good night.", "leaving": "See you later.",
                 "home": "Welcome home."}

    def _try_routine(self, text: str, room_id: str) -> FastPathResult | None:
        if self.routines is None or getattr(self._local, "busy", False):
            return None
        from . import routines as routine_book

        book = self.routines()
        name = routine_book.match(text, book)
        if name is None:
            return None
        r = book[name]
        done, failed = [], []
        self._local.busy = True
        try:
            for step in r.get("steps") or []:
                res = self.try_handle(str(step), room_id=room_id)
                if res is None:
                    failed.append(str(step))
                elif res.emotion in ("confused", "sad"):
                    failed.append(str(step))
                else:
                    done.append(res.reply.rstrip("."))
        finally:
            self._local.busy = False
        facts = self._brief(r.get("brief") or [])
        if r.get("news") and self.news is not None:
            heads = self.news.headlines()
            if heads.get("ok"):
                facts.append(news_spoken(heads))
        plain = " ".join([self._GREETING.get(name, "Done.")] + facts + [d + "." for d in done])
        data = {"routine": name, "done": done, "failed": failed, "facts": facts, "sleep": bool(r.get("sleep")),
                "prompt": routine_book.prompt(name, self.human(), text, done, facts)}
        return FastPathResult(True, "routine", plain, "sleepy" if r.get("sleep") else "happy", data)

    def _brief(self, items: list[str]) -> list[str]:
        """The facts a routine gives: weather, calendar, reminders (today's), tomorrow (first alarm and event)."""
        facts: list[str] = []
        now = datetime.datetime.now()
        end_of_today = datetime.datetime.combine(now.date(), datetime.time(23, 59, 59)).timestamp()
        for item in items:
            try:
                if item == "weather" and self.weather is not None:
                    w = self.weather.get_weather()
                    if w.get("ok"):
                        facts.append(w["summary"])
                elif item == "calendar" and self.calendar is not None and self.calendar.configured:
                    facts.append(self.calendar.format_today())
                elif item == "reminders" and self.reminders is not None:
                    due = [r for r in self.reminders.list_pending()
                           if r["fire_at"] <= end_of_today and r["kind"] == "reminder"]
                    if due:
                        facts.append("Reminders today: " + ", ".join(f"{r['title']} at {r['fire_time_str']}"
                                                                     for r in due[:4]) + ".")
                elif item == "tomorrow":
                    tomorrow = now.date() + datetime.timedelta(days=1)
                    if self.reminders is not None:
                        alarms = [r for r in self.reminders.list_pending() if r["kind"] == "alarm"
                                  and datetime.datetime.fromtimestamp(r["fire_at"]).date() <= tomorrow]
                        if alarms:
                            facts.append(f"Alarm set for {alarms[0]['fire_time_str']}.")
                    if self.calendar is not None and self.calendar.configured:
                        first = self.calendar.events_for_day(tomorrow)
                        if first:
                            e = first[0]
                            facts.append(f"First thing tomorrow: {e['summary']}"
                                         + (f" at {e['time_str']}." if not e["all_day"] else "."))
                    if self.weather is not None:
                        f = self.weather.forecast("tomorrow")
                        if f.get("ok"):
                            facts.append(f["summary"])
            except Exception as e:   # a brief with a gap beats no routine
                print(f"  (routine brief: {item} failed: {e})")
        return facts

    # ── Music & sleep sounds ──────────────────────────────────────────────────

    def _try_sound(self, text: str, room_id: str) -> FastPathResult | None:
        if self.sound is None:
            return None
        from . import sound as sound_names   # (no import cycle: sound.py doesn't import this)

        m = _PLAY_RE.match(text)
        if m:
            what, seconds = m.group("what").strip(), None
            night = re.search(r"\s+(?:all\s+night(?:\s+long)?|until\s+morning)$", what, re.IGNORECASE)
            if night:
                what, seconds = what[: night.start()], 9 * 3600.0
            else:
                cut = re.search(r"\s+for\s+(?P<dur>[a-z0-9 .-]+)$", what, re.IGNORECASE)
                if cut and parse_duration_seconds(cut.group("dur")):
                    what, seconds = what[: cut.start()], parse_duration_seconds(cut.group("dur"))
            found = sound_names.resolve(what, self.stations())
            if found is None:
                return None   # a song, a game, "play it cool": not for us
            kind, name = found
            res = self.sound({"action": "play", "kind": kind, "name": name, "seconds": seconds}, room_id)
            if not res.get("ok"):
                why = {"no_speaker": "There's no speaker I can play that on right now.",
                       "no_ffmpeg": "To play the radio through the robot I need ffmpeg installed on the computer."}
                return FastPathResult(True, "sound_play", why.get(res.get("error"), "I couldn't start that."), "sad", res)
            mins = (res.get("seconds") or 0) / 60
            length = (f" for {format_duration(res['seconds'])}" if 0 < mins < 8 * 60 else
                      (" all night" if mins else ""))
            where = f" on the {res['where']}" if res.get("where") and res["where"] != "robot" else ""
            what_now = f"{res['title'].lower()} sounds" if kind == "sleep" else res["title"]
            return FastPathResult(True, "sound_play", f"Playing {what_now}{where}{length}.", "happy", res)

        snooze, off = _SNOOZE_RE.match(text), _ALARM_OFF_RE.match(text)
        if not (snooze or off or _SOUND_STOP_RE.match(text) or _SOUND_RESUME_RE.match(text)
                or _SOUND_VOLUME_RE.match(text) or _SOUND_STATUS_RE.match(text)):
            return None
        playing = self.sound({"action": "status"}, room_id)
        ringing = playing.get("ok") and playing.get("kind") == "alarm"

        if snooze:
            if not ringing:
                return FastPathResult(True, "alarm_snooze", "No alarm is ringing.", "neutral", playing)
            raw = snooze.group("dur") or (f"{snooze.group('more')} minutes" if snooze.group("more") else "")
            raw = raw.replace("a few", "five")
            seconds = parse_duration_seconds(raw) if raw else None
            res = self.sound({"action": "snooze", "seconds": seconds or 9 * 60}, room_id)
            return FastPathResult(True, "alarm_snooze", f"Snoozed until {res.get('until_str', 'later')}.", "sleepy", res)
        if ringing and (off or _SOUND_STOP_RE.match(text)):
            res = self.sound({"action": "stop"}, room_id)
            nxt = f" Next one {res['next_str']}." if res.get("next_str") else ""
            return FastPathResult(True, "alarm_off", "Alarm off." + nxt, "happy", res)
        if off:
            return FastPathResult(True, "alarm_off", "No alarm is ringing.", "neutral", playing)

        m_stop = _SOUND_STOP_RE.match(text)
        if m_stop:
            what = (m_stop.group("what") or "").lower()
            if not playing.get("ok") and what in ("", "it", "that"):
                return None   # a bare "stop" with nothing playing: someone else's business (a timer, his talking)
            res = self.sound({"action": "stop"}, room_id)
            if not res.get("ok"):
                return FastPathResult(True, "sound_stop", "Nothing's playing.", "neutral", res)
            return FastPathResult(True, "sound_stop", "Stopped.", "neutral", {**res, "title": playing.get("title", "")})

        if _SOUND_RESUME_RE.match(text):
            res = self.sound({"action": "resume"}, room_id)
            if not res.get("ok"):
                return None if not re.search(r"music|radio|sound", text, re.IGNORECASE) else \
                    FastPathResult(True, "sound_resume", "There's nothing to pick back up.", "neutral", res)
            return FastPathResult(True, "sound_resume", f"Back to {res.get('title', 'the music')}.", "happy", res)

        m_vol = _SOUND_VOLUME_RE.match(text)
        if m_vol:
            if not playing.get("ok"):
                return None
            level = m_vol.group("level")
            if level:
                to = 0.5 if level.lower() == "half" else min(100, int(level)) / 100
                res = self.sound({"action": "volume", "level": to}, room_id)
                pct = round(res.get("volume", 0) * 100)
                return FastPathResult(True, "sound_volume", f"Music at {pct} percent.", "neutral", res)
            way = next(g for g in (m_vol.group("dir"), m_vol.group("dir2"), m_vol.group("dir3"), m_vol.group("dir4")) if g)
            up = way.lower() in ("up", "louder")
            res = self.sound({"action": "volume", "delta": 0.15 if up else -0.15}, room_id)
            pct = round(res.get("volume", 0) * 100)
            return FastPathResult(True, "sound_volume", f"Music {'up' if up else 'down'} to {pct} percent.", "neutral", res)

        if _SOUND_STATUS_RE.match(text):
            if not playing.get("ok"):
                return FastPathResult(True, "sound_status", "Nothing's playing right now.", "neutral", playing)
            if playing.get("kind") == "sleep":
                return FastPathResult(True, "sound_status", f"{playing['title']} sounds.", "neutral", playing)
            return FastPathResult(True, "sound_status", f"That's {playing['title']}, from SomaFM radio."
                                  if "somafm" in str(playing.get("url", "")) else f"That's {playing['title']}.",
                                  "neutral", playing)
        return None

    def stations(self) -> dict:
        from . import sound as sound_names
        return sound_names.STATIONS

    # ── Conversions & Math ────────────────────────────────────────────────────

    def _try_convert(self, text: str) -> FastPathResult | None:
        conv = try_convert_or_math(text)
        if conv is None:
            return None
        return FastPathResult(True, "convert", conv["reply"], "neutral", conv)

    # ── Alarms & Clock-Time Reminders ─────────────────────────────────────────

    def _try_reminder(self, text: str, room_id: str) -> FastPathResult | None:
        if self.reminders is None:
            return None

        m_cancel = _REMINDER_CANCEL_RE.match(text)
        if m_cancel:
            q = (m_cancel.group("query") or "").strip()
            if q.lower() in ("all", "my", "the"):
                q = ""
            removed = self.reminders.cancel_reminder(q)
            if not removed:
                return FastPathResult(True, "reminder_cancel", "There's no pending alarm or reminder to cancel.", "neutral", {"cancelled": []})
            reply = f"Cancelled {removed[0]['title']}." if len(removed) == 1 else f"Cancelled {len(removed)} reminders."
            return FastPathResult(True, "reminder_cancel", reply, "neutral", {"cancelled": [r["id"] for r in removed]})

        m_alarm = _ALARM_RE.match(text)
        if m_alarm:
            when = (m_alarm.group("when") or m_alarm.group("when2") or "").strip()
            fire_at = self._when(when)
            if fire_at is None:
                return None
            rec = self.reminders.add_reminder("Alarm", fire_at, kind="alarm", room_id=room_id, repeat=parse_repeat(when))
            return FastPathResult(True, "reminder_add", f"Alarm set for {rec['when_str']}.", "happy", {"reminder": rec})

        m_rem = _REMINDER_AT_RE.match(text)
        if m_rem:
            body = m_rem.group("body")
            fire_at = self._when(body)
            if fire_at is None:
                return None
            repeat = parse_repeat(body)
            body = REPEAT_WORDS_RE.sub("", body)
            body = re.sub(r"\bon\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", "", body, flags=re.I)
            # Strip the time expression to isolate the reminder title
            title = re.sub(
                r"\b(?:tomorrow\s+)?(?:at\s+\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?|"
                r"at\s+(?:noon|midnight)|in\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|hr|minutes?|mins?|min|seconds?|secs?|sec))\b",
                "",
                body,
                flags=re.IGNORECASE,
            )
            title = re.sub(r"^(?:to\s+)+", "", " ".join(title.split()).strip(), flags=re.IGNORECASE).strip() or "Reminder"
            rec = self.reminders.add_reminder(title, fire_at, kind="reminder", room_id=room_id, repeat=repeat)
            w = rec["when_str"]
            at = f"at {w}" if w[0].isdigit() else (w if w.startswith("tomorrow") else f"on {w}")
            return FastPathResult(
                True,
                "reminder_add",
                f"Got it. I'll remind you to {rec['title']} {at}.",
                "happy",
                {"reminder": rec},
            )
        return None

    @staticmethod
    def _when(text: str) -> float | None:
        return parse_when(text)

    # ── Calendar ──────────────────────────────────────────────────────────────

    def _try_calendar(self, text: str, room_id: str = "default") -> FastPathResult | None:
        if self.calendar is None:
            return None
        m_day = _CALENDAR_DAY_RE.match(text)
        if m_day:
            said = m_day.group("day").lower()
            when = parse_event_when(said)
            if when is None:
                return None
            label = "tomorrow" if said == "tomorrow" else "on " + when[0].strftime("%A")
            return FastPathResult(True, "calendar", self.calendar.day_summary(when[0].date(), label), "neutral", {})
        m_add = _CALENDAR_ADD_RE.match(text)
        if m_add:
            body = " ".join(x for x in (m_add.group("body"), m_add.group("rest"), m_add.group("body2")) if x)
            when = parse_event_when(body)
            if when is None:
                if m_add.group("body2"):
                    return None   # "schedule a call" with no day or time: let the model ask
                return FastPathResult(True, "calendar_add", "When is it? Say the day, and the time if it has one.",
                                      "curious", {})
            start, all_day, title = when
            title = re.sub(r"^(?:(?:an?|the|my|for|called)\s+)+|\s+(?:on|at|for|from)$", "", title.strip(), flags=re.I)
            title = title.strip(" ,.") or "Event"
            if self.ha_calendar and self.ha.configured:
                end = start + (datetime.timedelta(days=1) if all_day else datetime.timedelta(hours=1))
                res = self.ha.create_calendar_event(self.ha_calendar, title, start, end, all_day)
                if not res.get("ok"):
                    return FastPathResult(True, "calendar_add", "Home Assistant didn't take the event.", "confused", {"ha": res})
                res = {"ok": True, "summary": title, "when_str": describe_when(start, all_day), "ha": res}
            else:
                res = self.calendar.add_event(title, start, all_day=all_day)
                if not res.get("ok"):
                    return FastPathResult(True, "calendar_add", res.get("error", "I couldn't add that."), "confused", res)
            return FastPathResult(True, "calendar_add", f"Added {title} to your calendar, {res['when_str']}.", "happy", res)
        if _CALENDAR_TODAY_RE.match(text):
            return FastPathResult(True, "calendar", self.calendar.format_today(), "neutral", {"events": self.calendar.snapshot()})
        if _CALENDAR_NEXT_RE.match(text):
            if not self.calendar.configured:
                return FastPathResult(True, "calendar", self.calendar.format_today(), "neutral", {})
            ev = self.calendar.next_event()
            if ev is None:
                return FastPathResult(True, "calendar", "You have no upcoming events on your calendar.", "happy", {})
            loc = f" at {ev['location']}" if ev.get("location") else ""
            return FastPathResult(True, "calendar", f"Next up is {ev['summary']} at {ev['time_str']}{loc}.", "neutral", {"next": ev["summary"]})
        return None

    # ── News ─────────────────────────────────────────────────────────────────

    def _try_news(self, text: str, room_id: str) -> FastPathResult | None:
        if self.news is None:
            return None
        if _NEWS_PLAY_RE.match(text):
            if self.sound is None:
                return None
            got = self.news.bulletin()
            if not got.get("ok"):
                return FastPathResult(True, "news", got["error"], "confused", got)
            res = self.sound({"action": "play", "kind": "radio", "name": "npr news now", "url": got["url"],
                              "label": "NPR News Now"}, room_id)
            if not res.get("ok"):
                why = {"no_speaker": "There's no speaker I can play that on right now.",
                       "no_ffmpeg": "To play the news through the robot I need ffmpeg installed on the computer."}
                return FastPathResult(True, "news", why.get(res.get("error"), "I couldn't play the news."), "sad", res)
            return FastPathResult(True, "news_play", "Here's the latest from NPR News.", "neutral", res)
        m = _NEWS_RE.match(text)
        if not m:
            return None
        said = (m.group("topic") or m.group("topic2") or "").lower()
        if said in ("the", "latest", "today's", "todays", "your", "my"):
            said = ""
        topic = self.news.topic(said)
        if topic is None:
            return None   # "what's the Mars news": the model can search for that
        res = self.news.headlines(topic)
        if not res.get("ok"):
            return FastPathResult(True, "news", res["error"], "confused", res)
        return FastPathResult(True, "news", news_spoken(res), "neutral", res)

    # ── Locks ────────────────────────────────────────────────────────────────

    def _try_lock(self, text: str) -> FastPathResult | None:
        m = _LOCK_RE.match(text)
        if not m:
            return None
        lock = bool(m.group("up")) or m.group("act").lower() == "lock"
        target = "all" if m.group("up") else m.group("target").strip()
        if not lock and not re.search(r"door|lock|gate|garage|all|every", target, re.I):
            return None   # "unlock my phone", "unlock the achievement": not the house
        if lock and not m.group("up") and not re.search(r"door|lock|gate|garage|all|every|house|up", target, re.I):
            return None   # "lock in", "lock the screen"
        if not lock:
            allowed, why = self._may_unlock(m.group("pin") or "")
            if not allowed:
                return FastPathResult(True, "unlock_refused", why, "neutral", {"target": target})
        res = self.ha.control_lock(target, lock)
        name = "all the doors" if res.get("entity_id") == "all" else re.sub(r"^(?:the|my)\s+", "", target, flags=re.I)
        if res.get("ok"):
            return FastPathResult(True, "lock" if lock else "unlock", f"{'Locked' if lock else 'Unlocked'} {name}.",
                                  "happy" if lock else "neutral", {"ha": res, "target": name})
        if not self.ha.configured:
            return FastPathResult(True, "lock", "Home Assistant isn't set up, so I can't reach the locks.", "sad", {"ha": res})
        return FastPathResult(True, "lock", f"Home Assistant didn't answer when I tried {name}.", "confused", {"ha": res})

    def _may_unlock(self, pin: str) -> tuple[bool, str]:
        """Unlocking by voice opens the house to anyone in earshot: off unless set (config.UNLOCK_BY_VOICE)."""
        mode = self.unlock_by_voice
        if mode == "pin":
            said = "".join(ch for ch in pin if ch.isdigit())
            if not self.lock_pin:
                return False, "Unlocking needs a code, and none is set. Set LOCK_PIN in server/.env."
            if not said:
                return False, "What's the code? Say unlock, the door, then the code."
            if said != self.lock_pin:
                return False, "That's not the code."
            return True, ""
        if mode == "household":
            if self.speaker_role() == "household":
                return True, ""
            return False, "I only unlock doors for voices I know. Use your phone for that one."
        return False, "I don't unlock doors by voice. Anyone could ask. Use your phone for that one."

    # ── Quick Memory Capture ──────────────────────────────────────────────────

    def _try_memory(self, text: str, room_id: str) -> FastPathResult | None:
        if self.memory is None:
            return None
        m = _REMEMBER_RE.match(text)
        if not m:
            return None
        fact = m.group("fact").strip()
        if not fact or fact.lower().startswith("to "):
            return None  # "remember to ..." is better as a task/reminder
        saved = self.memory.remember_fact(fact, room_id=room_id, importance=0.8)
        return FastPathResult(True, "memory_save", f"Locked in. I'll remember that {fact}.", "happy", {"memory": saved})

    # ── Home Assistant Scenes, Switches & Sensor Checks ───────────────────────

    def _try_ha_extras(self, text: str, room_id: str) -> FastPathResult | None:
        m_scene = _HA_SCENE_RE.match(text)
        if m_scene:
            scene = m_scene.group("scene").strip()
            res = self.ha.activate_scene(scene)
            if res.get("ok"):
                return FastPathResult(True, "ha_scene", f"{scene.capitalize()} mode activated.", "excited", {"ha": res})
            return FastPathResult(True, "ha_scene", f"Home Assistant isn't set up to run {scene} mode yet.", "confused", {"ha": res})

        m_sw = _HA_SWITCH_RE.match(text)
        if m_sw:
            on = m_sw.group("state").lower() == "on"
            target = m_sw.group("target").strip()
            res = self.ha.control_switch(target, on, default_area=room_id)
            word = "on" if on else "off"
            if res.get("ok"):
                return FastPathResult(True, "ha_switch", f"Turned {target} {word}.", "happy", {"ha": res})
            return FastPathResult(True, "ha_switch", f"Home Assistant didn't answer when I tried switching {target} {word}.", "confused", {"ha": res})

        m_chk = _HA_CHECK_RE.match(text)
        if m_chk:
            target = m_chk.group("target").strip()
            res = self.ha.check_state(target)
            if res.get("ok"):
                return FastPathResult(True, "ha_check", res["summary"], "neutral", {"ha": res})
            return FastPathResult(True, "ha_check", f"Home Assistant isn't configured to check {target}.", "confused", {"ha": res})
        return None

    # ── Intercom / Room Broadcast ─────────────────────────────────────────────

    def _try_announce(self, text: str, room_id: str) -> FastPathResult | None:
        m = _ANNOUNCE_RE.match(text)
        if not m:
            return None
        target = (m.group("room") or m.group("room2") or "all").strip().lower().replace(" ", "_")
        if target in ("everyone", "all_rooms", "the_house", "house"):
            target = "all"
        msg = (m.group("msg") or m.group("msg2") or "").strip()
        if not msg:
            return None
        if self.announce_fn is not None:
            self.announce_fn(target, msg)
        where = "every room" if target == "all" else f"the {target.replace('_', ' ')}"
        return FastPathResult(True, "announce", f"Broadcast to {where}: {msg}", "happy", {"target_room": target, "message": msg})

    # ── Weather & Time/Date ───────────────────────────────────────────────────

    def _try_weather_or_time(self, text: str) -> FastPathResult | None:
        if _TIME_RE.match(text):
            now = datetime.datetime.now()
            pretty = now.strftime("%I:%M %p").lstrip("0")
            return FastPathResult(True, "time_now", f"It's {pretty}.", "neutral", {"time": pretty})

        if _DATE_RE.match(text):
            now = datetime.datetime.now()
            pretty = now.strftime("%A, %B %d").replace(" 0", " ")
            return FastPathResult(True, "date_now", f"Today is {pretty}.", "neutral", {"date": pretty})

        m_f = _FORECAST_RE.match(text)
        if m_f and self.weather is not None:
            when = (m_f.group("when") or m_f.group("when2") or "").lower().replace("this ", "").replace("the ", "")
            when = when.replace("tomorrow's", "tomorrow").strip()
            res = self.weather.forecast(when, (m_f.group("city") or "").strip())
            if res.get("ok"):
                rainy = any(d.get("precip_pct", 0) >= 50 for d in res.get("days", []))
                return FastPathResult(True, "weather", res["summary"], "neutral" if rainy else "happy", res)
            return FastPathResult(True, "weather", str(res.get("error") or "I couldn't get the forecast."), "confused", res)

        m = _WEATHER_RE.match(text)
        if m and self.weather is not None:
            city = (m.group("city") or "").strip().rstrip("?!.")
            res = self.weather.get_weather(city)
            if res.get("ok"):
                emo = "happy" if res.get("icon") == "sun" else "neutral"
                return FastPathResult(True, "weather", res["summary"], emo, res)
            return FastPathResult(
                True,
                "weather",
                str(res.get("error") or "I couldn't reach the weather service right now."),
                "confused",
                res,
            )
        return None

    # ── Lights ────────────────────────────────────────────────────────────────

    def _try_light(self, text: str, room_id: str) -> FastPathResult | None:
        m_dim = _LIGHT_DIM_RE.match(text)
        if m_dim:
            target = m_dim.group("target").strip()
            pct = max(1, min(100, int(m_dim.group("pct"))))
            ha_res = self.ha.control_light(target, True, brightness_pct=pct, default_area=room_id)
            label = self._pretty_light_target(target, room_id)
            if ha_res.get("ok"):
                reply = f"Done. {label} set to {pct} percent."
                emo = "happy"
            else:
                reply = f"I tried setting {label.lower()} to {pct} percent, but Home Assistant didn't answer."
                emo = "confused"
            return FastPathResult(True, "light_dim", reply, emo, {"ha": ha_res, "target": target, "brightness_pct": pct})

        m = _LIGHT_ON_OFF_RE.match(text)
        if not m:
            return None
        target = (m.group("target") or m.group("target2") or m.group("target3") or "").strip()
        state = (m.group("state") or m.group("state2") or m.group("state3") or "").lower()
        if not _LIGHT_KEYWORD_RE.search(target):
            return None
        on = state == "on"
        ha_res = self.ha.control_light(target, on, default_area=room_id)
        label = self._pretty_light_target(target, room_id)
        word = "on" if on else "off"
        if ha_res.get("ok"):
            reply = f"{label} {'are' if label.lower().endswith('s') else 'is'} {word}."
            emo = "happy"
        elif not self.ha.configured:
            reply = f"Home Assistant isn't set up yet, so I can't switch {label.lower()} {word}."
            emo = "sad"
        else:
            reply = f"Home Assistant didn't respond when I tried turning {label.lower()} {word}."
            emo = "confused"
        return FastPathResult(True, f"light_{word}", reply, emo, {"ha": ha_res, "target": target, "on": on})

    @staticmethod
    def _pretty_light_target(target: str, room_id: str) -> str:
        clean = re.sub(r"^(?:the|my)\s+", "", target.strip(), flags=re.IGNORECASE)
        if clean.lower() in ("light", "lights"):
            return f"{room_id.replace('_', ' ').title()} lights"
        return clean[0].upper() + clean[1:]

    # ── Climate ───────────────────────────────────────────────────────────────

    def _try_climate(self, text: str, room_id: str) -> FastPathResult | None:
        m = _CLIMATE_TEMP_RE.match(text)
        if m:
            target = (m.group("target") or "").strip()
            temp = float(m.group("temp"))
            ha_res = self.ha.set_climate(target, temperature=temp, default_area=room_id)
            where = f"{target} " if target else ""
            if ha_res.get("ok"):
                reply = f"Got it. {where.capitalize()}thermostat set to {temp:g} degrees."
                emo = "happy"
            elif not self.ha.configured:
                reply = "Home Assistant isn't configured yet, so I can't adjust the thermostat."
                emo = "sad"
            else:
                reply = "Home Assistant didn't accept the temperature change."
                emo = "confused"
            return FastPathResult(True, "climate_temp", reply, emo, {"ha": ha_res, "temperature": temp, "target": target})

        m2 = _CLIMATE_MODE_RE.match(text)
        if m2:
            if m2.group("state"):
                state = m2.group("state").lower()
                kind = m2.group("kind").lower()
                target = (m2.group("target") or "").strip()
                mode = "off" if state == "off" else ("cool" if "ac" in kind or "air" in kind else "heat")
            else:
                target = (m2.group("target2") or "").strip()
                mode = m2.group("mode").lower()
            ha_res = self.ha.set_climate(target, hvac_mode=mode, default_area=room_id)
            if ha_res.get("ok"):
                reply = f"Climate set to {mode}."
                emo = "happy"
            elif not self.ha.configured:
                reply = "Home Assistant isn't configured yet, so I can't change the climate mode."
                emo = "sad"
            else:
                reply = f"Home Assistant didn't respond to setting climate to {mode}."
                emo = "confused"
            return FastPathResult(True, "climate_mode", reply, emo, {"ha": ha_res, "hvac_mode": mode, "target": target})
        return None

    # ── Timers ────────────────────────────────────────────────────────────────

    def _try_timer(self, text: str, room_id: str) -> FastPathResult | None:
        m_start = _TIMER_START_RE.match(text)
        if m_start:
            body = m_start.group("body")
            dur = parse_duration_seconds(body)
            if dur is None:
                return None
            # Extract optional label after "called/named/for <label>" (excluding duration text)
            stripped = _DURATION_PART_RE.sub("", body)
            lbl_match = re.search(r"\b(?:called|named|for)\s+(?:the\s+)?([a-z0-9 ]{2,40})", stripped, re.IGNORECASE)
            label = lbl_match.group(1).strip() if lbl_match else ""
            # "for 12 minutes for pasta": the duration's "for" is left behind once the duration is taken out
            label = re.sub(r"^(?:(?:for|called|named|the)\s+)+|(?:\s+(?:for|of))+$", "", label, flags=re.IGNORECASE).strip()
            if label.lower() in ("a", "an", "the", "timer", "me"):
                label = ""
            rec = self.timers.start_timer(dur, label=label, room_id=room_id)
            pretty = format_duration(dur)
            reply = f"Timer set for {pretty}" + (f" for {label}." if label else ".")
            return FastPathResult(True, "timer_start", reply, "happy", {"timer": rec.to_dict()})

        m_cancel = _TIMER_CANCEL_RE.match(text)
        if m_cancel:
            label = (m_cancel.group("label") or "").strip()
            if label.lower() in ("all", "my", "the"):
                label = ""
            removed = self.timers.cancel_timer(label=label or None)
            if not removed:
                return FastPathResult(True, "timer_cancel", "There's no active timer to cancel.", "neutral", {"cancelled": []})
            reply = f"Cancelled {removed[0].label}." if len(removed) == 1 else f"Cancelled {len(removed)} timers."
            return FastPathResult(True, "timer_cancel", reply, "neutral", {"cancelled": [t.timer_id for t in removed]})

        if _TIMER_STATUS_RE.match(text):
            active = self.timers.active_timers()
            if not active:
                return FastPathResult(True, "timer_status", "No timers running right now.", "neutral", {"timers": []})
            top = active[0]
            reply = f"{format_duration(top.remaining_s())} left on your {top.label}."
            return FastPathResult(True, "timer_status", reply, "neutral", {"timers": [t.to_dict() for t in active]})
        return None

    # ── Quick list / task capture ─────────────────────────────────────────────

    def _try_tasks(self, text: str, room_id: str) -> FastPathResult | None:
        m_add = _TASK_ADD_RE.match(text)
        if m_add:
            item = (m_add.group("item") or m_add.group("item2") or "").strip()
            raw_list = (m_add.group("list") or "tasks").strip().lower()
            if raw_list in ("shopping", "grocery", "groceries"):
                list_name = "shopping"
            elif raw_list in ("todo", "to-do", "to do", "task", "tasks", "list"):
                list_name = "tasks"
            else:
                list_name = raw_list
            if not item:
                return None
            row = self.tasks.add_task(item, list_name=list_name, room_id=room_id)
            ha_sync = self.ha.add_todo_item(item) if (list_name == "shopping" and self.ha.configured) else None
            reply = f"Added {row['title']} to your {list_name} list."
            return FastPathResult(True, "task_add", reply, "happy", {"task": row, "ha_sync": ha_sync})

        m_done = _TASK_DONE_RE.match(text)
        if m_done:
            item = (m_done.group("item") or m_done.group("item2") or "").strip()
            done = self.tasks.complete_task(item, room_id=room_id)
            if done is None:
                return FastPathResult(True, "task_complete", f"I couldn't find {item} on your open list.", "confused", {"found": False})
            summary = self.tasks.momentum_summary()
            reply = f"Checked off {done['title']}. That's {summary['completed_recent']} done today."
            return FastPathResult(True, "task_complete", reply, "excited", {"task": done, "momentum": summary})

        m_list = _TASK_LIST_RE.match(text)
        if m_list:
            raw_list = m_list.group("list").lower()
            list_name = "shopping" if raw_list in ("shopping", "grocery", "groceries") else "tasks"
            items = self.tasks.list_tasks(list_name=list_name)
            if not items:
                return FastPathResult(True, "task_list", f"Your {list_name} list is clear.", "happy", {"tasks": []})
            names = ", ".join(t["title"] for t in items[:5])
            extra = f" and {len(items) - 5} more" if len(items) > 5 else ""
            reply = f"On your {list_name} list: {names}{extra}."
            return FastPathResult(True, "task_list", reply, "neutral", {"tasks": items})
        return None
