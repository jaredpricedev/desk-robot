"""The news: headlines from RSS feeds (read out), and NPR's hourly five-minute bulletin (played, like a radio).

No keys. The feeds are NPR's; set others in config.NEWS_FEEDS ({"topic": "https://...rss"}).
"""

from __future__ import annotations

import html
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable

try:
    import certifi
    import ssl

    _CTX = ssl.create_default_context(cafile=certifi.where())
except ModuleNotFoundError:   # pragma: no cover
    _CTX = None

FEEDS: dict[str, str] = {
    "top": "https://feeds.npr.org/1001/rss.xml",
    "world": "https://feeds.npr.org/1004/rss.xml",
    "business": "https://feeds.npr.org/1006/rss.xml",
    "science": "https://feeds.npr.org/1007/rss.xml",
    "technology": "https://feeds.npr.org/1019/rss.xml",
    "health": "https://feeds.npr.org/1128/rss.xml",
    "sports": "https://feeds.npr.org/1055/rss.xml",
}
TOPIC_WORDS = {"tech": "technology", "money": "business", "economy": "business", "sport": "sports",
               "international": "world", "headlines": "top", "": "top"}
BULLETIN = "https://feeds.npr.org/500005/podcast.xml"   # NPR News Now: five minutes, every hour
MAX_BYTES = 2_000_000

Fetch = Callable[[str, float], bytes]


def _fetch(url: str, timeout: float = 6.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "desk-robot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as resp:
        return resp.read(MAX_BYTES)


def _items(xml: bytes) -> list[ET.Element]:
    if b"<!ENTITY" in xml[:4096]:   # no entity tricks: a news feed never needs them
        return []
    root = ET.fromstring(xml)
    return root.findall(".//item")


def _clean(text: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return " ".join(text.split()).strip()


class NewsClient:
    def __init__(self, feeds: dict[str, str] | None = None, fetch: Fetch | None = None, cache_s: float = 900.0) -> None:
        self.feeds = dict(FEEDS)
        self.feeds.update(feeds or {})
        self._fetch = fetch or _fetch
        self.cache_s = cache_s
        self._cache: dict[str, tuple[float, object]] = {}

    def topic(self, said: str) -> str | None:
        """'tech' → 'technology'; a topic with no feed → None."""
        t = (said or "").lower().strip()
        t = TOPIC_WORDS.get(t, t)
        return t if t in self.feeds else None

    def _cached(self, key: str, make: Callable[[], object]) -> object:
        hit = self._cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < self.cache_s:
            return hit[1]
        value = make()
        self._cache[key] = (time.monotonic(), value)
        return value

    def headlines(self, topic: str = "top", n: int = 5) -> dict:
        """{"ok", "topic", "headlines": [...]}: the newest titles, without repeats."""
        url = self.feeds.get(topic)
        if not url:
            return {"ok": False, "error": f"I have no {topic} news feed."}
        try:
            titles = self._cached(f"h:{topic}", lambda: [_clean(i.findtext("title") or "") for i in _items(self._fetch(url, 6.0))])
        except Exception as e:
            return {"ok": False, "error": "The news feed didn't answer.", "detail": str(e)}
        seen, out = set(), []
        for t in titles:
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        if not out:
            return {"ok": False, "error": "The news feed was empty."}
        return {"ok": True, "topic": topic, "headlines": out[:n]}

    def bulletin(self) -> dict:
        """The latest NPR News Now episode: {"ok", "title", "url"}."""
        def latest():
            for item in _items(self._fetch(BULLETIN, 6.0)):
                enc = item.find("enclosure")
                if enc is not None and enc.get("url", "").startswith("http"):
                    return {"title": _clean(item.findtext("title") or "NPR News Now"), "url": enc.get("url")}
            return None
        try:
            found = self._cached("bulletin", latest)
        except Exception as e:
            return {"ok": False, "error": "The news bulletin didn't answer.", "detail": str(e)}
        if not found:
            return {"ok": False, "error": "There's no news bulletin right now."}
        return {"ok": True, **found}


def spoken(res: dict) -> str:
    """Headlines as one thing to say."""
    heads = res["headlines"]
    what = "Top stories" if res["topic"] == "top" else f"{res['topic'].capitalize()} news"
    body = " ".join(h if h.endswith((".", "?", "!")) else h + "." for h in heads)
    return f"{what} from NPR. {body}"
