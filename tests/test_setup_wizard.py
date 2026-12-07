"""Unit tests for the interactive setup wizard, file permissions, and MCP client installer."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import httpx
import pytest

from plex_triage.config import load_config
from plex_triage.models import HardwareProfileConfig, SubscriptionSpec
from plex_triage.setup_wizard import (
    build_mcp_server_entry,
    discover_plex_servers,
    install_mcp_client_config,
    plex_pin_login,
    write_config_files,
)


def test_write_config_files_permissions_and_roundtrip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for var in (
        "PLEX_URL",
        "PLEX_TOKEN",
        "OVERSEERR_URL",
        "OVERSEERR_API_KEY",
        "PLEX_ENV_FILE",
        "PLEX_TRIAGE_CONFIG",
        "PLEX_TRIAGE_SUBSCRIPTIONS",
        "PLEX_TRIAGE_COUNTRY",
        "PLEX_TRIAGE_LIBRARIES",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg_path, env_path = write_config_files(
        config_dir=tmp_path / "plex-triage",
        plex_url="http://192.0.2.50:32400",
        plex_token="tok-wizard-secret",
        country="gb",
        subscriptions=[SubscriptionSpec(name="Netflix", platforms=["netflix"])],
        plex_libraries=["Movies"],
        overseerr_url="http://192.0.2.50:5055",
        overseerr_api_key="ov-wizard-secret",
        hardware_profile=HardwareProfileConfig(
            default_mode="household",
            soft_max_gb=25.0,
            av1_hw_decode=True,
        ),
    )

    assert cfg_path.exists()
    assert env_path.exists()
    # Secrets must NEVER appear in config.yaml
    cfg_text = cfg_path.read_text(encoding="utf-8")
    assert "tok-wizard-secret" not in cfg_text
    assert "ov-wizard-secret" not in cfg_text

    if sys.platform != "win32":
        mode = stat.S_IMODE(env_path.stat().st_mode)
        assert mode == 0o600

    loaded = load_config(cfg_path)
    assert loaded.plex_url == "http://192.0.2.50:32400"
    assert loaded.plex_token.get_secret_value() == "tok-wizard-secret"
    assert loaded.overseerr_enabled is True
    assert loaded.country == "GB"
    assert loaded.plex_libraries == ["Movies"]
    assert loaded.subscription_names() == ["Netflix"]
    assert loaded.hardware_profile.default_mode == "household"
    assert loaded.hardware_profile.soft_max_gb == 25.0
    assert loaded.hardware_profile.av1_hw_decode is True


def test_install_mcp_client_config_merges_and_backs_up(tmp_path: Path) -> None:
    client_cfg = tmp_path / "claude_desktop_config.json"
    client_cfg.write_text(
        json.dumps({"mcpServers": {"existing-tool": {"command": "echo"}}}),
        encoding="utf-8",
    )

    entry = build_mcp_server_entry(tmp_path / "config.yaml")
    assert "PLEX_TOKEN" not in entry.get("env", {})

    ok, _ = install_mcp_client_config(client_cfg, entry)
    assert ok is True

    backup = tmp_path / "claude_desktop_config.json.bak"
    assert backup.exists()

    merged = json.loads(client_cfg.read_text(encoding="utf-8"))
    assert "existing-tool" in merged["mcpServers"]
    assert "plex-triage" in merged["mcpServers"]
    assert merged["mcpServers"]["plex-triage"]["env"]["PLEX_TRIAGE_CONFIG"].endswith("config.yaml")

    # Corrupt JSON must not be overwritten
    bad_cfg = tmp_path / "broken.json"
    bad_cfg.write_text("{not valid json", encoding="utf-8")
    ok_bad, msg_bad = install_mcp_client_config(bad_cfg, entry)
    assert ok_bad is False
    assert "Invalid JSON" in msg_bad
    assert bad_cfg.read_text(encoding="utf-8") == "{not valid json"


async def test_plex_pin_login_and_server_discovery() -> None:
    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.url.path == "/api/v2/pins" and request.method == "POST":
            return httpx.Response(201, json={"id": 12345, "code": "ABCD"})
        if request.url.path == "/api/v2/pins/12345" and request.method == "GET":
            poll_count += 1
            token = "pin-auth-token-xyz" if poll_count >= 2 else None
            return httpx.Response(200, json={"id": 12345, "code": "ABCD", "authToken": token})
        if request.url.path == "/api/v2/resources":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "Home Media Server",
                        "provides": "server",
                        "connections": [
                            {
                                "uri": "https://192-0-2-20.plex.direct:32400",
                                "address": "192.0.2.20",
                                "port": 32400,
                                "local": True,
                                "relay": False,
                            }
                        ],
                    }
                ],
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        token = await plex_pin_login(
            http_client=client, timeout_seconds=5, poll_interval=0.01, open_browser=False
        )
        assert token == "pin-auth-token-xyz"
        assert poll_count == 2

        servers = await discover_plex_servers(token, http_client=client)
        assert servers == [
            {"name": "Home Media Server", "url": "http://192.0.2.20:32400", "local": "True"}
        ]
