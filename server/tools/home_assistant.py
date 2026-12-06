"""Home Assistant local REST bridge (LAN-first, no hardcoded secrets).

Configured via environment variables:
  HA_URL    e.g. http://homeassistant.local:8123
  HA_TOKEN  Home Assistant Long-Lived Access Token
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any


def normalize_slug(name: str) -> str:
    """Turn a spoken room or device phrase ('Living Room lights') into a HA slug."""
    cleaned = re.sub(r"\b(?:the|my|lights?|lamps?|bulbs?|thermostat|ac|hvac|heater|climate)\b", " ", name.lower())
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_")
    return cleaned


HttpCaller = Callable[[str, str, dict[str, Any] | None, dict[str, str], float], tuple[int, Any]]


def _default_http(
    method: str,
    url: str,
    body: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        return e.code, {"error": raw or str(e)}
    except OSError as e:
        return 0, {"error": str(e)}


class HomeAssistantClient:
    """Lightweight local-LAN Home Assistant REST client."""

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        *,
        entity_map: dict[str, str] | None = None,
        timeout: float = 2.0,
        http_fn: HttpCaller | None = None,
    ) -> None:
        raw_url = url if url is not None else os.environ.get("HA_URL", "")
        self.url = raw_url.rstrip("/")
        self.token = token if token is not None else os.environ.get("HA_TOKEN", "")
        self.entity_map: dict[str, str] = {k.lower().strip(): v for k, v in (entity_map or {}).items()}
        self.timeout = timeout
        self._http = http_fn or _default_http

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def call_service(self, domain: str, service: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST /api/services/<domain>/<service> on the local Home Assistant hub."""
        if not self.configured:
            return {"ok": False, "error": "Home Assistant is not configured (set HA_URL and HA_TOKEN in server/.env)."}
        endpoint = f"{self.url}/api/services/{domain}/{service}"
        status, payload = self._http("POST", endpoint, data or {}, self._headers(), self.timeout)
        ok = 200 <= status < 300
        return {"ok": ok, "status": status, "domain": domain, "service": service, "data": data or {}, "response": payload}

    def get_state(self, entity_id: str) -> dict[str, Any]:
        if not self.configured:
            return {"ok": False, "error": "Home Assistant is not configured."}
        endpoint = f"{self.url}/api/states/{entity_id}"
        status, payload = self._http("GET", endpoint, None, self._headers(), self.timeout)
        return {"ok": 200 <= status < 300, "status": status, "state": payload}

    def resolve_target(self, target: str, domain: str, default_area: str = "") -> dict[str, Any]:
        """Resolve a spoken target ('kitchen', 'light.desk', 'all') into HA service target fields."""
        raw = (target or "").strip()
        low = raw.lower()
        if low in self.entity_map:
            return {"entity_id": self.entity_map[low]}
        if "." in low and low.split(".", 1)[0] == domain:
            return {"entity_id": low}
        if low in ("all", "everything", "everywhere", "all lights", "the house", "house"):
            return {"entity_id": "all"}
        slug = normalize_slug(raw) or normalize_slug(default_area)
        if slug in self.entity_map:
            return {"entity_id": self.entity_map[slug]}
        if slug:
            return {"area_id": slug}
        return {"entity_id": "all"}

    def control_light(
        self,
        target: str,
        on: bool,
        *,
        brightness_pct: int | None = None,
        default_area: str = "",
    ) -> dict[str, Any]:
        """Turn lights on/off or set brightness percentage for an area or entity."""
        payload = self.resolve_target(target, "light", default_area=default_area)
        service = "turn_on" if on else "turn_off"
        if on and brightness_pct is not None:
            payload["brightness_pct"] = max(1, min(100, int(brightness_pct)))
        return self.call_service("light", service, payload)

    def set_climate(
        self,
        target: str = "",
        *,
        temperature: float | None = None,
        hvac_mode: str | None = None,
        default_area: str = "",
    ) -> dict[str, Any]:
        """Control a Home Assistant climate entity/area."""
        payload = self.resolve_target(target, "climate", default_area=default_area)
        if payload == {"entity_id": "all"} and not target:
            payload = {"entity_id": os.environ.get("HA_CLIMATE_ENTITY", "climate.thermostat")}
        if temperature is not None:
            payload["temperature"] = float(temperature)
            if hvac_mode:
                payload["hvac_mode"] = hvac_mode
            return self.call_service("climate", "set_temperature", payload)
        if hvac_mode:
            payload["hvac_mode"] = hvac_mode
            return self.call_service("climate", "set_hvac_mode", payload)
        return {"ok": False, "error": "Specify a temperature or hvac_mode."}

    def add_todo_item(self, item: str, list_entity: str | None = None) -> dict[str, Any]:
        entity = list_entity or os.environ.get("HA_TODO_ENTITY", "todo.shopping_list")
        return self.call_service("todo", "add_item", {"entity_id": entity, "item": item})

    def activate_scene(self, name: str) -> dict[str, Any]:
        """Activate a Home Assistant scene (e.g. 'movie mode' -> scene.movie_mode)."""
        raw = (name or "").strip()
        low = raw.lower()
        if low in self.entity_map:
            entity_id = self.entity_map[low]
        elif "." in low:
            entity_id = low
        else:
            slug = re.sub(r"\b(?:the|my|scene|mode)\b", " ", low)
            slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_")
            entity_id = f"scene.{slug}" if slug else "scene.default"
        domain = entity_id.split(".", 1)[0] if "." in entity_id else "scene"
        return self.call_service(domain, "turn_on", {"entity_id": entity_id})

    def control_switch(self, target: str, on: bool, *, domain: str = "homeassistant", default_area: str = "") -> dict[str, Any]:
        """Toggle a switch, fan, plug, or generic Home Assistant entity/area."""
        low = (target or "").strip().lower()
        if low in self.entity_map:
            payload: dict[str, Any] = {"entity_id": self.entity_map[low]}
            dom = payload["entity_id"].split(".", 1)[0]
        elif "." in low:
            payload = {"entity_id": low}
            dom = low.split(".", 1)[0]
        else:
            slug = re.sub(r"\b(?:the|my|smart)\b", " ", low)
            slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_") or normalize_slug(default_area)
            if "fan" in low:
                dom, payload = "fan", {"entity_id": f"fan.{slug}"}
            elif any(w in low for w in ("plug", "switch", "outlet", "coffee", "lamp")):
                dom, payload = "switch", {"entity_id": f"switch.{slug}"}
            else:
                dom, payload = domain, {"area_id": slug} if slug else {"entity_id": "all"}
        return self.call_service(dom, "turn_on" if on else "turn_off", payload)

    def control_media(self, target: str, action: str) -> dict[str, Any]:
        """Control a Home Assistant media_player (play, pause, stop, next, mute)."""
        service_map = {
            "play": "media_play",
            "pause": "media_pause",
            "stop": "media_stop",
            "next": "media_next_track",
            "previous": "media_previous_track",
            "mute": "volume_mute",
        }
        svc = service_map.get((action or "").lower().strip())
        if not svc:
            return {"ok": False, "error": f"Unknown media action '{action}'."}
        payload = self.resolve_target(target, "media_player")
        if svc == "volume_mute":
            payload["is_volume_muted"] = True
        return self.call_service("media_player", svc, payload)

    def lock_target(self, target: str) -> str:
        """A spoken lock ("front door", "the back door lock", "all the doors") as an entity id, or "all"."""
        low = (target or "").strip().lower()
        if low in self.entity_map:
            return self.entity_map[low]
        if low.startswith("lock."):
            return low
        bare = re.sub(r"\b(?:the|my|our|a|lock|locks)\b", " ", low)
        if re.fullmatch(r"\s*(?:all|every|everything|up|house|home|doors?|all\s+(?:of\s+)?(?:the\s+)?doors?|"
                        r"the\s+house|every\s+door)?\s*", bare):
            return "all"
        slug = re.sub(r"[^a-z0-9]+", "_", bare).strip("_")
        return self.entity_map.get(slug, f"lock.{slug}")

    def control_lock(self, target: str, lock: bool) -> dict[str, Any]:
        """Lock or unlock a lock entity (or "all" of them)."""
        entity = self.lock_target(target)
        res = self.call_service("lock", "lock" if lock else "unlock", {"entity_id": entity})
        res["entity_id"] = entity
        return res

    def create_calendar_event(self, entity_id: str, summary: str, start: Any, end: Any, all_day: bool) -> dict[str, Any]:
        """Add an event to a Home Assistant calendar (Google, CalDAV, local...): calendar.create_event."""
        data: dict[str, Any] = {"entity_id": entity_id, "summary": summary}
        if all_day:
            data.update(start_date=start.date().isoformat(), end_date=end.date().isoformat())
        else:
            data.update(start_date_time=start.strftime("%Y-%m-%d %H:%M:%S"), end_date_time=end.strftime("%Y-%m-%d %H:%M:%S"))
        return self.call_service("calendar", "create_event", data)

    def check_state(self, target: str) -> dict[str, Any]:
        """Check a Home Assistant sensor, lock, cover (garage door), or entity state."""
        low = (target or "").strip().lower()
        if low in self.entity_map:
            entity_id = self.entity_map[low]
        elif "." in low:
            entity_id = low
        else:
            slug = re.sub(r"\b(?:the|my|is|status|state)\b", " ", low)
            slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_")
            if "garage" in low or "blinds" in low or "shade" in low:
                entity_id = f"cover.{slug}"
            elif "lock" in low or "front_door" in slug:
                entity_id = f"lock.{slug}"
            elif "door" in low or "window" in low or "motion" in low:
                entity_id = f"binary_sensor.{slug}"
            else:
                entity_id = f"sensor.{slug}"
        res = self.get_state(entity_id)
        if not res.get("ok"):
            return res
        st = res.get("state") or {}
        attrs = st.get("attributes") or {}
        unit = attrs.get("unit_of_measurement", "")
        friendly = attrs.get("friendly_name") or entity_id
        val = st.get("state", "unknown")
        return {
            "ok": True,
            "entity_id": entity_id,
            "name": friendly,
            "state": val,
            "unit": unit,
            "summary": f"{friendly} is {val}{(' ' + unit) if unit else ''}.",
        }
