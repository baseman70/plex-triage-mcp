"""Unit tests for config, input parsing, triage engine, Overseerr, caching, and markdown output."""

from __future__ import annotations

from pathlib import Path

import pytest

from plex_triage.config import load_config
from plex_triage.engine import TriageEngine, parse_input_entries, render_markdown
from plex_triage.models import MediaQuery, OverseerrRequestInput
from tests.conftest import MockPlexState


def test_config_redacts_secrets_and_loads_env_presets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "plex.env"
    env_file.write_text(
        'PLEX_URL="http://192.0.2.10:32400"\n'
        'PLEX_TOKEN="secret-plex-token"\n'
        'OVERSEERR_URL="http://192.0.2.10:5055"\n'
        'OVERSEERR_API_KEY="secret-overseerr-key"\n'
    )

    monkeypatch.setenv("PLEX_TRIAGE_IGNORE_DEFAULT_CONFIG", "1")
    monkeypatch.setenv("PLEX_ENV_FILE", str(env_file))
    monkeypatch.setenv("PLEX_TRIAGE_SUBSCRIPTIONS", "netflix,max,criterion")
    monkeypatch.setenv("PLEX_TRIAGE_COUNTRY", "ca")
    for var in (
        "PLEX_URL",
        "PLEX_TOKEN",
        "OVERSEERR_URL",
        "OVERSEERR_API_KEY",
        "JELLYSEERR_URL",
        "JELLYSEERR_API_KEY",
        "PLEX_TRIAGE_CONFIG",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg = load_config()
    assert cfg.plex_url == "http://192.0.2.10:32400"
    assert cfg.plex_token.get_secret_value() == "secret-plex-token"
    assert cfg.overseerr_enabled is True
    assert cfg.country == "CA"
    assert cfg.subscription_names() == ["Netflix", "HBO Max", "Criterion Channel"]

    public = cfg.public_dict()
    assert "secret-plex-token" not in str(public)
    assert "secret-overseerr-key" not in str(public)
    assert public["plex_token_configured"] is True
    assert public["overseerr_configured"] is True
    assert public["plex_server_host"] == "192.0.2.10:32400"
    assert public["overseerr_host"] == "192.0.2.10:5055"


def test_parse_input_entries_plain_and_json() -> None:
    plain = """
    # comment
    1. Days of Heaven (1978)
    - Portrait of a Lady on Fire
    """
    parsed = parse_input_entries(plain)
    assert [(p.title, p.year) for p in parsed] == [
        ("Days of Heaven", 1978),
        ("Portrait of a Lady on Fire", None),
    ]

    as_json = '[{"title": "Crystal Lake", "year": 2026, "type": "tv"}]'
    parsed_json = parse_input_entries(as_json)
    assert len(parsed_json) == 1
    assert parsed_json[0].media_type == "tv"
    assert parsed_json[0].year == 2026


async def test_triage_batch_buckets_and_channel_filtering(
    triage_engine: TriageEngine, mock_state: MockPlexState
) -> None:
    queries = [
        MediaQuery(title="Days of Heaven", year=1978),
        MediaQuery(title="Portrait of a Lady on Fire", year=2019),
        MediaQuery(title="Dark Waters", year=2019),
        MediaQuery(title="Nonexistent Indie Film 9999"),
        MediaQuery(title="Crystal Lake", year=2026, media_type="tv"),
    ]

    report = await triage_engine.triage_batch(queries)

    assert report.summary.total == 5
    assert report.summary.on_plex == 2
    assert report.summary.streaming == 1
    assert report.summary.add_to_plex == 1
    assert report.summary.not_found == 1

    # Verify channel bundle ("HBO Max via Prime Video") was excluded, keeping only HBO Max
    portrait = report.streaming[0]
    assert portrait.matched_title == "Portrait of a Lady on Fire"
    assert [s.name for s in portrait.subscribed_services] == ["HBO Max"]

    # Verify add_to_plex retains other sub, free w/ ads, and rent/buy metadata
    dw = report.add_to_plex[0]
    assert dw.other_subscription_services == ["Peacock"]
    assert dw.free_services == ["Tubi"]
    assert dw.rent_buy_available is True

    # Local library cache should prevent hitting /library/sections again on second call
    await triage_engine.triage_batch([MediaQuery(title="Days of Heaven", year=1978)])
    assert mock_state.local_sections_hits == 1

    md = render_markdown(report)
    assert "Already on Plex (2)" in md
    assert "Included With Your Subscriptions (1)" in md
    assert "Add to Plex" in md
    assert "Could Not Match Title (1)" in md


async def test_ambiguous_remake_flagged_when_year_omitted(triage_engine: TriageEngine) -> None:
    report = await triage_engine.triage_batch([MediaQuery(title="The Thing")])
    item = report.add_to_plex[0]
    assert item.matched_year == 1982
    assert "The Thing (2011)" in item.ambiguous_candidates


async def test_graceful_fallback_when_local_plex_unreachable(
    triage_engine: TriageEngine, mock_state: MockPlexState
) -> None:
    mock_state.fail_local_plex = True
    report = await triage_engine.triage_batch(
        [MediaQuery(title="Portrait of a Lady on Fire", year=2019)]
    )
    assert report.warnings
    assert "Could not reach local Plex server" in report.warnings[0]
    assert report.summary.streaming == 1


async def test_watchlist_batch_dedup_and_partial_failure(
    triage_engine: TriageEngine, mock_state: MockPlexState
) -> None:
    mock_state.fail_watchlist_keys.add("rk-bad")
    res = await triage_engine.add_to_watchlist(["rk-portrait", "rk-portrait", "rk-bad"])
    assert res.added == ["rk-portrait"]
    assert len(res.failed) == 1
    assert res.failed[0].rating_key == "rk-bad"
    assert mock_state.watchlist_calls == ["rk-portrait", "rk-bad"]


async def test_overseerr_tmdb_resolution_and_statuses(
    triage_engine_with_overseerr: TriageEngine, mock_state: MockPlexState
) -> None:
    ok, msg = await triage_engine_with_overseerr.check_overseerr_status()
    assert ok is True
    assert "1.34.0" in msg

    mock_state.overseerr_existing_tmdb_ids.add(999)
    res = await triage_engine_with_overseerr.request_in_overseerr(
        [
            OverseerrRequestInput(rating_key="rk-dark-waters", media_type="movie", is_4k=True),
            OverseerrRequestInput(tmdb_id=999, media_type="tv", seasons=[1, 2]),
            OverseerrRequestInput(rating_key="rk-no-tmdb", media_type="movie"),
        ]
    )
    assert len(res.requested) == 1
    assert res.requested[0].tmdb_id == 552178
    assert res.requested[0].request_id == 42
    assert len(res.already_exists) == 1
    assert res.already_exists[0].tmdb_id == 999
    assert len(res.failed) == 1
    assert "Could not resolve TMDB ID" in (res.failed[0].error or "")
