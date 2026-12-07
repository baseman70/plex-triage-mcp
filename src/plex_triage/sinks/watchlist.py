"""Plex Universal Watchlist sink."""

from __future__ import annotations

import asyncio

from plex_triage.models import WatchlistBatchResult, WatchlistFailure
from plex_triage.plex_discover import PlexDiscoverClient


async def add_many_to_watchlist(
    discover: PlexDiscoverClient, rating_keys: list[str]
) -> WatchlistBatchResult:
    """Add multiple Discover ratingKeys to the user's Plex Universal Watchlist concurrently."""
    deduped = list(dict.fromkeys(k.strip() for k in rating_keys if k and k.strip()))
    if not deduped:
        return WatchlistBatchResult()

    outcomes = await asyncio.gather(*(discover.add_to_watchlist(rk) for rk in deduped))
    added: list[str] = []
    failed: list[WatchlistFailure] = []
    for rk, (ok, msg) in zip(deduped, outcomes, strict=True):
        if ok:
            added.append(rk)
        else:
            failed.append(WatchlistFailure(rating_key=rk, error=msg))
    return WatchlistBatchResult(added=added, failed=failed)
