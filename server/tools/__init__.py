"""Phase 2 Companion Tools: Home Assistant bridge, multi-room timers, and SQLite task tracker."""

from .calendar_ics import CalendarClient, parse_ics_events
from .conversions import convert_value, try_convert_or_math
from .definitions import TOOL_SCHEMAS, build_tool_actions
from .home_assistant import HomeAssistantClient, normalize_slug
from .reminders import ReminderManager, parse_clock_time
from .tasks import TaskTracker
from .timers import TimerManager, TimerRecord, format_duration
from .weather import WMO_CODES, WeatherClient
from .web_lookup import WebLookupClient

__all__ = [
    "CalendarClient",
    "HomeAssistantClient",
    "ReminderManager",
    "TOOL_SCHEMAS",
    "TaskTracker",
    "TimerManager",
    "TimerRecord",
    "WMO_CODES",
    "WeatherClient",
    "WebLookupClient",
    "build_tool_actions",
    "convert_value",
    "format_duration",
    "normalize_slug",
    "parse_clock_time",
    "parse_ics_events",
    "try_convert_or_math",
]
