"""Core async triage engine combining local Plex indexing and Plex Discover."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Self

import httpx

from plex_triage.config import TriageConfig
from plex_triage.models import (
    LibraryInfo,
    LocalPlexItem,
    MediaQuery,
    MediaType,
    OverseerrBatchResult,
    OverseerrRequestInput,
    SearchCandidate,
    ServiceMatch,
    TriageItem,
    TriageReport,
    TriageSummary,
    WatchlistBatchResult,
)
from plex_triage.plex_discover import PlexDiscoverClient, norm_title
from plex_triage.plex_local import LocalPlexClient
from plex_triage.sinks.overseerr import OverseerrClient, request_many_in_overseerr
from plex_triage.sinks.watchlist import add_many_to_watchlist


def match_local_plex(
    local_index: list[LocalPlexItem],
    query_title: str,
    query_year: int | None,
    discover_md: dict[str, Any] | None,
) -> list[LocalPlexItem]:
    """Match a queried/discovered item against the cached local Plex library."""
    matches: list[LocalPlexItem] = []
    d_guid = str(discover_md.get("guid", "")) if discover_md else ""
    d_title = str(discover_md.get("title", "")) if discover_md else query_title
    raw_year = discover_md.get("year") if discover_md else query_year
    d_year = int(raw_year) if raw_year is not None else None
    target_norms = {norm_title(query_title), norm_title(d_title)}

    for item in local_index:
        if d_guid and item.guid == d_guid:
            matches.append(item)
            continue
        if norm_title(item.title) in target_norms:
            if d_year is not None and item.year is not None and abs(item.year - d_year) > 1:
                continue
            matches.append(item)
    return matches


def parse_input_entries(raw: str, default_type: MediaType = "movie") -> list[MediaQuery]:
    """Parse a JSON array/object or plain-text movie list into MediaQuery objects."""
    stripped = raw.strip()
    if not stripped:
        return []

    if stripped.startswith(("[", "{")):
        data = json.loads(stripped)
        if isinstance(data, dict):
            data = data.get("items", [data])
        entries: list[MediaQuery] = []
        for row in data:
            if isinstance(row, str):
                entries.extend(parse_input_entries(row, default_type=default_type))
            elif isinstance(row, dict) and row.get("title"):
                raw_type = str(row.get("media_type") or row.get("type") or default_type).lower()
                if raw_type == "show":
                    raw_type = "tv"
                if raw_type not in {"movie", "tv", "auto"}:
                    raw_type = default_type
                entries.append(
                    MediaQuery(
                        title=str(row["title"]).strip(),
                        year=int(row["year"]) if row.get("year") else None,
                        media_type=raw_type,  # type: ignore[arg-type]
                    )
                )
        return entries

    entries = []
    for line in stripped.splitlines():
        line = re.sub(r"^[\s\-*•\d.)]+", "", line).strip()
        if not line or line.startswith("#"):
            continue
        m = re.search(r"\((\d{4})\)\s*$", line)
        year = int(m.group(1)) if m else None
        title = re.sub(r"\s*\(\d{4}\)\s*$", "", line).strip()
        if title:
            entries.append(MediaQuery(title=title, year=year, media_type=default_type))
    return entries


class TriageEngine:
    """High-level async coordinator for local Plex + Plex Discover triage."""

    def __init__(
        self,
        config: TriageConfig,
        local_client: LocalPlexClient | None = None,
        discover_client: PlexDiscoverClient | None = None,
        overseerr_client: OverseerrClient | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self._local = local_client or LocalPlexClient(config, http_client=http_client)
        self._discover = discover_client or PlexDiscoverClient(config, http_client=http_client)
        self._overseerr = overseerr_client or OverseerrClient(config, http_client=http_client)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await asyncio.gather(
            self._local.aclose(),
            self._discover.aclose(),
            self._overseerr.aclose(),
        )

    @property
    def overseerr_enabled(self) -> bool:
        return self._overseerr.enabled

    async def list_libraries(
        self, force_refresh: bool = False
    ) -> tuple[list[LibraryInfo], str | None]:
        _, libraries, warning = await self._local.get_index(force_refresh=force_refresh)
        return libraries, warning

    async def search_candidates(
        self,
        query: str,
        year: int | None = None,
        media_type: MediaType = "auto",
        limit: int = 5,
    ) -> list[SearchCandidate]:
        return await self._discover.search_candidates(
            query=query, year=year, media_type=media_type, limit=limit
        )

    async def add_to_watchlist(self, rating_keys: list[str]) -> WatchlistBatchResult:
        return await add_many_to_watchlist(self._discover, rating_keys)

    async def request_in_overseerr(
        self, items: list[OverseerrRequestInput]
    ) -> OverseerrBatchResult:
        return await request_many_in_overseerr(self._overseerr, self._discover, items)

    async def check_overseerr_status(self) -> tuple[bool, str]:
        return await self._overseerr.check_status()

    async def _triage_one(
        self,
        query: MediaQuery,
        local_index: list[LocalPlexItem],
        sub_map: dict[str, str],
        country: str,
        show_free: bool,
    ) -> TriageItem:
        discover_md, ambiguous = await self._discover.search_best(
            query.title, year=query.year, media_type=query.media_type
        )

        matched_title = str(discover_md.get("title", query.title)) if discover_md else query.title
        raw_year = discover_md.get("year") if discover_md else query.year
        matched_year = int(raw_year) if raw_year is not None else None
        raw_type = str(discover_md.get("type", query.media_type)) if discover_md else query.media_type
        media_type = "tv" if raw_type == "show" else raw_type
        rating_key = str(discover_md.get("ratingKey", "")) if discover_md else ""
        watch_url = str(discover_md.get("publicPagesURL", "")) if discover_md else ""

        plex_hits = match_local_plex(local_index, query.title, query.year, discover_md)

        subscribed_services: list[ServiceMatch] = []
        other_subs: list[str] = []
        free_services: list[str] = []
        rent_buy = False

        if rating_key:
            avails = await self._discover.fetch_availabilities(rating_key, country=country)
            seen_sub_names: set[str] = set()
            seen_other: set[str] = set()
            seen_free: set[str] = set()

            for av in avails:
                offer_type = str(av.get("offerType") or "").lower()
                platform = str(av.get("platform") or "").lower()
                display = str(av.get("title") or platform)
                url = str(av.get("platformUrl") or "")

                if offer_type in {"rent", "buy"}:
                    rent_buy = True
                    continue

                if offer_type in {"free", "ads", "avod"}:
                    if show_free and " via " not in display.lower() and display not in seen_free:
                        seen_free.add(display)
                        free_services.append(display)
                    continue

                if offer_type == "subscription":
                    # Ignore third-party channel add-ons ("HBO Max via Prime Video")
                    if " via " in display.lower():
                        continue
                    if platform in sub_map:
                        canonical = sub_map[platform]
                        if canonical not in seen_sub_names:
                            seen_sub_names.add(canonical)
                            subscribed_services.append(ServiceMatch(name=canonical, url=url))
                    elif display not in seen_other:
                        seen_other.add(display)
                        other_subs.append(display)

        if plex_hits:
            bucket = "on_plex"
        elif subscribed_services:
            bucket = "streaming"
        elif discover_md is not None:
            bucket = "add_to_plex"
        else:
            bucket = "not_found"

        notes: list[str] = []
        if ambiguous:
            notes.append("Also check: " + ", ".join(ambiguous[:2]))

        return TriageItem(
            query_title=query.title,
            query_year=query.year,
            matched_title=matched_title,
            matched_year=matched_year,
            media_type=media_type,
            rating_key=rating_key,
            watch_url=watch_url,
            bucket=bucket,  # type: ignore[arg-type]
            plex_matches=plex_hits,
            subscribed_services=subscribed_services,
            other_subscription_services=other_subs,
            free_services=free_services,
            rent_buy_available=rent_buy,
            ambiguous_candidates=ambiguous,
            notes=notes,
        )

    async def triage_batch(
        self,
        queries: list[MediaQuery],
        country: str | None = None,
        include_free_ad_supported: bool | None = None,
        force_refresh_plex: bool = False,
    ) -> TriageReport:
        """Triage a batch of titles concurrently against local Plex and Plex Discover."""
        eff_country = (country or self.config.country).upper()
        eff_show_free = (
            self.config.show_free_ad_supported_note
            if include_free_ad_supported is None
            else include_free_ad_supported
        )
        sub_map = self.config.platform_map()

        local_index, _, plex_warn = await self._local.get_index(force_refresh=force_refresh_plex)
        warnings = [plex_warn] if plex_warn else []

        results = await asyncio.gather(
            *(
                self._triage_one(q, local_index, sub_map, eff_country, eff_show_free)
                for q in queries
            )
        )

        on_plex = [r for r in results if r.bucket == "on_plex"]
        streaming = [r for r in results if r.bucket == "streaming"]
        add_to_plex = [r for r in results if r.bucket == "add_to_plex"]
        not_found = [r for r in results if r.bucket == "not_found"]

        return TriageReport(
            country=eff_country,
            subscriptions=self.config.subscription_names(),
            summary=TriageSummary(
                total=len(results),
                on_plex=len(on_plex),
                streaming=len(streaming),
                add_to_plex=len(add_to_plex),
                not_found=len(not_found),
            ),
            on_plex=on_plex,
            streaming=streaming,
            add_to_plex=add_to_plex,
            not_found=not_found,
            warnings=warnings,
        )


def render_markdown(report: TriageReport, action_logs: list[str] | None = None) -> str:
    """Render a TriageReport as GitHub-flavored Markdown tables."""
    lines: list[str] = [
        f"### Movie List Triage ({report.country} · Subscriptions: {', '.join(report.subscriptions)})",
        "",
    ]
    for warn in report.warnings:
        lines.append(f"> ⚠️ {warn}")
        lines.append("")

    if report.on_plex:
        lines.append(f"#### ✅ Already on Plex ({len(report.on_plex)})")
        lines.append("| Title | Library | Quality | Also Streaming On |")
        lines.append("| :--- | :--- | :---: | :--- |")
        for r in report.on_plex:
            hit = r.plex_matches[0]
            yr = f" ({r.matched_year})" if r.matched_year else ""
            also = ", ".join(s.name for s in r.subscribed_services) or "—"
            lines.append(
                f"| **{r.matched_title}**{yr} | {hit.library} | {hit.resolution or '—'} | {also} |"
            )
        lines.append("")

    if report.streaming:
        lines.append(f"#### 📺 Included With Your Subscriptions ({len(report.streaming)})")
        lines.append("| Title | Service(s) | Watch / Info Link | Notes |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for r in report.streaming:
            yr = f" ({r.matched_year})" if r.matched_year else ""
            svcs = ", ".join(f"**{s.name}**" for s in r.subscribed_services)
            primary_link = next((s.url for s in r.subscribed_services if s.url), r.watch_url)
            link_md = f"[Open]({primary_link})" if primary_link else "—"
            note = "; ".join(r.notes) if r.notes else "—"
            lines.append(f"| **{r.matched_title}**{yr} | {svcs} | {link_md} | {note} |")
        lines.append("")

    if report.add_to_plex:
        lines.append(
            f"#### 🎬 Add to Plex — Not Included in Your Subscriptions ({len(report.add_to_plex)})"
        )
        lines.append("| Title | Currently Elsewhere / Availability | Notes |")
        lines.append("| :--- | :--- | :--- |")
        for r in report.add_to_plex:
            yr = f" ({r.matched_year})" if r.matched_year else ""
            status_parts = []
            if r.other_subscription_services:
                status_parts.append("Other sub: " + ", ".join(r.other_subscription_services[:3]))
            if r.free_services:
                status_parts.append("Free w/ ads: " + ", ".join(r.free_services[:2]))
            if r.rent_buy_available:
                status_parts.append("Rent/Buy")
            status = " · ".join(status_parts) if status_parts else "Not currently streaming"
            note = "; ".join(r.notes) if r.notes else "—"
            lines.append(f"| **{r.matched_title}**{yr} | {status} | {note} |")
        lines.append("")

    if report.not_found:
        lines.append(f"#### ❓ Could Not Match Title ({len(report.not_found)})")
        for r in report.not_found:
            lines.append(f"- `{r.query_title}` — double-check spelling or release year")
        lines.append("")

    if action_logs:
        lines.append("#### Queue Actions Taken")
        for log in action_logs:
            lines.append(f"- {log}")
        lines.append("")

    return "\n".join(lines).strip()
