"""
Search/research MCP server (Master Prompt §3/§25 Phase 21, originally Phase 2).

This is Phase 2's entire point: a real search API with a key, from day one
- never scraping. The prior build's worst bug (§0.2's motivating example)
was a search tool that scraped duckduckgo.com's HTML and, on bot-detection
or a markup change, silently returned an empty list instead of an error.
This module cannot do that: every failure mode (missing key, HTTP error,
network down, malformed response) raises a distinct, logged exception.
Nothing here has a code path that returns [] on failure.

Phase 21 (§25) turns this into the same cloud-preferred/local-fallback
hybrid switch already used for every other model class (§4.2, see
`TTSRouter`/`STTRouter`): `SearchRouter` tries the cloud provider (Brave)
first and falls back to `LocalSearchProvider` — a self-hosted meta-search
backend (SearXNG's JSON API) — when no cloud key is configured or the
cloud call fails. §0.3's "real APIs, never scrape" still applies to the
fallback itself: `LocalSearchProvider` queries SearXNG's own `/search`
JSON endpoint, which in turn queries *its* configured upstream engines
through their own APIs — this module never parses result-page HTML.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from jarvis.resilience.circuit_breaker import CircuitBreaker, CircuitOpenError, call_with_retry

logger = logging.getLogger("jarvis.mcp.servers.search")


class SearchProviderError(Exception):
    """Base for all search-provider failures. Always carries a real cause."""


class SearchAuthError(SearchProviderError):
    """API key missing or rejected (401/403) - never silently degrades to no results."""


class SearchUnavailableError(SearchProviderError):
    """Network failure, timeout, or non-2xx response from the provider."""


class LocalSearchUnavailableError(SearchUnavailableError):
    """The self-hosted meta-search instance (SearXNG) is unreachable,
    not running, returned a non-2xx response, or an unexpected body.
    A subclass of `SearchUnavailableError` (not a sibling) so any
    existing `except SearchUnavailableError` call site keeps working
    unchanged - this is a more specific instance of the same failure
    mode, not a new category (§0.12)."""


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


class HttpTransport(Protocol):
    """Minimal seam so tests can inject a fake transport without real network calls."""

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any]) -> httpx.Response: ...


class HttpxTransport:
    """Real transport used in production."""

    def __init__(self, timeout_s: float = 10.0):
        self._timeout_s = timeout_s

    async def get(self, url: str, *, headers: dict[str, str], params: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            return await client.get(url, headers=headers, params=params)


class BraveSearchProvider:
    """
    Real search API client (api.search.brave.com/res/v1/web/search).

    Requires JARVIS_SEARCH_API_KEY in the environment. This class raises
    on a missing key rather than defaulting to some other, weaker path -
    a search tool with no key is a configuration error, not a "search
    with fewer results" situation.
    """

    API_URL = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, api_key: str | None = None, transport: HttpTransport | None = None):
        self._api_key = api_key if api_key is not None else os.environ.get("JARVIS_SEARCH_API_KEY")
        self._transport = transport or HttpxTransport()

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:
        if not self._api_key:
            raise SearchAuthError(
                "JARVIS_SEARCH_API_KEY is not set - refusing to fall back to scraping (§0.3)"
            )

        try:
            response = await self._transport.get(
                self.API_URL,
                headers={"X-Subscription-Token": self._api_key, "Accept": "application/json"},
                params={"q": query, "count": count},
            )
        except httpx.HTTPError as exc:
            raise SearchUnavailableError(f"network error calling search API: {exc}") from exc

        if response.status_code in (401, 403):
            raise SearchAuthError(f"search API rejected credentials: HTTP {response.status_code}")
        if response.status_code != 200:
            raise SearchUnavailableError(
                f"search API returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            data = response.json()
            raw_results = data["web"]["results"]
        except (ValueError, KeyError, TypeError) as exc:
            # Malformed/unexpected response shape - a real error, not an empty list.
            raise SearchUnavailableError(f"unexpected response shape from search API: {exc}") from exc

        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("description", ""),
            )
            for item in raw_results
        ]


_DEFAULT_LOCAL_SEARCH_URL = "http://localhost:8888"


class LocalSearchProvider:
    """
    Self-hosted meta-search fallback (SearXNG's `/search` JSON API).

    This is Phase 21's (§25) offline/no-API-key tier: no cloud dependency,
    no API key required, but still a real API call to a real service -
    SearXNG queries its own configured upstream engines through their own
    APIs. §0.3's "real APIs, never scrape" applies to *this* class exactly
    as it does to `BraveSearchProvider`: every failure (instance not
    running, non-2xx, malformed body) raises `LocalSearchUnavailableError`,
    never an empty list.
    """

    def __init__(self, base_url: str | None = None, transport: HttpTransport | None = None):
        self._base_url = (base_url or _DEFAULT_LOCAL_SEARCH_URL).rstrip("/")
        self._transport = transport or HttpxTransport()

    async def search(self, query: str, count: int = 5) -> list[SearchResult]:
        try:
            response = await self._transport.get(
                f"{self._base_url}/search",
                headers={"Accept": "application/json"},
                params={"q": query, "format": "json"},
            )
        except httpx.HTTPError as exc:
            raise LocalSearchUnavailableError(
                f"could not reach local search instance at {self._base_url}: {exc}"
            ) from exc

        if response.status_code != 200:
            raise LocalSearchUnavailableError(
                f"local search instance returned HTTP {response.status_code}: {response.text[:200]}"
            )

        try:
            data = response.json()
            raw_results = data["results"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LocalSearchUnavailableError(
                f"unexpected response shape from local search instance: {exc}"
            ) from exc

        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
            )
            for item in raw_results[:count]
        ]


class SearchRouter:
    """
    Cloud-preferred, local-fallback hybrid switch (§4.2's shape, mirrored
    from `TTSRouter`/`STTRouter`) for search specifically.

    - No cloud provider configured, or the cloud provider raises
      `SearchAuthError` (missing/rejected key): go straight to local,
      logged, `degraded=True`. This is the Phase 21 Definition of Done's
      exact scenario - `JARVIS_SEARCH_API_KEY` unset routes to
      `LocalSearchProvider`, never a silent empty list.
    - Cloud provider configured but the call itself fails (network,
      non-2xx, malformed body) after retries: same fallback, same
      `degraded=True`, logged as a warning - never silent (§0.2).
    - No local provider registered and cloud exhausted: raises
      `SearchUnavailableError` - there is always a typed error, never a
      silently empty result.
    """

    def __init__(
        self,
        cloud_provider: BraveSearchProvider | None = None,
        local_provider: LocalSearchProvider | None = None,
        max_attempts: int = 3,
    ):
        self._cloud = cloud_provider
        self._local = local_provider
        self._max_attempts = max_attempts
        self._cloud_breaker = CircuitBreaker(name="search_cloud", failure_threshold=3, reset_timeout_s=30.0)
        self._local_breaker = CircuitBreaker(name="search_local", failure_threshold=3, reset_timeout_s=30.0)

    async def search(self, query: str, count: int = 5) -> tuple[list[SearchResult], bool]:
        """Returns (results, degraded) - degraded=True means the local
        fallback tier answered instead of the preferred cloud tier."""
        if self._cloud is not None:
            try:
                results = await call_with_retry(
                    lambda: self._cloud.search(query, count=count),  # type: ignore[union-attr]
                    breaker=self._cloud_breaker,
                    max_attempts=self._max_attempts,
                    retry_on=(SearchUnavailableError,),
                )
                return results, False
            except CircuitOpenError as exc:
                logger.warning("search: cloud provider circuit open, falling back to local: %s", exc)
            except SearchAuthError as exc:
                logger.warning("search: no usable cloud credentials, falling back to local: %s", exc)
            except Exception as exc:  # noqa: BLE001 - any cloud failure falls back, never bubbles raw
                logger.warning("search: cloud provider failed, falling back to local: %s", exc)

        if self._local is None:
            raise SearchUnavailableError(
                "no cloud search provider configured/working and no local fallback provider registered"
            )

        results = await call_with_retry(
            lambda: self._local.search(query, count=count),  # type: ignore[union-attr]
            breaker=self._local_breaker,
            max_attempts=self._max_attempts,
            retry_on=(SearchUnavailableError,),
        )
        return results, True


class SearchMCPServer:
    """MCP server wrapping a SearchRouter (cloud-preferred, local-fallback, §25 Phase 21)."""

    domain = "search"

    def __init__(
        self,
        provider: BraveSearchProvider | None = None,
        local_provider: LocalSearchProvider | None = None,
        router: SearchRouter | None = None,
        max_attempts: int = 3,
    ):
        # `router=` is the primary seam for tests / advanced wiring; `provider=`/
        # `local_provider=` stay as a convenience constructor so every existing
        # call site that only ever passed a single cloud `provider=` (Phase 2)
        # keeps working unchanged.
        self._router = router or SearchRouter(
            cloud_provider=provider, local_provider=local_provider, max_attempts=max_attempts
        )

    async def call(self, action: str, resource: str, **kwargs: Any) -> Any:
        if action != "query":
            raise SearchProviderError(f"unsupported action '{action}' - only 'query' is supported")

        count = kwargs.get("count", 5)
        results, degraded = await self._router.search(resource, count=count)

        logger.info("search query='%s' results=%d degraded=%s", resource, len(results), degraded)
        return [
            {"title": r.title, "url": r.url, "snippet": r.snippet, "degraded": degraded} for r in results
        ]
