"""Optional Overseerr / Jellyseerr sink for requesting 'Add to Plex' titles."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from plex_triage.config import TriageConfig
from plex_triage.models import (
    OverseerrBatchResult,
    OverseerrRequestInput,
    OverseerrRequestOutcome,
)
from plex_triage.plex_discover import PlexDiscoverClient


class OverseerrClient:
    """Async client for Overseerr / Jellyseerr REST API v1."""

    def __init__(
        self,
        config: TriageConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=6.0))
        self._sem = asyncio.Semaphore(config.max_concurrency)

    async def aclose(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    @property
    def enabled(self) -> bool:
        return self._config.overseerr_enabled

    async def check_status(self) -> tuple[bool, str]:
        """Verify Overseerr/Jellyseerr connectivity and API key via /api/v1/status."""
        if not self.enabled:
            return False, "Overseerr/Jellyseerr is not configured."
        base_url = self._config.overseerr_url.rstrip("/")
        try:
            resp = await self._client.get(
                f"{base_url}/api/v1/status",
                headers=self._config.overseerr_headers(),
            )
            resp.raise_for_status()
            data = resp.json()
            version = data.get("version", "unknown")
            return True, f"Connected (version {version})"
        except (httpx.HTTPError, ValueError) as exc:
            return False, f"Connection failed: {exc}"

    async def submit_request(
        self,
        tmdb_id: int,
        media_type: str,
        *,
        is_4k: bool = False,
        seasons: list[int] | str = "all",
        identifier: str | None = None,
    ) -> OverseerrRequestOutcome:
        """Submit a single movie or TV request to Overseerr / Jellyseerr."""
        label = identifier or f"tmdb:{tmdb_id}"
        base_url = self._config.overseerr_url.rstrip("/")
        payload: dict[str, Any] = {
            "mediaType": media_type,
            "mediaId": tmdb_id,
            "is4k": is_4k,
        }
        if media_type == "tv":
            payload["seasons"] = seasons

        try:
            async with self._sem:
                resp = await self._client.post(
                    f"{base_url}/api/v1/request",
                    headers=self._config.overseerr_headers(),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            return OverseerrRequestOutcome(
                identifier=label,
                tmdb_id=tmdb_id,
                media_type=media_type,
                status="failed",
                error=str(exc),
            )

        if resp.status_code in {200, 201}:
            body = resp.json() if resp.text.strip() else {}
            req_id = body.get("id")
            return OverseerrRequestOutcome(
                identifier=label,
                tmdb_id=tmdb_id,
                media_type=media_type,
                status="requested",
                request_id=int(req_id) if isinstance(req_id, int) else None,
            )

        if resp.status_code == 409:
            return OverseerrRequestOutcome(
                identifier=label,
                tmdb_id=tmdb_id,
                media_type=media_type,
                status="already_exists",
            )

        detail = ""
        try:
            body = resp.json()
            detail = str(body.get("message") or body.get("error") or resp.text[:200])
        except ValueError:
            detail = resp.text[:200]
        return OverseerrRequestOutcome(
            identifier=label,
            tmdb_id=tmdb_id,
            media_type=media_type,
            status="failed",
            error=f"HTTP {resp.status_code}: {detail}",
        )


async def request_many_in_overseerr(
    overseerr: OverseerrClient,
    discover: PlexDiscoverClient,
    items: list[OverseerrRequestInput],
) -> OverseerrBatchResult:
    """Resolve any missing TMDB IDs via Plex Discover and submit requests concurrently."""
    if not overseerr.enabled:
        raise ValueError(
            "Overseerr/Jellyseerr is not configured. Set OVERSEERR_URL and OVERSEERR_API_KEY."
        )

    async def _handle_one(item: OverseerrRequestInput) -> OverseerrRequestOutcome:
        tmdb_id = item.tmdb_id
        identifier = item.rating_key or (f"tmdb:{tmdb_id}" if tmdb_id else "unknown")
        if tmdb_id is None:
            if not item.rating_key:
                return OverseerrRequestOutcome(
                    identifier=identifier,
                    media_type=item.media_type,
                    status="failed",
                    error="Either rating_key or tmdb_id must be provided.",
                )
            ext = await discover.get_external_ids(item.rating_key)
            tmdb_id = ext.tmdb_id
            if tmdb_id is None:
                return OverseerrRequestOutcome(
                    identifier=identifier,
                    media_type=item.media_type,
                    status="failed",
                    error=f"Could not resolve TMDB ID from Plex Discover rating_key '{item.rating_key}'.",
                )

        return await overseerr.submit_request(
            tmdb_id=tmdb_id,
            media_type=item.media_type,
            is_4k=item.is_4k,
            seasons=item.seasons,
            identifier=identifier,
        )

    outcomes = await asyncio.gather(*(_handle_one(i) for i in items))
    return OverseerrBatchResult(
        requested=[o for o in outcomes if o.status == "requested"],
        already_exists=[o for o in outcomes if o.status == "already_exists"],
        failed=[o for o in outcomes if o.status == "failed"],
    )
