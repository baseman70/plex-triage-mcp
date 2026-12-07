"""End-to-end MCP protocol contract tests using MCP SDK v2 in-process Client."""

from __future__ import annotations

import json

from mcp import Client

from plex_triage.engine import TriageEngine
from plex_triage.mcp_server import create_server
from tests.conftest import MockPlexState


async def test_mcp_tools_resources_and_prompts_without_overseerr(
    triage_engine: TriageEngine, mock_state: MockPlexState
) -> None:
    server = create_server(injected_engine=triage_engine)

    async with Client(server) as client:
        # 1. Tool discovery & read/write annotations (Overseerr tool absent when unconfigured)
        tools_res = await client.list_tools()
        tools_by_name = {t.name: t for t in tools_res.tools}
        assert set(tools_by_name) == {
            "triage_titles",
            "search_candidates",
            "list_plex_libraries",
            "rank_media_releases",
            "add_to_plex_watchlist",
        }
        assert tools_by_name["triage_titles"].annotations is not None
        assert tools_by_name["triage_titles"].annotations.read_only_hint is True
        assert tools_by_name["rank_media_releases"].annotations is not None
        assert tools_by_name["rank_media_releases"].annotations.read_only_hint is True
        assert tools_by_name["add_to_plex_watchlist"].annotations is not None
        assert tools_by_name["add_to_plex_watchlist"].annotations.read_only_hint is False

        # 2. list_plex_libraries
        lib_res = await client.call_tool("list_plex_libraries", {})
        assert not lib_res.is_error
        lib_data = lib_res.structured_content or json.loads(lib_res.content[0].text)
        assert [lib["title"] for lib in lib_data["libraries"]] == ["Movies", "TV Shows"]

        # 3. search_candidates
        search_res = await client.call_tool(
            "search_candidates", {"query": "The Thing", "media_type": "movie", "limit": 5}
        )
        assert not search_res.is_error
        search_data = search_res.structured_content or json.loads(search_res.content[0].text)
        assert [c["year"] for c in search_data["candidates"]] == [1982, 2011]

        # 4. triage_titles
        triage_res = await client.call_tool(
            "triage_titles",
            {
                "items": [
                    {"title": "Days of Heaven", "year": 1978, "media_type": "movie"},
                    {"title": "Portrait of a Lady on Fire", "year": 2019, "media_type": "movie"},
                ]
            },
        )
        assert not triage_res.is_error
        triage_data = triage_res.structured_content or json.loads(triage_res.content[0].text)
        assert triage_data["summary"] == {
            "total": 2,
            "on_plex": 1,
            "streaming": 1,
            "add_to_plex": 0,
            "not_found": 0,
        }

        # 5. add_to_plex_watchlist
        wl_res = await client.call_tool(
            "add_to_plex_watchlist", {"rating_keys": ["rk-portrait"]}
        )
        assert not wl_res.is_error
        wl_data = wl_res.structured_content or json.loads(wl_res.content[0].text)
        assert wl_data["added"] == ["rk-portrait"]
        assert wl_data["failed"] == []
        assert mock_state.watchlist_calls == ["rk-portrait"]

        # 5b. rank_media_releases
        pick_res = await client.call_tool(
            "rank_media_releases",
            {
                "media_type": "movie",
                "items": [
                    {
                        "name": "Example.2024.2160p.BluRay.10bit.DV.HDR.TrueHD.Atmos.7.1.x265",
                        "size": "19.5 GiB",
                    },
                    {
                        "name": "Example.2024.2160p.WEB-DL.10bit.DV.HDR.DDP5.1.Atmos.H265",
                        "size": "14.8 GiB",
                    },
                    {
                        "name": "Example.2024.BDMV.BD50",
                        "size": "44.0 GiB",
                    },
                ],
            },
        )
        assert not pick_res.is_error
        pick_data = pick_res.structured_content or json.loads(pick_res.content[0].text)
        assert "TrueHD.Atmos" in pick_data["top_pick"]["name"]
        assert "DDP5.1" in pick_data["all_client_alternative"]["name"]
        assert len(pick_data["skipped"]) == 1

        # 6. Resource: plex-triage://config must NOT leak token and includes hardware_profile
        res_out = await client.read_resource("plex-triage://config")
        raw_cfg = res_out.contents[0].text
        assert "super-secret-test-token" not in raw_cfg
        cfg_data = json.loads(raw_cfg)
        assert cfg_data["country"] == "US"
        assert cfg_data["plex_token_configured"] is True
        assert cfg_data["overseerr_configured"] is False
        assert cfg_data["hardware_profile"]["default_mode"] == "home_theater"

        # 7. Prompts: triage_list & pick_best_release
        prompt_res = await client.get_prompt("triage_list", {"source_notes": "Dune 2"})
        assert "triage_titles" in prompt_res.messages[0].content.text
        assert "Dune 2" in prompt_res.messages[0].content.text

        pick_prompt = await client.get_prompt("pick_best_release", {"source_notes": "4K list"})
        assert "rank_media_releases" in pick_prompt.messages[0].content.text
        assert "4K list" in pick_prompt.messages[0].content.text


async def test_mcp_overseerr_tool_registered_and_executes(
    triage_engine_with_overseerr: TriageEngine, mock_state: MockPlexState
) -> None:
    server = create_server(injected_engine=triage_engine_with_overseerr)

    async with Client(server) as client:
        tools_res = await client.list_tools()
        tools_by_name = {t.name: t for t in tools_res.tools}
        assert "request_in_overseerr" in tools_by_name
        assert tools_by_name["request_in_overseerr"].annotations is not None
        assert tools_by_name["request_in_overseerr"].annotations.read_only_hint is False

        req_res = await client.call_tool(
            "request_in_overseerr",
            {"items": [{"rating_key": "rk-dark-waters", "media_type": "movie", "is_4k": False}]},
        )
        assert not req_res.is_error
        data = req_res.structured_content or json.loads(req_res.content[0].text)
        assert len(data["requested"]) == 1
        assert data["requested"][0]["tmdb_id"] == 552178
        assert mock_state.overseerr_requests[0]["mediaId"] == 552178

        # Verify Overseerr API key is never exposed via resource
        res_out = await client.read_resource("plex-triage://config")
        raw_cfg = res_out.contents[0].text
        assert "super-secret-overseerr-key" not in raw_cfg
        assert json.loads(raw_cfg)["overseerr_configured"] is True
