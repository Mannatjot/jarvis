"""Web search through SearXNG, JARVIS's private metasearch engine running in Docker on this PC
(scripts/setup_searxng.py). It asks several search engines at once and returns plain JSON, so no
browser is needed and no single engine's bot checks decide the answer.
"""

from __future__ import annotations

import logging
import re

import httpx

from tools.browser_backend import SearchResult, is_private_url

log = logging.getLogger(__name__)


class SearchUnavailable(Exception):
    pass


class SearxClient:
    def __init__(self, url: str, *, timeout: float = 12.0, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url.rstrip("/")
        self._http = httpx.AsyncClient(timeout=timeout, trust_env=False, transport=transport)

    async def search(self, query: str, limit: int = 5) -> list[SearchResult]:
        try:
            r = await self._http.get(f"{self.url}/search", params={"q": query, "format": "json",
                                                                  "language": "en", "safesearch": 1})
        except httpx.HTTPError as e:
            raise SearchUnavailable(f"SearXNG isn't reachable ({type(e).__name__})") from None
        if r.status_code != 200:
            raise SearchUnavailable(f"SearXNG answered {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise SearchUnavailable("SearXNG didn't send JSON (is json in search.formats?)") from None
        if data.get("unresponsive_engines"):
            log.info("searxng: engines not answering: %s", data["unresponsive_engines"])
        clean = lambda s: re.sub(r"\s+", " ", s or "").strip()
        out: list[SearchResult] = []
        for x in data.get("results", []):
            url = x.get("url") or ""
            if not url.startswith(("http://", "https://")) or is_private_url(url, resolve=False):
                continue
            out.append(SearchResult(clean(x.get("title"))[:150], url, clean(x.get("content"))[:300]))
            if len(out) >= limit:
                break
        answers = [clean(a.get("answer") if isinstance(a, dict) else str(a)) for a in data.get("answers", [])]
        if answers and answers[0]:
            out.insert(0, SearchResult("Instant answer", self.url, answers[0][:300]))
        return out

    async def aclose(self) -> None:
        await self._http.aclose()
