"""Async local Plex Media Server library indexer with in-memory TTL cache."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from plex_triage.config import TriageConfig
from plex_triage.models import LibraryInfo, LocalPlexItem


def _format_resolution(media_list: list[dict[str, Any]]) -> str:
    if not media_list:
        return ""
    raw_res = str(media_list[0].get("videoResolution", "")).strip()
    if not raw_res:
        return ""
    if raw_res.lower() in {"4k", "2160"}:
        return "4K"
    if raw_res.isdigit():
        return f"{raw_res}p"
    return raw_res.upper()


class LocalPlexClient:
    """Fetches and caches local Plex movie & TV library metadata."""

    def __init__(
        self,
        config: TriageConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=6.0))
        self._cached_items: list[LocalPlexItem] = []
        self._cached_libraries: list[LibraryInfo] = []
        self._cached_at: float = 0.0
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    def invalidate_cache(self) -> None:
        self._cached_at = 0.0

    def _is_cache_valid(self) -> bool:
        if self._config.cache_ttl_seconds <= 0 or self._cached_at <= 0.0:
            return False
        return (time.monotonic() - self._cached_at) < self._config.cache_ttl_seconds

    async def get_index(
        self, force_refresh: bool = False
    ) -> tuple[list[LocalPlexItem], list[LibraryInfo], str | None]:
        """Return (items, libraries, warning). Uses TTL cache unless force_refresh is True."""
        if not self._config.plex_url:
            return (
                [],
                [],
                "PLEX_URL is not configured; skipped local Plex library check.",
            )

        async with self._lock:
            if not force_refresh and self._is_cache_valid():
                return list(self._cached_items), list(self._cached_libraries), None

            base_url = self._config.plex_url.rstrip("/")
            headers = self._config.plex_headers()

            try:
                resp = await self._client.get(f"{base_url}/library/sections", headers=headers)
                resp.raise_for_status()
                sec_data = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                return [], [], f"Could not reach local Plex server ({base_url}): {exc}"

            allowed_lower = {name.lower() for name in self._config.plex_libraries}
            target_sections: list[dict[str, Any]] = []
            for sec in sec_data.get("MediaContainer", {}).get("Directory", []):
                sec_type = str(sec.get("type", ""))
                sec_title = str(sec.get("title", ""))
                if sec_type not in {"movie", "show"}:
                    continue
                if allowed_lower and sec_title.lower() not in allowed_lower:
                    continue
                target_sections.append(sec)

            async def _fetch_section(
                sec: dict[str, Any],
            ) -> tuple[LibraryInfo, list[LocalPlexItem]]:
                sec_key = str(sec.get("key", ""))
                sec_title = str(sec.get("title", ""))
                sec_type = str(sec.get("type", ""))
                try:
                    sec_resp = await self._client.get(
                        f"{base_url}/library/sections/{sec_key}/all", headers=headers
                    )
                    sec_resp.raise_for_status()
                    all_data = sec_resp.json()
                except (httpx.HTTPError, ValueError):
                    return (
                        LibraryInfo(key=sec_key, title=sec_title, media_type=sec_type, item_count=0),
                        [],
                    )

                sec_items: list[LocalPlexItem] = []
                for md in all_data.get("MediaContainer", {}).get("Metadata", []):
                    raw_year = md.get("year")
                    year = int(raw_year) if raw_year is not None else None
                    sec_items.append(
                        LocalPlexItem(
                            title=str(md.get("title", "")),
                            year=year,
                            library=sec_title,
                            media_type=sec_type,
                            guid=str(md.get("guid", "")),
                            resolution=_format_resolution(md.get("Media", [])),
                        )
                    )
                return (
                    LibraryInfo(
                        key=sec_key,
                        title=sec_title,
                        media_type=sec_type,
                        item_count=len(sec_items),
                    ),
                    sec_items,
                )

            section_results = await asyncio.gather(*(_fetch_section(s) for s in target_sections))

            libraries: list[LibraryInfo] = []
            items: list[LocalPlexItem] = []
            for lib_info, lib_items in section_results:
                libraries.append(lib_info)
                items.extend(lib_items)

            self._cached_items = items
            self._cached_libraries = libraries
            self._cached_at = time.monotonic()
            return list(items), list(libraries), None
