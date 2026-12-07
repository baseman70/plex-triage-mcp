"""MCP server (SDK v2) exposing Plex library + live streaming triage tools, resources, and prompts."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from plex_triage.config import TriageConfig, load_config
from plex_triage.engine import TriageEngine
from plex_triage.media_picker import rank_media_releases
from plex_triage.models import (
    MediaQuery,
    MediaReleaseInput,
    MediaType,
    OverseerrRequestInput,
    PickerMediaType,
)


def create_server(
    injected_engine: TriageEngine | None = None,
    config: TriageConfig | None = None,
) -> MCPServer:
    """Create a configured MCPServer instance.

    Pass `injected_engine` in tests to bypass live HTTP clients.
    """
    resolved_config = (
        injected_engine.config if injected_engine is not None else (config or load_config())
    )

    @asynccontextmanager
    async def _lifespan(_server: MCPServer) -> AsyncIterator[dict[str, Any]]:
        if injected_engine is not None:
            yield {"engine": injected_engine}
            return
        async with TriageEngine(resolved_config) as engine:
            yield {"engine": engine}

    mcp = MCPServer(
        name="plex-triage",
        version="0.2.0",
        instructions=(
            "Triage movie and TV lists against the user's local Plex Media Server and active "
            "streaming subscriptions via Plex Discover, and rank video file encodes against the "
            "user's Plex hardware profile (`rank_media_releases`). Always run read-only lookup/"
            "ranking tools first and confirm with the user before calling write tools "
            "(add_to_plex_watchlist or request_in_overseerr) unless they explicitly asked."
        ),
        lifespan=_lifespan,
    )

    def _get_engine(ctx: Context) -> TriageEngine:
        return ctx.request_context.lifespan_context["engine"]

    @mcp.tool(
        name="triage_titles",
        annotations=ToolAnnotations(
            title="Triage Movie & TV Titles",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def triage_titles(
        items: list[MediaQuery],
        ctx: Context,
        country: str | None = None,
        include_free_ad_supported: bool | None = None,
        force_refresh_plex: bool = False,
    ) -> dict[str, Any]:
        """Check a batch of movies or TV shows against local Plex libraries and subscribed streaming services.

        Separates results into four buckets:
          - on_plex: Already available on the local Plex Media Server
          - streaming: Included with one of the user's configured streaming subscriptions
          - add_to_plex: Matched on Plex Discover, but not on local Plex or subscribed services
          - not_found: Could not be matched (check spelling, year, or media_type)
        """
        engine = _get_engine(ctx)
        report = await engine.triage_batch(
            queries=items,
            country=country,
            include_free_ad_supported=include_free_ad_supported,
            force_refresh_plex=force_refresh_plex,
        )
        return report.model_dump()

    @mcp.tool(
        name="search_candidates",
        annotations=ToolAnnotations(
            title="Search Plex Discover Candidates",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def search_candidates(
        query: str,
        ctx: Context,
        year: int | None = None,
        media_type: MediaType = "auto",
        limit: int = 5,
    ) -> dict[str, Any]:
        """Search Plex Discover to disambiguate remakes, documentaries, or movie vs. TV collisions."""
        engine = _get_engine(ctx)
        bounded_limit = max(1, min(limit, 10))
        candidates = await engine.search_candidates(
            query=query, year=year, media_type=media_type, limit=bounded_limit
        )
        return {
            "query": query,
            "count": len(candidates),
            "candidates": [c.model_dump() for c in candidates],
        }

    @mcp.tool(
        name="list_plex_libraries",
        annotations=ToolAnnotations(
            title="List Local Plex Libraries",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def list_plex_libraries(
        ctx: Context, force_refresh: bool = False
    ) -> dict[str, Any]:
        """List local Plex movie and TV library sections currently indexed by plex-triage."""
        engine = _get_engine(ctx)
        libraries, warning = await engine.list_libraries(force_refresh=force_refresh)
        return {
            "libraries": [lib.model_dump() for lib in libraries],
            "warning": warning,
        }

    @mcp.tool(
        name="rank_media_releases",
        annotations=ToolAnnotations(
            title="Rank Media Releases for Your Plex Setup",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def rank_media_releases_tool(
        items: list[MediaReleaseInput],
        ctx: Context,
        media_type: PickerMediaType = "auto",
        mode: str | None = None,
        episodes: int | None = None,
        soft_max_gb: float | None = None,
        av1_hw_decode: bool | None = None,
    ) -> dict[str, Any]:
        """Rank a list of video file encodes/releases for optimal Plex Direct Play, audio/HDR quality, and storage efficiency.

        Evaluates each release against the user's configured hardware profile (modes:
        'home_theater' for lossless AVR passthrough, 'household' for Apple TV/Smart TV Direct Play,
        or 'wan' for compact remote streaming). Auto-skips raw BDMV/ISO disc folders and CAMs,
        flags AV1 when hardware decode is unavailable, and suggests an all-client alternative if
        the #1 home-theater pick uses lossless audio that transcodes on secondary TVs.
        """
        engine = _get_engine(ctx)
        report = rank_media_releases(
            items=items,
            profile=engine.config.hardware_profile,
            media_type=media_type,
            mode=mode,
            episodes=episodes,
            soft_max_gb=soft_max_gb,
            av1_hw_decode=av1_hw_decode,
        )
        return report.model_dump()

    @mcp.tool(
        name="add_to_plex_watchlist",
        annotations=ToolAnnotations(
            title="Add Titles to Plex Watchlist",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def add_to_plex_watchlist(
        rating_keys: list[str], ctx: Context
    ) -> dict[str, Any]:
        """Add one or more Plex Discover rating_keys (from triage_titles or search_candidates) to the user's Plex Universal Watchlist."""
        engine = _get_engine(ctx)
        result = await engine.add_to_watchlist(rating_keys)
        return result.model_dump()

    if resolved_config.overseerr_enabled:

        @mcp.tool(
            name="request_in_overseerr",
            annotations=ToolAnnotations(
                title="Request Titles in Overseerr / Jellyseerr",
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def request_in_overseerr(
            items: list[OverseerrRequestInput], ctx: Context
        ) -> dict[str, Any]:
            """Submit movie or TV requests to Overseerr / Jellyseerr.

            Accepts Plex Discover rating_keys (auto-resolving TMDB IDs via Plex Discover)
            or explicit tmdb_id values. Always confirm with the user before submitting requests.
            """
            engine = _get_engine(ctx)
            result = await engine.request_in_overseerr(items)
            return result.model_dump()

    @mcp.resource(
        "plex-triage://config",
        name="Active Plex Triage Configuration",
        description="Sanitized configuration (country, subscribed services, libraries, enabled sinks; never includes tokens).",
        mime_type="application/json",
    )
    def get_config_resource() -> str:
        return json.dumps(resolved_config.public_dict(), indent=2)

    @mcp.prompt(
        name="triage_list",
        description="Transcribe and triage a handwritten photo, screenshot, or text list of movies/TV shows.",
    )
    def triage_list_prompt(source_notes: str = "") -> str:
        extra = f"\n\nUser input / notes:\n{source_notes}" if source_notes.strip() else ""
        overseerr_note = (
            " or `request_in_overseerr` for the Add to Plex bucket"
            if resolved_config.overseerr_enabled
            else ""
        )
        return (
            "Follow this workflow to triage the user's movie & TV list:\n"
            "1. Carefully transcribe every title (including margin notes, theater headings, or TV series). "
            "Normalize shorthand and include `year` and `media_type` ('movie', 'tv', or 'auto') whenever implied.\n"
            "2. If a title has notable remakes or movie/TV ambiguity, call `search_candidates` first to pick the right year/type.\n"
            "3. Call `triage_titles` once with the full batch.\n"
            "4. Present a clear 3-bucket Markdown summary:\n"
            "   - **Already on Plex** (library + resolution)\n"
            "   - **Streaming on Your Services** (service name + clickable watch link)\n"
            "   - **Add to Plex** (other subscriptions, free ad-supported, or rent/buy status)\n"
            "   Flag any ambiguous handwriting or remake disambiguations.\n"
            f"5. Only call `add_to_plex_watchlist`{overseerr_note} if the user explicitly asked for it "
            "(otherwise offer those actions after showing the summary)."
            f"{extra}"
        )

    @mcp.prompt(
        name="pick_best_release",
        description="Extract video file encodes from a screenshot or pasted list and pick the best match for your Plex setup.",
    )
    def pick_best_release_prompt(source_notes: str = "") -> str:
        extra = f"\n\nUser input / notes:\n{source_notes}" if source_notes.strip() else ""
        return (
            "Follow this workflow to pick the best video release/encode for the user's Plex setup:\n"
            "1. Read `plex-triage://config` if you need to check the user's configured hardware profile "
            "(default mode, soft GiB cap, AV1 hardware decode).\n"
            "2. Accurately transcribe every visible release row (exact filename + size such as '18.4 GiB'). "
            "Identify whether it is a movie, TV season pack (and episode count if known), or single episode.\n"
            "3. Call `rank_media_releases` with the extracted rows (pass `mode='household'` or `mode='wan'` "
            "only if the user asked for all-client or remote playback).\n"
            "4. Present a concise recommendation:\n"
            "   - **#1 Top Pick** and why it wins (resolution/HDR, audio Direct Play, GiB efficiency)\n"
            "   - **Best All-Client Alternative** (if `all_client_alternative` is returned)\n"
            "   - Compact ranked table of the top 5–6 contenders + brief Skip List (BDMV/ISO, AV1, starved/oversized)\n"
            "   - 1-line SRT vs. PGS subtitle tip if the top pick is a Blu-ray/Remux source."
            f"{extra}"
        )

    return mcp


def main() -> None:
    """Run the plex-triage MCP server over stdio."""
    server = create_server()
    server.run()


if __name__ == "__main__":
    main()
