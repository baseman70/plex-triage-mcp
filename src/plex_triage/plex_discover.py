"""Async Plex Discover API client for search, live streaming availabilities, and Watchlist."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from plex_triage.config import TriageConfig
from plex_triage.models import ExternalIds, MediaType, SearchCandidate

DISCOVER_BASE = "https://discover.provider.plex.tv"


def norm_title(title: str) -> str:
    """Normalize a title for fuzzy-exact matching (strip leading article and punctuation)."""
    s = title.lower().strip()
    s = re.sub(r"^(?:the|a|an)\s+", "", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def _rank_candidates(
    candidates: list[dict[str, Any]], title: str, year: int | None
) -> list[dict[str, Any]]:
    q_norm = norm_title(title)

    def _score(md: dict[str, Any]) -> tuple[int, int, int]:
        m_title = str(md.get("title", ""))
        m_year = md.get("year")
        exact_title = 1 if norm_title(m_title) == q_norm else 0
        year_score = 0
        if year is not None and m_year is not None:
            diff = abs(int(m_year) - int(year))
            year_score = 3 if diff == 0 else (2 if diff == 1 else -diff)
        pop = int(md.get("imdbRatingCount") or 0) + (100_000 if md.get("isTopRated") else 0)
        return (exact_title, year_score, pop)

    return sorted(candidates, key=_score, reverse=True)


class PlexDiscoverClient:
    """Bounded-concurrency async client for Plex Discover."""

    def __init__(
        self,
        config: TriageConfig,
        http_client: httpx.AsyncClient | None = None,
        base_url: str = DISCOVER_BASE,
    ) -> None:
        self._config = config
        self._base_url = base_url.rstrip("/")
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=6.0))
        self._sem = asyncio.Semaphore(config.max_concurrency)

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    async def _request_json(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = self._config.plex_headers()
        url = f"{self._base_url}{path}"
        async with self._sem:
            resp = await self._client.request(method, url, params=params, headers=headers)
            resp.raise_for_status()
            if not resp.text.strip():
                return {}
            return resp.json()

    async def _raw_search(
        self, title: str, media_type: MediaType = "auto", limit: int = 8
    ) -> list[dict[str, Any]]:
        types_param = (
            "movies" if media_type == "movie" else ("tv" if media_type == "tv" else "movies,tv")
        )
        data = await self._request_json(
            "GET",
            "/library/search",
            params={
                "query": title,
                "limit": limit,
                "searchTypes": types_param,
                "searchProviders": "discover",
                "includeMetadata": 1,
            },
        )
        candidates: list[dict[str, Any]] = []
        for block in data.get("MediaContainer", {}).get("SearchResults", []):
            for sr in block.get("SearchResult", []):
                md = sr.get("Metadata")
                if md and md.get("type") in {"movie", "show"}:
                    candidates.append(md)
        return candidates

    async def search_candidates(
        self,
        query: str,
        year: int | None = None,
        media_type: MediaType = "auto",
        limit: int = 5,
    ) -> list[SearchCandidate]:
        """Return ranked candidate matches for disambiguation."""
        raw = await self._raw_search(query, media_type=media_type, limit=max(limit, 8))
        ranked = _rank_candidates(raw, query, year)[:limit]
        results: list[SearchCandidate] = []
        for md in ranked:
            raw_year = md.get("year")
            results.append(
                SearchCandidate(
                    title=str(md.get("title", "")),
                    year=int(raw_year) if raw_year is not None else None,
                    media_type="tv" if md.get("type") == "show" else str(md.get("type", "movie")),
                    rating_key=str(md.get("ratingKey", "")),
                    guid=str(md.get("guid", "")),
                    summary=str(md.get("summary", ""))[:280],
                    watch_url=str(md.get("publicPagesURL", "")),
                )
            )
        return results

    async def search_best(
        self,
        title: str,
        year: int | None = None,
        media_type: MediaType = "movie",
    ) -> tuple[dict[str, Any] | None, list[str]]:
        """Return (best_metadata, ambiguous_alternatives)."""
        candidates = await self._raw_search(title, media_type=media_type, limit=8)
        if not candidates:
            return None, []

        ranked = _rank_candidates(candidates, title, year)
        best = ranked[0]
        q_norm = norm_title(title)

        ambiguous: list[str] = []
        if year is None:
            ambiguous = [
                f"{c.get('title')} ({c.get('year')})"
                for c in ranked[1:4]
                if norm_title(str(c.get("title", ""))) == q_norm and c.get("year") != best.get("year")
            ]
        return best, ambiguous

    async def fetch_availabilities(
        self, rating_key: str, country: str = "US"
    ) -> list[dict[str, Any]]:
        """Fetch live streaming/rent/buy availabilities for a Plex Discover ratingKey."""
        try:
            data = await self._request_json(
                "GET",
                f"/library/metadata/{rating_key}/availabilities",
                params={"country": country},
            )
        except httpx.HTTPStatusError:
            return []
        return data.get("MediaContainer", {}).get("Availability", [])

    async def get_external_ids(self, rating_key: str) -> ExternalIds:
        """Resolve TMDB / IMDB / TVDB IDs from Plex Discover item metadata."""
        try:
            data = await self._request_json("GET", f"/library/metadata/{rating_key}")
        except (httpx.HTTPError, ValueError):
            return ExternalIds()

        md_list = data.get("MediaContainer", {}).get("Metadata", [])
        if not md_list:
            return ExternalIds()

        tmdb_id: int | None = None
        imdb_id: str | None = None
        tvdb_id: int | None = None
        for entry in md_list[0].get("Guid", []):
            raw_id = str(entry.get("id", ""))
            if raw_id.startswith("tmdb://"):
                val = raw_id.removeprefix("tmdb://")
                if val.isdigit():
                    tmdb_id = int(val)
            elif raw_id.startswith("imdb://"):
                imdb_id = raw_id.removeprefix("imdb://")
            elif raw_id.startswith("tvdb://"):
                val = raw_id.removeprefix("tvdb://")
                if val.isdigit():
                    tvdb_id = int(val)
        return ExternalIds(tmdb_id=tmdb_id, imdb_id=imdb_id, tvdb_id=tvdb_id)

    async def add_to_watchlist(self, rating_key: str) -> tuple[bool, str]:
        """Add a ratingKey to the user's Plex Universal Watchlist."""
        try:
            await self._request_json(
                "PUT",
                "/actions/addToWatchlist",
                params={"ratingKey": rating_key},
            )
            return True, "Added to Plex Watchlist"
        except (httpx.HTTPError, ValueError) as exc:
            return False, f"Watchlist error: {exc}"
