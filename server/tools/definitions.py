"""Shared OpenAI-style tool schemas & handlers exposing HA, timers, and tasks to the LLM."""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from typing import Any

from .home_assistant import HomeAssistantClient
from .tasks import TaskTracker
from .timers import TimerManager, format_duration
from .weather import WeatherClient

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
            "description": "Get live current weather, temperature, high/low, and rain chance for your local area or any named city.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "Optional city name (omit for local area)."},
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
]


def build_tool_actions(
    ha: HomeAssistantClient,
    timers: TimerManager,
    tasks: TaskTracker,
    *,
    weather: WeatherClient | None = None,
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
        res = weather.get_weather(city)
        if res.get("ok"):
            return (res["summary"], None)
        return (str(res.get("error") or "Could not fetch weather."), None)

    def get_time_date(_args: dict[str, Any]) -> tuple:
        now = datetime.datetime.now()
        return (now.strftime("It is %I:%M %p on %A, %B %d, %Y.").replace(" 0", " "), None)

    return {
        "control_lights": control_lights,
        "set_climate": set_climate,
        "manage_timer": manage_timer,
        "manage_tasks": manage_tasks,
        "get_weather": get_weather,
        "get_time_date": get_time_date,
    }
