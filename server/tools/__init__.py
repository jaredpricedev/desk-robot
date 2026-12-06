"""Phase 2 Companion Tools: Home Assistant bridge, multi-room timers, and SQLite task tracker."""

from .definitions import TOOL_SCHEMAS, build_tool_actions
from .home_assistant import HomeAssistantClient, normalize_slug
from .tasks import TaskTracker
from .timers import TimerManager, TimerRecord, format_duration
from .weather import WMO_CODES, WeatherClient

__all__ = [
    "HomeAssistantClient",
    "TOOL_SCHEMAS",
    "TaskTracker",
    "TimerManager",
    "TimerRecord",
    "WMO_CODES",
    "WeatherClient",
    "build_tool_actions",
    "format_duration",
    "normalize_slug",
]
