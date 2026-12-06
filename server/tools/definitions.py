"""Shared OpenAI-style tool schemas & handlers exposing HA, timers, and tasks to the LLM."""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from typing import Any

from .calendar_ics import CalendarClient
from .conversions import try_convert_or_math
from .home_assistant import HomeAssistantClient
from .reminders import ReminderManager, parse_repeat, parse_when
from .tasks import TaskTracker
from .timers import TimerManager, format_duration
from .weather import WeatherClient
from .web_lookup import WebLookupClient

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "control_lights",
            "description": "Turn smart home lights on or off, or set brightness percentage, for a room or entity.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Room name, light name, entity_id, or 'all'."},
                    "on": {"type": "boolean", "description": "true to turn on, false to turn off."},
                    "brightness_pct": {
                        "type": "integer",
                        "description": "Optional brightness 1-100 when turning on.",
                    },
                },
                "required": ["target", "on"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_climate",
            "description": "Adjust thermostat temperature or HVAC mode via Home Assistant.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Room or climate entity (optional)."},
                    "temperature": {"type": "number", "description": "Target temperature."},
                    "hvac_mode": {
                        "type": "string",
                        "enum": ["heat", "cool", "auto", "off", "heat_cool"],
                        "description": "Optional HVAC mode.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_timer",
            "description": "Start, check, or cancel household countdown timers (automatically follow active room).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["start", "status", "cancel"]},
                    "duration_seconds": {"type": "number", "description": "Countdown length in seconds (for start)."},
                    "label": {"type": "string", "description": "Optional timer label (e.g. 'pasta')."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_tasks",
            "description": "Add, complete, or list household tasks and shopping list items, and check completion momentum.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "complete", "list", "momentum"]},
                    "title": {"type": "string", "description": "Task or list item text (for add/complete)."},
                    "list_name": {"type": "string", "description": "List name such as 'tasks' or 'shopping'."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get live current weather, temperature, high/low, and rain chance for your local area or any "
                           "named city, or the forecast for up to seven days ahead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "Optional city name (omit for local area)."},
                    "day": {"type": "string", "description": "Omit for now. Else 'tomorrow', a weekday like 'friday', "
                                                              "'weekend' or 'week'."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_time_date",
            "description": "Get the current local time, day of week, and date.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_memory",
            "description": "Save or recall persistent household memories, facts, inside jokes, or open commitments across restarts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["remember", "recall", "add_joke", "add_commitment"]},
                    "content": {"type": "string", "description": "What to remember or search for."},
                },
                "required": ["action", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Look up live information on the web: sports scores, store hours, news, recipes, or current facts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to search for."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_reminders",
            "description": "Create, list, or cancel wall-clock alarms and scheduled reminders (e.g. 'at 4:30 pm', 'tomorrow at 7 am').",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["add", "list", "cancel"]},
                    "title": {"type": "string", "description": "Reminder message or alarm label."},
                    "when": {"type": "string", "description": "Clock time like 'at 4:30 pm', 'tomorrow at 7 am', 'Saturday at 9 am' or 'in 20 minutes'. "
                                   "To repeat, say so here: 'every weekday at 7 am', 'Mondays and Thursdays at 6 pm', "
                                   "'every day at 8'."},
                    "kind": {"type": "string", "enum": ["reminder", "alarm"]},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_calendar",
            "description": "Check today's calendar agenda, next upcoming meeting/event, or next 24h schedule.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["today", "next", "upcoming"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ha_control",
            "description": "Control Home Assistant scenes (movie mode, goodnight), switches/fans/plugs, media players, or check sensor/lock/garage states.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["scene", "switch_on", "switch_off", "media", "check_state"]},
                    "target": {"type": "string", "description": "Scene name, switch/fan/media name, or sensor/lock/garage entity."},
                    "media_command": {"type": "string", "enum": ["play", "pause", "stop", "next", "previous", "mute"]},
                },
                "required": ["action", "target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "announce_room",
            "description": "Intercom broadcast: send a short announcement to another room or all connected rooms.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_room": {"type": "string", "description": "Room name (e.g. 'kitchen', 'office') or 'all'."},
                    "message": {"type": "string", "description": "Short announcement to broadcast."},
                },
                "required": ["target_room", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "convert_units",
            "description": "Perform exact kitchen, workshop, temperature, tip, or arithmetic conversions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "e.g. '1/3 cup to tbsp', '375 F to C', '18% tip on $64'."},
                },
                "required": ["expression"],
            },
        },
    },
]


