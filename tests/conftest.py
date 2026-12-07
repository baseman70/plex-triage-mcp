"""Shared pytest fixtures with deterministic httpx.MockTransport responses."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from plex_triage.config import TriageConfig
from plex_triage.engine import TriageEngine
from plex_triage.models import SubscriptionSpec


@dataclass
class MockPlexState:
    local_sections_hits: int = 0
    watchlist_calls: list[str] = field(default_factory=list)
    overseerr_requests: list[dict[str, Any]] = field(default_factory=list)
    fail_local_plex: bool = False
    fail_watchlist_keys: set[str] = field(default_factory=set)
    overseerr_existing_tmdb_ids: set[int] = field(default_factory=set)
    overseerr_fail_tmdb_ids: set[int] = field(default_factory=set)


@pytest.fixture
def mock_state() -> MockPlexState:
    return MockPlexState()


@pytest.fixture
def test_config() -> TriageConfig:
    return TriageConfig(
        plex_url="http://plex.local:32400",
        plex_token=SecretStr("super-secret-test-token"),
        country="US",
        plex_libraries=["Movies", "TV Shows"],
        subscriptions=[
            SubscriptionSpec(name="Netflix", platforms=["netflix"]),
            SubscriptionSpec(name="HBO Max", platforms=["max", "hbo-max"]),
            SubscriptionSpec(name="Prime Video", platforms=["amazon-prime-video", "prime-video"]),
        ],
        show_free_ad_supported_note=True,
        cache_ttl_seconds=300,
        max_concurrency=4,
    )


@pytest.fixture
def test_config_with_overseerr(test_config: TriageConfig) -> TriageConfig:
    return test_config.model_copy(
        update={
            "overseerr_url": "http://overseerr.local:5055",
            "overseerr_api_key": SecretStr("super-secret-overseerr-key"),
        }
    )


@pytest.fixture
def mock_http_client(mock_state: MockPlexState) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)

        # --- Local Plex Media Server ---
        if request.url.host == "plex.local":
            if mock_state.fail_local_plex:
                raise httpx.ConnectError("Connection refused")

            if request.url.path == "/library/sections":
                mock_state.local_sections_hits += 1
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Directory": [
                                {"key": "1", "title": "Movies", "type": "movie"},
                                {"key": "2", "title": "TV Shows", "type": "show"},
                                {"key": "3", "title": "Home Videos", "type": "movie"},
                            ]
                        }
                    },
                )
            if request.url.path == "/library/sections/1/all":
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Metadata": [
                                {
                                    "title": "Days of Heaven",
                                    "year": 1978,
                                    "guid": "plex://movie/days-of-heaven",
                                    "Media": [{"videoResolution": "1080"}],
                                }
                            ]
                        }
                    },
                )
            if request.url.path == "/library/sections/2/all":
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Metadata": [
                                {
                                    "title": "Crystal Lake",
                                    "year": 2026,
                                    "guid": "plex://show/crystal-lake",
                                    "Media": [],
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(404, json={"error": f"Unknown local path: {url}"})

        # --- Overseerr / Jellyseerr ---
        if request.url.host == "overseerr.local":
            if request.url.path == "/api/v1/status":
                return httpx.Response(200, json={"version": "1.34.0", "status": 1})
            if request.url.path == "/api/v1/request" and request.method == "POST":
                body = json.loads(request.content.decode("utf-8"))
                mock_state.overseerr_requests.append(body)
                tmdb_id = int(body["mediaId"])
                if tmdb_id in mock_state.overseerr_existing_tmdb_ids:
                    return httpx.Response(409, json={"message": "Request already exists"})
                if tmdb_id in mock_state.overseerr_fail_tmdb_ids:
                    return httpx.Response(500, json={"message": "Internal Overseerr failure"})
                return httpx.Response(201, json={"id": 42, "status": 1})
            return httpx.Response(404, json={"error": f"Unknown overseerr path: {url}"})

        # --- Plex Discover ---
        if request.url.host == "discover.provider.plex.tv":
            if request.url.path == "/library/search":
                q = (request.url.params.get("query") or "").lower()
                results_map = {
                    "days of heaven": [
                        {
                            "title": "Days of Heaven",
                            "year": 1978,
                            "type": "movie",
                            "ratingKey": "rk-days",
                            "guid": "plex://movie/days-of-heaven",
                            "imdbRatingCount": 65000,
                        }
                    ],
                    "portrait of a lady on fire": [
                        {
                            "title": "Portrait of a Lady on Fire",
                            "year": 2019,
                            "type": "movie",
                            "ratingKey": "rk-portrait",
                            "guid": "plex://movie/portrait",
                            "imdbRatingCount": 120000,
                        }
                    ],
                    "dark waters": [
                        {
                            "title": "Dark Waters",
                            "year": 2019,
                            "type": "movie",
                            "ratingKey": "rk-dark-waters",
                            "guid": "plex://movie/dark-waters",
                            "imdbRatingCount": 110000,
                        }
                    ],
                    "the thing": [
                        {
                            "title": "The Thing",
                            "year": 1982,
                            "type": "movie",
                            "ratingKey": "rk-thing-1982",
                            "guid": "plex://movie/thing-1982",
                            "imdbRatingCount": 470000,
                            "summary": "Antarctic researchers face a shape-shifting alien.",
                        },
                        {
                            "title": "The Thing",
                            "year": 2011,
                            "type": "movie",
                            "ratingKey": "rk-thing-2011",
                            "guid": "plex://movie/thing-2011",
                            "imdbRatingCount": 150000,
                            "summary": "Prequel set at the Norwegian research camp.",
                        },
                    ],
                    "crystal lake": [
                        {
                            "title": "Crystal Lake",
                            "year": 2026,
                            "type": "show",
                            "ratingKey": "rk-crystal",
                            "guid": "plex://show/crystal-lake",
                            "imdbRatingCount": 9000,
                        }
                    ],
                }
                mds = results_map.get(q, [])
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "SearchResults": [
                                {"SearchResult": [{"Metadata": md} for md in mds]}
                            ]
                        }
                    },
                )

            if request.url.path == "/library/metadata/rk-dark-waters":
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Metadata": [
                                {
                                    "ratingKey": "rk-dark-waters",
                                    "title": "Dark Waters",
                                    "Guid": [
                                        {"id": "imdb://tt9071322"},
                                        {"id": "tmdb://552178"},
                                    ],
                                }
                            ]
                        }
                    },
                )

            if request.url.path == "/library/metadata/rk-no-tmdb":
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Metadata": [{"ratingKey": "rk-no-tmdb", "Guid": []}]
                        }
                    },
                )

            if request.url.path == "/library/metadata/rk-portrait/availabilities":
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Availability": [
                                # Channel bundle should be ignored
                                {
                                    "offerType": "subscription",
                                    "platform": "prime-video",
                                    "title": "HBO Max via Prime Video",
                                    "platformUrl": "https://amazon.example/addon",
                                },
                                {
                                    "offerType": "subscription",
                                    "platform": "max",
                                    "title": "Max",
                                    "platformUrl": "https://play.max.com/movie/portrait",
                                },
                            ]
                        }
                    },
                )

            if request.url.path == "/library/metadata/rk-dark-waters/availabilities":
                return httpx.Response(
                    200,
                    json={
                        "MediaContainer": {
                            "Availability": [
                                {
                                    "offerType": "subscription",
                                    "platform": "peacock",
                                    "title": "Peacock",
                                },
                                {
                                    "offerType": "ads",
                                    "platform": "tubi",
                                    "title": "Tubi",
                                },
                                {"offerType": "rent", "platform": "appletv", "title": "Apple TV"},
                            ]
                        }
                    },
                )

            if request.url.path.endswith("/availabilities"):
                return httpx.Response(200, json={"MediaContainer": {"Availability": []}})

            if request.url.path == "/actions/addToWatchlist" and request.method == "PUT":
                rk = request.url.params.get("ratingKey", "")
                mock_state.watchlist_calls.append(rk)
                if rk in mock_state.fail_watchlist_keys:
                    return httpx.Response(500, text="Upstream error")
                return httpx.Response(200, text="")

        return httpx.Response(404, json={"error": f"Unhandled mock URL: {url}"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def triage_engine(
    test_config: TriageConfig, mock_http_client: httpx.AsyncClient
) -> TriageEngine:
    return TriageEngine(test_config, http_client=mock_http_client)


@pytest.fixture
def triage_engine_with_overseerr(
    test_config_with_overseerr: TriageConfig, mock_http_client: httpx.AsyncClient
) -> TriageEngine:
    return TriageEngine(test_config_with_overseerr, http_client=mock_http_client)
