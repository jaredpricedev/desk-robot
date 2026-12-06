"""Free local weather lookup via Open-Meteo (zero API keys required)."""

from __future__ import annotations

import datetime
import json
import os
import ssl
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

try:
    import certifi
except ModuleNotFoundError:
    certifi = None  # type: ignore

# WMO weather code -> (plain description, matching Rocky eye icon from eye_tricks.ICONS)
WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("clear", "sun"),
    1: ("mostly clear", "sun"),
    2: ("partly cloudy", "cloud"),
    3: ("overcast", "cloud"),
    45: ("foggy", "cloud"),
    48: ("foggy", "cloud"),
    51: ("light drizzle", "drop"),
    53: ("drizzle", "drop"),
    55: ("heavy drizzle", "drop"),
    56: ("freezing drizzle", "drop"),
    57: ("freezing drizzle", "drop"),
    61: ("light rain", "drop"),
    63: ("rainy", "drop"),
    65: ("heavy rain", "drop"),
    66: ("freezing rain", "drop"),
    67: ("freezing rain", "drop"),
    71: ("light snow", "cloud"),
    73: ("snowing", "cloud"),
    75: ("heavy snow", "cloud"),
    77: ("snow grains", "cloud"),
    80: ("rain showers", "drop"),
    81: ("rain showers", "drop"),
    82: ("heavy showers", "drop"),
    85: ("snow showers", "cloud"),
    86: ("heavy snow showers", "cloud"),
    95: ("thunderstorms", "bolt"),
    96: ("thunderstorms with hail", "bolt"),
    99: ("severe thunderstorms", "bolt"),
}


HttpGet = Callable[[str, float], tuple[int, Any]]


def _default_get_json(url: str, timeout: float = 4.0) -> tuple[int, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "desk-robot/1.0"})
    ctx = ssl.create_default_context(cafile=certifi.where()) if certifi is not None else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw)
    except Exception as e:
        return 0, {"error": str(e)}