def build_tool_actions(
    ha: HomeAssistantClient,
    timers: TimerManager,
    tasks: TaskTracker,
    *,
    weather: WeatherClient | None = None,
    memory: Any | None = None,
    web_lookup: WebLookupClient | None = None,
    reminders: ReminderManager | None = None,
    calendar: CalendarClient | None = None,
    announce_fn: Callable[[str, str], str] | None = None,
    user_provider: Callable[[], str] | None = None,
    room_provider: Callable[[], str] | None = None,
) -> dict[str, Callable[[dict[str, Any]], tuple]]:
    """Build RobotBrain-compatible action functions returning `(result_text, None)`."""

    def _room() -> str:
        if room_provider is not None:
            r = room_provider()
            if r:
                return r
        return "default"

    def control_lights(args: dict[str, Any]) -> tuple:
        target = str(args.get("target") or _room())
        on = bool(args.get("on", True))
        brightness = args.get("brightness_pct")
        res = ha.control_light(target, on, brightness_pct=brightness, default_area=_room())
        return (json.dumps(res), None)

    def set_climate(args: dict[str, Any]) -> tuple:
        res = ha.set_climate(
            str(args.get("target") or ""),
            temperature=args.get("temperature"),
            hvac_mode=args.get("hvac_mode"),
            default_area=_room(),
        )
        return (json.dumps(res), None)

    def manage_timer(args: dict[str, Any]) -> tuple:
        action = str(args.get("action") or "status").lower()
        label = str(args.get("label") or "")
        if action == "start":
            dur = float(args.get("duration_seconds") or 0)
            if dur <= 0:
                return ("Specify duration_seconds > 0.", None)
            rec = timers.start_timer(dur, label=label, room_id=_room())
            return (f"Started {rec.label} for {format_duration(rec.duration_s)} in {rec.target_room}.", None)
        if action == "cancel":
            removed = timers.cancel_timer(label=label or None)
            if not removed:
                return ("No matching active timer to cancel.", None)
            return (f"Cancelled {len(removed)} timer(s): {', '.join(t.label for t in removed)}.", None)
        active = timers.active_timers()
        if not active:
            return ("No active timers.", None)
        lines = [f"{t.label}: {format_duration(t.remaining_s())} left (room {t.target_room})" for t in active]
        return ("; ".join(lines), None)

    def manage_tasks(args: dict[str, Any]) -> tuple:
        action = str(args.get("action") or "list").lower()
        title = str(args.get("title") or "").strip()
        list_name = str(args.get("list_name") or "tasks").strip() or "tasks"
        if action == "add":
            if not title:
                return ("Specify a task title to add.", None)
            row = tasks.add_task(title, list_name=list_name, room_id=_room())
            if list_name == "shopping" and ha.configured:
                ha.add_todo_item(title)
            return (f"Added '{row['title']}' to {row['list_name']}.", None)
        if action == "complete":
            if not title:
                return ("Specify which task to complete.", None)
            done = tasks.complete_task(title, room_id=_room())
            if done is None:
                return (f"No open task matching '{title}'.", None)
            summary = tasks.momentum_summary()
            return (f"Completed '{done['title']}'. {summary['completed_recent']} completed in the last 24h.", None)
        if action == "momentum":
            return (json.dumps(tasks.momentum_summary()), None)
        items = tasks.list_tasks(list_name=args.get("list_name"))
        if not items:
            return ("No open tasks.", None)
        return (", ".join(f"[{t['list_name']}] {t['title']}" for t in items), None)

    def get_weather(args: dict[str, Any]) -> tuple:
        if weather is None:
            return ("Weather tool is not configured.", None)
        city = str(args.get("city") or "").strip()
        day = str(args.get("day") or "").strip().lower()
        res = weather.forecast(day, city) if day and day not in ("today", "now") else weather.get_weather(city)
        if res.get("ok"):
            return (res["summary"], None)
        return (str(res.get("error") or "Could not fetch weather."), None)

    def get_time_date(_args: dict[str, Any]) -> tuple:
        now = datetime.datetime.now()
        return (now.strftime("It is %I:%M %p on %A, %B %d, %Y.").replace(" 0", " "), None)

    def manage_memory(args: dict[str, Any]) -> tuple:
        if memory is None:
            return ("Memory store is not configured.", None)
        action = str(args.get("action") or "recall").lower()
        content = str(args.get("content") or "").strip()
        user = user_provider() if user_provider else ""
        if not content:
            return ("Specify what to remember or recall.", None)
        if action in ("remember", "add_joke", "add_commitment"):
            kind = "inside_joke" if action == "add_joke" else "commitment" if action == "add_commitment" else "fact"
            if kind == "fact":
                memory.remember_fact(content, user_name=user, room_id=_room(), importance=0.8)
            else:
                memory.add_memory(kind, content, user_name=user, room_id=_room(), importance=0.8)
            return (f"Saved to memory ({kind}): {content}", None)
        hits = memory.search_memories(content, limit=4)
        if not hits:
            return (f"No saved memories found matching '{content}'.", None)
        return (" | ".join(f"[{m['kind']}] {m['content']}" for m in hits), None)

    def web_search(args: dict[str, Any]) -> tuple:
        if web_lookup is None:
            return ("Web search is not configured.", None)
        res = web_lookup.search(str(args.get("query") or ""))
        return (str(res.get("answer") or res.get("error") or "No web result."), None)

    def manage_reminders(args: dict[str, Any]) -> tuple:
        if reminders is None:
            return ("Reminders are not configured.", None)
        action = str(args.get("action") or "list").lower()
        title = str(args.get("title") or "").strip()
        if action == "add":
            when = str(args.get("when") or "").strip()
            fire_at = parse_when(when)
            if fire_at is None:
                return (f"Couldn't understand reminder time '{when}'. Try 'at 4:30 pm' or 'in 20 minutes'.", None)
            kind = str(args.get("kind") or "reminder")
            rec = reminders.add_reminder(title or kind.title(), fire_at, kind=kind, room_id=_room(),
                                         repeat=parse_repeat(when))
            return (f"Set {rec['kind']} '{rec['title']}' for {rec['when_str']}.", None)
        if action == "cancel":
            removed = reminders.cancel_reminder(title)
            if not removed:
                return ("No matching pending reminder or alarm to cancel.", None)
            return (f"Cancelled {len(removed)} reminder(s).", None)
        items = reminders.list_pending()
        if not items:
            return ("No upcoming alarms or reminders.", None)
        return ("; ".join(f"{r['kind']}: {r['title']}, {r['when_str']}" for r in items[:5]), None)

    def get_calendar(args: dict[str, Any]) -> tuple:
        if calendar is None or not calendar.configured:
            return ("Calendar is not configured (set CALENDAR_ICS_URL in server/.env).", None)
        scope = str(args.get("scope") or "today").lower()
        if scope == "next":
            ev = calendar.next_event()
            if ev is None:
                return ("No upcoming events on your calendar.", None)
            loc = f" at {ev['location']}" if ev.get("location") else ""
            return (f"Next up: {ev['summary']} at {ev['time_str']}{loc}.", None)
        if scope == "upcoming":
            evs = calendar.upcoming_events(hours=24.0, limit=5)
            if not evs:
                return ("Nothing on your calendar in the next 24 hours.", None)
            return ("; ".join(f"{e['summary']} ({e['time_str']})" for e in evs), None)
        return (calendar.format_today(), None)

    def ha_control(args: dict[str, Any]) -> tuple:
        action = str(args.get("action") or "").lower()
        target = str(args.get("target") or "").strip()
        if action == "scene":
            res = ha.activate_scene(target)
        elif action == "switch_on":
            res = ha.control_switch(target, True, default_area=_room())
        elif action == "switch_off":
            res = ha.control_switch(target, False, default_area=_room())
        elif action == "media":
            res = ha.control_media(target, str(args.get("media_command") or "pause"))
        elif action == "check_state":
            res = ha.check_state(target)
            if res.get("ok"):
                return (res["summary"], None)
        else:
            res = {"ok": False, "error": f"Unknown ha_control action '{action}'."}
        return (json.dumps(res), None)

    def announce_room(args: dict[str, Any]) -> tuple:
        target = str(args.get("target_room") or "all").strip().lower()
        msg = str(args.get("message") or "").strip()
        if not msg:
            return ("Say what to announce.", None)
        if announce_fn is not None:
            return (announce_fn(target, msg), None)
        return (f"Announced to {target}: {msg}", None)

    def convert_units(args: dict[str, Any]) -> tuple:
        expr = str(args.get("expression") or "").strip()
        res = try_convert_or_math(expr)
        if res is None:
            return (f"Could not convert '{expr}'.", None)
        return (res["reply"], None)

    return {
        "control_lights": control_lights,
        "set_climate": set_climate,
        "manage_timer": manage_timer,
        "manage_tasks": manage_tasks,
        "get_weather": get_weather,
        "get_time_date": get_time_date,
        "manage_memory": manage_memory,
        "web_search": web_search,
        "manage_reminders": manage_reminders,
        "get_calendar": get_calendar,
        "ha_control": ha_control,
        "announce_room": announce_room,
        "convert_units": convert_units,
    }
