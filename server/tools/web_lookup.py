"""Live web lookup tool: OpenAI Responses web_search (when OPENAI_API_KEY is set) with free DuckDuckGo fallback."""

from __future__ import annotations

import json
import os
import ssl
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

try:
    import certifi
except ModuleNotFoundError:
    certifi = None  # type: ignore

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
    ctx = ssl.create_default_context(cafile=certifi.where()) if certifi is not None else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw)
    except Exception as e:
        return 0, {"error": str(e)}


class WebLookupClient:
    """Fetches concise live answers (sports scores, hours, news, facts) for Rocky."""

    def __init__(
        self,
        *,
        openai_api_key: str | None = None,
        search_model: str = "gpt-4.1-mini",
        http_fn: HttpCaller | None = None,
        timeout: float = 12.0,
    ) -> None:
        self.openai_api_key = openai_api_key if openai_api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.search_model = search_model
        self._http = http_fn or _default_http
        self.timeout = timeout

    def search(self, query: str) -> dict[str, Any]:
        clean = " ".join((query or "").split()).strip()
        if not clean:
            return {"ok": False, "answer": "Tell me what you want me to look up."}

        if self.openai_api_key:
            res = self._search_openai(clean)
            if res.get("ok"):
                return res

        return self._search_duckduckgo(clean)

    def _search_openai(self, query: str) -> dict[str, Any]:
        payload = {
            "model": self.search_model,
            "tools": [{"type": "web_search_preview"}],
            "input": (
                f"Look up the latest accurate answer to: {query}\n"
                "Reply in 1-2 plain, concise factual sentences suitable for reading aloud (no markdown links or bullet lists)."
            ),
        }
        headers = {
            "Authorization": f"Bearer {self.openai_api_key}",
            "Content-Type": "application/json",
        }
        status, data = self._http("POST", "https://api.openai.com/v1/responses", payload, headers, self.timeout)
        if status < 200 or status >= 300 or not isinstance(data, dict):
            return {"ok": False, "source": "openai", "error": str(data)}

        text = str(data.get("output_text") or "").strip()
        if not text:
            # Responses API output array fallback
            parts: list[str] = []
            for item in data.get("output") or []:
                for block in item.get("content") or []:
                    if block.get("type") in ("output_text", "text") and block.get("text"):
                        parts.append(str(block["text"]).strip())
            text = " ".join(parts).strip()

        if text:
            return {"ok": True, "source": "openai_web_search", "answer": text}
        return {"ok": False, "source": "openai", "error": "empty web search response"}

    def _search_duckduckgo(self, query: str) -> dict[str, Any]:
        q = urllib.parse.urlencode({"q": query, "format": "json", "no_html": 1, "skip_disambig": 1})
        url = f"https://api.duckduckgo.com/?{q}"
        status, data = self._http("GET", url, None, {"User-Agent": "desk-robot/1.0"}, 5.0)
        if status == 200 and isinstance(data, dict):
            for field in ("Answer", "AbstractText", "Definition"):
                val = str(data.get(field) or "").strip()
                if val:
                    return {"ok": True, "source": "duckduckgo", "answer": val}
            related = data.get("RelatedTopics") or []
            for item in related:
                if isinstance(item, dict) and item.get("Text"):
                    return {"ok": True, "source": "duckduckgo", "answer": str(item["Text"]).strip()}
        return {"ok": False, "source": "duckduckgo", "answer": f"I couldn't find a quick web answer for '{query}'."}
