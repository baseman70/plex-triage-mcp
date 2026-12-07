"""Pydantic data models for plex-triage-mcp."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MediaType = Literal["movie", "tv", "auto"]
Bucket = Literal["on_plex", "streaming", "add_to_plex", "not_found"]


class SubscriptionSpec(BaseModel):
    """A streaming subscription mapped to Plex Discover platform slugs."""

    name: str
    platforms: list[str] = Field(default_factory=list)


class MediaQuery(BaseModel):
    """Input query for a single movie or TV show to triage."""

    title: str = Field(..., min_length=1, description="Movie or TV show title.")
    year: int | None = Field(
        default=None,
        ge=1880,
        le=2100,
        description="Optional release year to disambiguate remakes or homonyms.",
    )
    media_type: MediaType = Field(
        default="movie",
        description="Expected media type: 'movie', 'tv', or 'auto'.",
    )


class LocalPlexItem(BaseModel):
    """An item indexed from the user's local Plex Media Server."""

    title: str
    year: int | None = None
    library: str
    media_type: str
    guid: str = ""
    resolution: str = ""


class LibraryInfo(BaseModel):
    """Summary of a local Plex library section."""

    key: str
    title: str
    media_type: str
    item_count: int = 0


class ServiceMatch(BaseModel):
    """A subscribed streaming service where a title is available."""

    name: str
    url: str = ""


class ExternalIds(BaseModel):
    """External catalog IDs resolved from Plex Discover metadata."""

    tmdb_id: int | None = None
    imdb_id: str | None = None
    tvdb_id: int | None = None


class SearchCandidate(BaseModel):
    """A candidate movie or TV show returned by Plex Discover search."""

    title: str
    year: int | None = None
    media_type: str
    rating_key: str
    guid: str = ""
    summary: str = ""
    watch_url: str = ""


class TriageItem(BaseModel):
    """Triage outcome for a single movie or TV show."""

    query_title: str
    query_year: int | None = None
    matched_title: str
    matched_year: int | None = None
    media_type: str = "movie"
    rating_key: str = ""
    watch_url: str = ""
    bucket: Bucket
    plex_matches: list[LocalPlexItem] = Field(default_factory=list)
    subscribed_services: list[ServiceMatch] = Field(default_factory=list)
    other_subscription_services: list[str] = Field(default_factory=list)
    free_services: list[str] = Field(default_factory=list)
    rent_buy_available: bool = False
    ambiguous_candidates: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class TriageSummary(BaseModel):
    """Counts per triage bucket."""

    total: int
    on_plex: int
    streaming: int
    add_to_plex: int
    not_found: int


class TriageReport(BaseModel):
    """Complete structured triage response across all queried titles."""

    country: str
    subscriptions: list[str]
    summary: TriageSummary
    on_plex: list[TriageItem] = Field(default_factory=list)
    streaming: list[TriageItem] = Field(default_factory=list)
    add_to_plex: list[TriageItem] = Field(default_factory=list)
    not_found: list[TriageItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def all_items(self) -> list[TriageItem]:
        return [*self.on_plex, *self.streaming, *self.add_to_plex, *self.not_found]


class WatchlistFailure(BaseModel):
    """Details for a single failed Plex Watchlist write."""

    rating_key: str
    error: str


class WatchlistBatchResult(BaseModel):
    """Result of pushing one or more rating keys to Plex Universal Watchlist."""

    added: list[str] = Field(default_factory=list)
    failed: list[WatchlistFailure] = Field(default_factory=list)


class OverseerrRequestInput(BaseModel):
    """Single item to request via Overseerr / Jellyseerr."""

    rating_key: str | None = Field(
        default=None,
        description="Plex Discover rating_key (used to auto-resolve TMDB ID if tmdb_id is omitted).",
    )
    tmdb_id: int | None = Field(
        default=None,
        ge=1,
        description="TMDB ID (optional if rating_key is provided).",
    )
    media_type: Literal["movie", "tv"] = Field(
        default="movie",
        description="Media type for Overseerr/Jellyseerr: 'movie' or 'tv'.",
    )
    is_4k: bool = Field(default=False, description="Request 4K quality profile if configured.")
    seasons: list[int] | Literal["all"] = Field(
        default="all",
        description="TV seasons to request ('all' or list of season numbers).",
    )


class OverseerrRequestOutcome(BaseModel):
    """Outcome of a single Overseerr / Jellyseerr media request."""

    identifier: str
    tmdb_id: int | None = None
    media_type: str = "movie"
    status: str = ""
    request_id: int | None = None
    error: str | None = None


class OverseerrBatchResult(BaseModel):
    """Aggregated outcome for a batch of Overseerr / Jellyseerr requests."""

    requested: list[OverseerrRequestOutcome] = Field(default_factory=list)
    already_exists: list[OverseerrRequestOutcome] = Field(default_factory=list)
    failed: list[OverseerrRequestOutcome] = Field(default_factory=list)