class WeatherClient:
    """Fetches current weather + today's high/low from Open-Meteo (free, no key)."""

    def __init__(
        self,
        *,
        lat: float | None = None,
        lon: float | None = None,
        unit: str = "f",
        location_name: str = "",
        http_fn: HttpGet | None = None,
        timeout: float = 4.0,
    ) -> None:
        self.lat: float | None = lat if lat is not None else self._env_float("WEATHER_LAT")
        self.lon: float | None = lon if lon is not None else self._env_float("WEATHER_LON")
        self.unit: str = "c" if str(unit).lower().startswith("c") else "f"
        self.location_name: str = location_name or os.environ.get("WEATHER_LOCATION", "")
        self._http: HttpGet = http_fn or _default_get_json
        self.timeout = timeout
        self._geo_cache: dict[str, tuple[float, float, str]] = {}
        self._weather_cache: dict[tuple[float, float, str], tuple[float, dict[str, Any]]] = {}

    @staticmethod
    def _env_float(key: str) -> float | None:
        raw = os.environ.get(key, "").strip()
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    def configure(self, *, lat: float | None = None, lon: float | None = None, unit: str | None = None,
                  location_name: str | None = None) -> None:
        if lat is not None and lon is not None and (lat != 0.0 or lon != 0.0):
            self.lat = float(lat)
            self.lon = float(lon)
        if unit is not None:
            self.unit = "c" if str(unit).lower().startswith("c") else "f"
        if location_name is not None:
            self.location_name = location_name

    def _geocode(self, city: str) -> tuple[float, float, str] | None:
        key = " ".join(city.lower().split()).strip()
        if not key:
            return None
        if key in self._geo_cache:
            return self._geo_cache[key]
        q = urllib.parse.urlencode({"name": city.strip(), "count": 1, "language": "en", "format": "json"})
        status, data = self._http(f"https://geocoding-api.open-meteo.com/v1/search?{q}", self.timeout)
        if status != 200 or not isinstance(data, dict):
            return None
        results = data.get("results") or []
        if not results:
            return None
        top = results[0]
        lat, lon = float(top["latitude"]), float(top["longitude"])
        name = str(top.get("name") or city).strip()
        admin = str(top.get("admin1") or "").strip()
        label = f"{name}, {admin}" if admin and admin.lower() != name.lower() else name
        self._geo_cache[key] = (lat, lon, label)
        return self._geo_cache[key]

    def _auto_location(self) -> tuple[float, float, str] | None:
        if self.lat is not None and self.lon is not None:
            return (self.lat, self.lon, self.location_name or "your area")
        # Fallback: lightweight free IP geolocation once per run so weather works out of the box
        status, data = self._http("https://ipwho.is/", self.timeout)
        if status == 200 and isinstance(data, dict) and data.get("success", True) and "latitude" in data and "longitude" in data:
            self.lat = float(data["latitude"])
            self.lon = float(data["longitude"])
            city = str(data.get("city") or "").strip()
            region = str(data.get("region") or "").strip()
            self.location_name = f"{city}, {region}".strip(", ") or "your area"
            return (self.lat, self.lon, self.location_name)
        return None

    def forecast(self, when: str, city: str = "") -> dict[str, Any]:
        """The forecast for "tomorrow", a weekday ("friday"), "weekend" or "week", from get_weather's seven days."""
        res = self.get_weather(city)
        if not res.get("ok"):
            return res
        days = res.get("days") or []
        today = datetime.date.today()
        when = (when or "").lower().strip()
        unit = res["unit"]

        def by_date(d: datetime.date) -> dict | None:
            return next((x for x in days if x["date"] == d.isoformat()), None)

        def one(d: dict, name: str) -> str:
            rain = f", {d['precip_pct']} percent chance of rain" if d["precip_pct"] >= 25 else ""
            return f"{name}: {d['condition']}, a high of {d['high']} and a low of {d['low']}{rain}"

        if when in ("week", "this week", "the week"):
            picked = [(x, x["weekday"]) for x in days[1:6]]
        elif when in ("weekend", "this weekend", "the weekend"):
            if today.weekday() >= 5:   # it's the weekend now: what's left of it
                wanted = [(today, "Today")] + ([(today + datetime.timedelta(days=1), "Tomorrow")] if today.weekday() == 5 else [])
            else:
                sat = today + datetime.timedelta(days=5 - today.weekday())
                wanted = [(sat, "Saturday"), (sat + datetime.timedelta(days=1), "Sunday")]
            picked = [(x, n) for x, n in ((by_date(d), n) for d, n in wanted) if x]
        else:
            if when == "tomorrow":
                target, name = today + datetime.timedelta(days=1), "Tomorrow"
            elif when in ("today", "tonight"):
                target, name = today, "Today"
            else:
                names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
                if when not in names:
                    return {"ok": False, "error": "I can only see the next seven days."}
                ahead = (names.index(when) - today.weekday()) % 7
                target, name = today + datetime.timedelta(days=ahead), when.capitalize()
            d = by_date(target)
            picked = [(d, name)] if d else []
        if not picked:
            return {"ok": False, "error": "The forecast doesn't reach that far."}
        parts = [one(d, n) for d, n in picked]
        summary = (f"In {res['location']}, " if city else "") + "; ".join(parts) + "."
        if city:
            summary = summary[0].upper() + summary[1:]
        return {"ok": True, "summary": summary, "days": [d for d, _ in picked], "icon": picked[0][0]["icon"],
                "location": res["location"], "unit": unit, "when": when}

    def get_weather(self, city: str = "") -> dict[str, Any]:
        """Return current weather & today's high/low for `city` (or local area)."""
        loc = self._geocode(city) if city.strip() else self._auto_location()
        if loc is None:
            return {"ok": False, "error": f"Couldn't find location '{city}'." if city else "Location isn't set yet."}

        lat, lon, label = loc
        cache_key = (round(lat, 2), round(lon, 2), self.unit)
        cached = self._weather_cache.get(cache_key)
        now = time.monotonic()
        if cached is not None and (now - cached[0]) < 600.0:
            return dict(cached[1])

        temp_unit = "celsius" if self.unit == "c" else "fahrenheit"
        q = urllib.parse.urlencode({
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            "temperature_unit": temp_unit,
            "wind_speed_unit": "mph",
            "timezone": "auto",
            "forecast_days": 7,
        })
        status, data = self._http(f"https://api.open-meteo.com/v1/forecast?{q}", self.timeout)
        if status != 200 or not isinstance(data, dict) or "current" not in data:
            return {"ok": False, "error": "Weather service didn't respond."}

        cur = data["current"]
        daily = data.get("daily") or {}
        code = int(cur.get("weather_code", 0))
        condition, icon = WMO_CODES.get(code, ("clear", "sun"))
        temp = round(float(cur.get("temperature_2m", 0.0)))
        hi = round(float((daily.get("temperature_2m_max") or [temp])[0]))
        lo = round(float((daily.get("temperature_2m_min") or [temp])[0]))
        precip = int(round(float((daily.get("precipitation_probability_max") or [0])[0] or 0)))
        unit_sym = "C" if self.unit == "c" else "F"

        rain_note = f" {precip} percent chance of rain." if precip >= 25 else ""
        summary = f"In {label}, it's {temp} degrees {unit_sym} and {condition}, with a high of {hi} and a low of {lo}.{rain_note}"
        days = []
        for i, date in enumerate(daily.get("time") or []):
            def col(name, default=None, i=i):
                vals = daily.get(name) or []
                return vals[i] if i < len(vals) and vals[i] is not None else default
            d_cond, d_icon = WMO_CODES.get(int(col("weather_code", code)), (condition, icon))
            try:
                when = datetime.date.fromisoformat(str(date))
            except ValueError:
                continue
            days.append({"date": when.isoformat(), "weekday": when.strftime("%A"),
                         "high": round(float(col("temperature_2m_max", hi))), "low": round(float(col("temperature_2m_min", lo))),
                         "precip_pct": int(round(float(col("precipitation_probability_max", 0) or 0))),
                         "condition": d_cond, "icon": d_icon})
        result = {
            "ok": True,
            "days": days,
            "location": label,
            "temp": temp,
            "unit": unit_sym,
            "condition": condition,
            "high": hi,
            "low": lo,
            "precip_pct": precip,
            "icon": icon,
            "summary": summary,
        }
        self._weather_cache[cache_key] = (now, result)
        return dict(result)
