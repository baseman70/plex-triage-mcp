"""Unit tests for hardware-aware Plex media release picker."""

from __future__ import annotations

import pytest

from plex_triage.media_picker import (
    normalize_picker_mode,
    parse_release_entries,
    parse_size_gib,
    rank_media_releases,
    render_pick_markdown,
)
from plex_triage.models import HardwareProfileConfig, MediaReleaseInput


def test_parse_size_gib_and_entries() -> None:
    assert parse_size_gib("18.5 GiB") == pytest.approx(18.5)
    assert parse_size_gib("1024 MiB") == pytest.approx(1.0)
    assert parse_size_gib("1.0 TiB") == pytest.approx(1024.0)
    assert parse_size_gib(12.25) == pytest.approx(12.25)

    text = """
    # comment
    Movie.2024.2160p.BluRay.10bit.HDR.TrueHD.5.1.x265 | 19.4 GiB | group
    Movie.2024.1080p.WEB-DL.DDP5.1.H264\t6.2 GiB
    """
    parsed = parse_release_entries(text)
    assert len(parsed) == 2
    assert parsed[0].size == "19.4 GiB"
    assert parsed[1].size == "6.2 GiB"


def test_rank_home_theater_vs_household_and_all_client_alternative() -> None:
    items = [
        MediaReleaseInput(
            name="Example.2024.2160p.BluRay.10bit.DV.HDR.TrueHD.Atmos.7.1.x265",
            size="19.8 GiB",
        ),
        MediaReleaseInput(
            name="Example.2024.2160p.WEB-DL.10bit.DV.HDR.DDP5.1.Atmos.H.265",
            size="15.4 GiB",
        ),
        MediaReleaseInput(
            name="Example.2024.2160p.REMUX.HDR.TrueHD.7.1",
            size="68.0 GiB",
        ),
        MediaReleaseInput(
            name="Example.2024.2160p.UHD.BluRay.BDMV.BD66",
            size="61.0 GiB",
        ),
    ]

    # home_theater (and 'shield' alias) should prefer 19.8 GiB TrueHD Atmos encode under 30 GiB cap
    # and surface the 15.4 GiB DDP5.1 Atmos WEB-DL as the all-client alternative
    report = rank_media_releases(items, media_type="movie", mode="shield")
    assert report.mode == "home_theater"
    assert report.top_pick is not None
    assert "TrueHD.Atmos" in report.top_pick.name
    assert report.all_client_alternative is not None
    assert "DDP5.1" in report.all_client_alternative.name
    assert len(report.skipped) == 1
    assert "BDMV" in report.skipped[0].name

    # Oversized 68 GiB remux should rank below both under-cap encodes
    assert report.ranked[-1].name.endswith("TrueHD.7.1")

    # household mode should pick DDP5.1 Atmos directly as #1
    hh_report = rank_media_releases(items, media_type="movie", mode="household")
    assert hh_report.top_pick is not None
    assert "DDP5.1" in hh_report.top_pick.name

    md = render_pick_markdown(report)
    assert "#1 Top Pick" in md
    assert "Best All-Client Alternative" in md
    assert "Auto-Skipped" in md


def test_av1_hardware_decode_toggle() -> None:
    items = [
        MediaReleaseInput(
            name="Film.2025.2160p.WEB-DL.10bit.HDR.DDP5.1.AV1",
            size="11.5 GiB",
        ),
        MediaReleaseInput(
            name="Film.2025.1080p.WEB-DL.DDP5.1.H264",
            size="7.5 GiB",
        ),
    ]

    no_av1 = rank_media_releases(
        items, profile=HardwareProfileConfig(av1_hw_decode=False), media_type="movie"
    )
    assert no_av1.top_pick is not None
    assert "H264" in no_av1.top_pick.name
    av1_entry = next(r for r in no_av1.ranked if r.codec == "av1")
    assert any("AV1" in f for f in av1_entry.flags)

    with_av1 = rank_media_releases(
        items, profile=HardwareProfileConfig(av1_hw_decode=True), media_type="movie"
    )
    assert with_av1.top_pick is not None
    assert with_av1.top_pick.codec == "av1"


def test_season_pack_per_episode_math_and_wan_mode() -> None:
    items = [
        MediaReleaseInput(
            name="Great.Show.S01.2160p.BluRay.10bit.HDR.TrueHD.5.1.x265",
            size="36.0 GiB",
        ),
        MediaReleaseInput(
            name="Great.Show.S01.1080p.WEB-DL.DDP5.1.H265",
            size="16.0 GiB",
        ),
    ]

    season_rep = rank_media_releases(items, media_type="auto", episodes=10, mode="home_theater")
    assert season_rep.kind == "season"
    assert season_rep.episodes == 10
    assert season_rep.top_pick is not None
    assert "2160p" in season_rep.top_pick.name

    # In WAN mode, 3.6 GiB/ep + TrueHD triggers WAN penalties, favoring compact 1080p DDP5.1
    wan_rep = rank_media_releases(items, media_type="tv", episodes=10, mode="wan")
    assert wan_rep.top_pick is not None
    assert "1080p" in wan_rep.top_pick.name
    uhd_entry = next(r for r in wan_rep.ranked if r.resolution == "2160p")
    assert uhd_entry.breakdown.get("wan_bw") == -12.0

    with pytest.raises(ValueError, match="Unsupported picker mode"):
        normalize_picker_mode("unknown_mode")
