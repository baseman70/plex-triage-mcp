"""Interactive setup wizard (`plex-triage init`), MCP client installer, and `doctor` diagnostics."""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import shutil
import stat
import sys
import uuid
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import yaml
from pydantic import SecretStr

from plex_triage.config import (
    CANONICAL_PRESET_KEYS,
    DEFAULT_CONFIG_DIR,
    DEFAULT_CONFIG_FILE,
    DEFAULT_ENV_FILE,
    SUBSCRIPTION_PRESETS,
    TriageConfig,
    load_config,
)
from plex_triage.engine import TriageEngine
from plex_triage.models import HardwareProfileConfig, PickerMode, SubscriptionSpec

PLEX_TV_BASE = "https://plex.tv"
PLEX_AUTH_URL = "https://app.plex.tv/auth"


def detect_mcp_client_paths(home: Path | None = None) -> dict[str, Path]:
    """Return known MCP client config file paths for the current OS."""
    base = (home or Path.home()).expanduser()
    if sys.platform == "darwin":
        claude_path = base / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    elif sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", str(base / "AppData" / "Roaming")))
        claude_path = appdata / "Claude" / "claude_desktop_config.json"
    else:
        claude_path = base / ".config" / "Claude" / "claude_desktop_config.json"

    return {
        "claude": claude_path,
        "cursor": base / ".cursor" / "mcp.json",
        "antigravity": base / ".gemini" / "antigravity" / "mcp_config.json",
    }


def build_mcp_server_entry(config_file: Path, *, use_local_repo: Path | None = None) -> dict[str, Any]:
    """Build a portable, token-free mcpServers entry pointing to config.yaml."""
    cfg_str = str(config_file.expanduser().resolve())
    env_block = {"PLEX_TRIAGE_CONFIG": cfg_str}

    if use_local_repo is not None:
        return {
            "command": "uv",
            "args": ["run", "--directory", str(use_local_repo.resolve()), "plex-triage-mcp"],
            "env": env_block,
        }

    installed_bin = shutil.which("plex-triage-mcp")
    if installed_bin and ".venv" not in installed_bin:
        return {
            "command": installed_bin,
            "args": [],
            "env": env_block,
        }

    return {
        "command": "uvx",
        "args": ["plex-triage-mcp"],
        "env": env_block,
    }


def install_mcp_client_config(
    target_path: Path,
    server_entry: dict[str, Any],
    *,
    server_name: str = "plex-triage",
) -> tuple[bool, str]:
    """Safely merge `server_name` into an MCP client JSON config (with .bak backup)."""
    target = target_path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)

    data: dict[str, Any] = {}
    if target.exists():
        raw = target.read_text(encoding="utf-8").strip()
        if raw:
            try:
                loaded = json.loads(raw)
                if not isinstance(loaded, dict):
                    return False, f"Expected a JSON object in {target}, refusing to overwrite."
                data = loaded
            except json.JSONDecodeError as exc:
                return False, f"Invalid JSON in {target} ({exc}); refusing to overwrite."
        backup = target.with_suffix(target.suffix + ".bak")
        backup.write_text(raw, encoding="utf-8")

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return False, f"`mcpServers` in {target} is not a JSON object."

    servers[server_name] = server_entry
    target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True, f"Updated {target}"


def write_config_files(
    *,
    config_dir: Path,
    plex_url: str,
    plex_token: str,
    country: str,
    subscriptions: list[SubscriptionSpec],
    plex_libraries: list[str],
    overseerr_url: str = "",
    overseerr_api_key: str = "",
    hardware_profile: HardwareProfileConfig | None = None,
) -> tuple[Path, Path]:
    """Write secrets to plex.env (chmod 600) and preferences to config.yaml."""
    out_dir = config_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    env_path = out_dir / "plex.env"
    cfg_path = out_dir / "config.yaml"

    env_lines = [
        "# plex-triage-mcp credentials (chmod 600 — do not commit to git)",
        f'PLEX_URL="{plex_url}"',
        f'PLEX_TOKEN="{plex_token}"',
    ]
    if overseerr_url and overseerr_api_key:
        env_lines.extend(
            [
                f'OVERSEERR_URL="{overseerr_url}"',
                f'OVERSEERR_API_KEY="{overseerr_api_key}"',
            ]
        )
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    if sys.platform != "win32":
        os.chmod(env_path, 0o600)

    hw = hardware_profile or HardwareProfileConfig()
    yaml_doc: dict[str, Any] = {
        "country": country.upper(),
        "plex_env_path": str(env_path),
        "plex_libraries": plex_libraries,
        "subscriptions": [
            {"name": s.name, "platforms": s.platforms} for s in subscriptions
        ],
        "show_free_ad_supported_note": True,
        "cache_ttl_seconds": 300,
        "max_concurrency": 5,
        "hardware_profile": {
            "default_mode": hw.default_mode,
            "soft_max_gb": hw.soft_max_gb,
            "default_season_eps": hw.default_season_eps,
            "av1_hw_decode": hw.av1_hw_decode,
            "has_4k_hdr_tv": hw.has_4k_hdr_tv,
            "has_surround_avr": hw.has_surround_avr,
        },
    }
    cfg_path.write_text(
        "# plex-triage-mcp preferences (safe to edit; secrets live in plex.env)\n"
        + yaml.safe_dump(yaml_doc, sort_keys=False),
        encoding="utf-8",
    )
    return cfg_path, env_path


async def plex_pin_login(
    http_client: httpx.AsyncClient | None = None,
    *,
    timeout_seconds: int = 180,
    poll_interval: float = 2.0,
    open_browser: bool = True,
) -> str:
    """Authenticate with Plex.tv via official PIN OAuth flow and return authToken."""
    client_id = f"plex-triage-init-{uuid.uuid4().hex[:12]}"
    headers = {
        "X-Plex-Product": "plex-triage-mcp",
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Version": "0.2.0",
        "Accept": "application/json",
    }
    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(12.0))
    try:
        pin_resp = await client.post(
            f"{PLEX_TV_BASE}/api/v2/pins",
            params={"strong": "true"},
            headers=headers,
        )
        pin_resp.raise_for_status()
        pin_data = pin_resp.json()
        pin_id = pin_data["id"]
        pin_code = pin_data["code"]

        auth_query = urlencode(
            {
                "clientID": client_id,
                "code": pin_code,
                "context[device][product]": "plex-triage-mcp",
            }
        )
        auth_url = f"{PLEX_AUTH_URL}#?{auth_query}"
        print("\nSign in with Plex in your browser to authorize plex-triage-mcp:")
        print(f"  {auth_url}\n")
        if open_browser:
            webbrowser.open(auth_url)

        print("Waiting for Plex authorization (Ctrl+C to cancel)...")
        elapsed = 0.0
        while elapsed < timeout_seconds:
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval
            check_resp = await client.get(
                f"{PLEX_TV_BASE}/api/v2/pins/{pin_id}",
                params={"code": pin_code},
                headers=headers,
            )
            check_resp.raise_for_status()
            token = check_resp.json().get("authToken")
            if token:
                print("✅ Authorized with Plex!")
                return str(token)

        raise TimeoutError("Timed out waiting for Plex browser authorization.")
    finally:
        if own_client:
            await client.aclose()


async def discover_plex_servers(
    plex_token: str,
    http_client: httpx.AsyncClient | None = None,
) -> list[dict[str, str]]:
    """Query plex.tv/api/v2/resources to find local Plex Media Server URLs."""
    headers = {
        "X-Plex-Token": plex_token,
        "X-Plex-Client-Identifier": "plex-triage-init",
        "X-Plex-Product": "plex-triage-mcp",
        "Accept": "application/json",
    }
    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))
    try:
        resp = await client.get(
            f"{PLEX_TV_BASE}/api/v2/resources",
            params={"includeHttps": "1", "includeRelay": "0"},
            headers=headers,
        )
        resp.raise_for_status()
        servers: list[dict[str, str]] = []
        for resource in resp.json():
            if "server" not in str(resource.get("provides", "")):
                continue
            name = str(resource.get("name", "Plex Server"))
            connections = resource.get("connections", [])
            # Prefer local direct IP:port connections first
            local_conns = [c for c in connections if c.get("local") and not c.get("relay")]
            chosen = local_conns or connections
            for conn in chosen[:2]:
                uri = str(conn.get("uri") or "")
                addr = str(conn.get("address") or "")
                port = str(conn.get("port") or "32400")
                direct = f"http://{addr}:{port}" if addr and conn.get("local") else uri
                if direct:
                    servers.append({"name": name, "url": direct, "local": str(bool(conn.get("local")))})
                    break
        return servers
    except (httpx.HTTPError, ValueError):
        return []
    finally:
        if own_client:
            await client.aclose()


def _prompt(text: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{text}{suffix}: ").strip()
    return val if val else default


def _prompt_yes_no(text: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    val = input(f"{text} ({hint}): ").strip().lower()
    if not val:
        return default
    return val in {"y", "yes"}


async def run_init_wizard(
    *,
    config_dir: Path = DEFAULT_CONFIG_DIR,
    install_client: str | None = None,
    use_local_repo: Path | None = None,
) -> int:
    """Interactive setup wizard for plex-triage-mcp."""
    print("=== plex-triage-mcp Interactive Setup ===\n")

    # 1. Plex Auth
    print("Step 1/6: Plex Authentication")
    print("  1) Sign in via browser (Plex PIN OAuth — recommended, no manual token hunting)")
    print("  2) Paste an existing X-Plex-Token")
    auth_choice = _prompt("Choose option", "1")
    if auth_choice == "1":
        plex_token = await plex_pin_login()
    else:
        plex_token = getpass.getpass("Enter PLEX_TOKEN (input hidden): ").strip()
        if not plex_token:
            print("Error: PLEX_TOKEN is required.", file=sys.stderr)
            return 1

    # 2. Local Plex Server
    print("\nStep 2/6: Local Plex Media Server (optional — press Enter to skip for streaming-only)")
    discovered = await discover_plex_servers(plex_token)
    plex_url = ""
    if discovered:
        print("Detected Plex servers on your account:")
        for idx, srv in enumerate(discovered, start=1):
            print(f"  {idx}) {srv['name']} — {srv['url']}")
        print("  0) Enter a custom URL or skip")
        sel = _prompt("Select server number", "1")
        if sel.isdigit() and 1 <= int(sel) <= len(discovered):
            plex_url = discovered[int(sel) - 1]["url"]
    if not plex_url:
        plex_url = _prompt("Local Plex URL (e.g. http://192.168.1.50:32400, or blank to skip)", "")

    # 3. Verify local Plex & choose libraries
    plex_libraries: list[str] = []
    if plex_url:
        probe_cfg = TriageConfig(plex_url=plex_url, plex_token=SecretStr(plex_token))
        async with TriageEngine(probe_cfg) as engine:
            libs, warn = await engine.list_libraries(force_refresh=True)
        if warn:
            print(f"⚠️  {warn}")
        elif libs:
            print(f"\nConnected to Plex! Found {len(libs)} movie/TV libraries:")
            for idx, lib in enumerate(libs, start=1):
                print(f"  {idx}) {lib.title} ({lib.media_type}, {lib.item_count} items)")
            raw_libs = _prompt(
                "Library numbers to include (comma-separated, or Enter for all)", ""
            )
            if raw_libs:
                for tok in raw_libs.split(","):
                    tok = tok.strip()
                    if tok.isdigit() and 1 <= int(tok) <= len(libs):
                        plex_libraries.append(libs[int(tok) - 1].title)

    # 4. Country & Streaming Subscriptions
    print("\nStep 3/6: Country & Streaming Subscriptions")
    country = _prompt("ISO country code", "US").upper()
    print("Available streaming presets:")
    for idx, key in enumerate(CANONICAL_PRESET_KEYS, start=1):
        spec = SUBSCRIPTION_PRESETS[key]
        print(f"  {idx:2d}) {spec.name} ({key})")
    raw_subs = _prompt(
        "Select subscriptions by number or slug (comma-separated)", "1,2,3,4"
    )
    subscriptions: list[SubscriptionSpec] = []
    seen_names: set[str] = set()
    for tok in raw_subs.split(","):
        tok = tok.strip()
        if not tok:
            continue
        spec: SubscriptionSpec | None = None
        if tok.isdigit() and 1 <= int(tok) <= len(CANONICAL_PRESET_KEYS):
            spec = SUBSCRIPTION_PRESETS[CANONICAL_PRESET_KEYS[int(tok) - 1]]
        else:
            spec = SUBSCRIPTION_PRESETS.get(tok.lower()) or SubscriptionSpec(
                name=tok, platforms=[tok.lower()]
            )
        if spec.name not in seen_names:
            seen_names.add(spec.name)
            subscriptions.append(spec)

    # 5. Optional Overseerr / Jellyseerr
    print("\nStep 4/6: Optional Overseerr / Jellyseerr Integration")
    overseerr_url = ""
    overseerr_api_key = ""
    if _prompt_yes_no("Configure Overseerr or Jellyseerr for 'Add to Plex' requests?", False):
        overseerr_url = _prompt("Overseerr/Jellyseerr URL (e.g. http://192.168.1.50:5055)")
        overseerr_api_key = getpass.getpass("Enter Overseerr/Jellyseerr API key (hidden): ").strip()
        if overseerr_url and overseerr_api_key:
            test_cfg = TriageConfig(
                plex_token=SecretStr(plex_token),
                overseerr_url=overseerr_url,
                overseerr_api_key=SecretStr(overseerr_api_key),
            )
            async with TriageEngine(test_cfg) as engine:
                ok, msg = await engine.check_overseerr_status()
            print(f"  {'✅' if ok else '⚠️ '} Overseerr check: {msg}")

    # 5b. Hardware Profile for Media Release Picker
    print("\nStep 5/6: Plex Hardware Profile (for ranking video file encodes)")
    print("  1) home_theater — Shield / HTPC + 4K HDR/DV TV + 5.1/7.1 AVR (lossless audio passthrough)")
    print("  2) household    — Mixed Apple TV / Smart TVs (DDP/AC3 Direct Play across all clients)")
    print("  3) wan          — Remote / mobile streaming (compact bitrate)")
    mode_choice = _prompt("Default playback mode", "1")
    mode_map: dict[str, PickerMode] = {"1": "home_theater", "2": "household", "3": "wan"}
    default_mode: PickerMode = mode_map.get(mode_choice, "home_theater")
    av1_hw = _prompt_yes_no(
        "Does your Plex server/primary client support hardware AV1 decoding?", False
    )
    raw_cap = _prompt("Soft storage size cap per movie/pack in GiB", "30")
    try:
        soft_max_gb = max(1.0, float(raw_cap))
    except ValueError:
        soft_max_gb = 30.0
    hw_profile = HardwareProfileConfig(
        default_mode=default_mode,
        soft_max_gb=soft_max_gb,
        av1_hw_decode=av1_hw,
    )

    cfg_path, env_path = write_config_files(
        config_dir=config_dir,
        plex_url=plex_url,
        plex_token=plex_token,
        country=country,
        subscriptions=subscriptions,
        plex_libraries=plex_libraries,
        overseerr_url=overseerr_url,
        overseerr_api_key=overseerr_api_key,
        hardware_profile=hw_profile,
    )
    print("\nSaved configuration:")
    print(f"  - Preferences: {cfg_path}")
    print(f"  - Credentials: {env_path} (chmod 600)")

    # 6. Install into MCP clients
    print("\nStep 6/6: MCP Client Configuration")
    server_entry = build_mcp_server_entry(cfg_path, use_local_repo=use_local_repo)
    client_paths = detect_mcp_client_paths()

    targets_to_install: list[str] = []
    if install_client:
        targets_to_install = (
            list(client_paths.keys()) if install_client == "all" else [install_client]
        )
    else:
        for name, path in client_paths.items():
            exists_note = "found" if path.parent.exists() else "directory not found"
            if _prompt_yes_no(f"Register plex-triage in {name.title()} ({path} — {exists_note})?", False):
                targets_to_install.append(name)

    for name in targets_to_install:
        path = client_paths.get(name)
        if not path:
            print(f"⚠️  Unknown client '{name}'")
            continue
        ok, msg = install_mcp_client_config(path, server_entry)
        print(f"  {'✅' if ok else '⚠️ '} {name.title()}: {msg}")

    print("\nManual MCP config snippet (no tokens stored in JSON):")
    print(json.dumps({"mcpServers": {"plex-triage": server_entry}}, indent=2))
    print("\nRun `plex-triage doctor` anytime to verify connectivity.")
    return 0


async def run_doctor(config_path: Path | None = None) -> int:
    """Verify config, file permissions, Plex connectivity, Discover auth, and Overseerr."""
    print("=== plex-triage-mcp Doctor ===\n")
    ok_all = True

    try:
        cfg = load_config(config_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"❌ Config load failed: {exc}")
        return 1

    pub = cfg.public_dict()
    print(f"Country:       {pub['country']}")
    print(f"Subscriptions: {', '.join(s['name'] for s in pub['subscriptions'])}")
    print(f"Plex server:   {pub['plex_server_host']}")
    print(f"Plex token:    {'configured' if pub['plex_token_configured'] else 'MISSING'}")
    print(f"Overseerr:     {pub['overseerr_host'] if pub['overseerr_configured'] else 'not configured'}")
    hw = pub["hardware_profile"]
    print(
        f"Media picker:  mode={hw['default_mode']} · cap={hw['soft_max_gb']:.0f} GiB · "
        f"AV1 HW decode={'yes' if hw['av1_hw_decode'] else 'no'}"
    )

    # Check default plex.env permissions if present
    env_file = Path(os.environ.get("PLEX_ENV_FILE") or DEFAULT_ENV_FILE).expanduser()
    if env_file.exists() and sys.platform != "win32":
        mode = stat.S_IMODE(env_file.stat().st_mode)
        if mode & 0o077:
            print(f"⚠️  {env_file} has loose permissions ({oct(mode)}). Run: chmod 600 {env_file}")
        else:
            print(f"✅ Credentials file permissions OK ({oct(mode)}): {env_file}")

    if not pub["plex_token_configured"]:
        print("❌ PLEX_TOKEN is missing. Run `plex-triage init` or set PLEX_TOKEN.")
        return 1

    async with TriageEngine(cfg) as engine:
        # 1. Local Plex
        if cfg.plex_url:
            libs, warn = await engine.list_libraries(force_refresh=True)
            if warn:
                print(f"⚠️  Local Plex: {warn}")
                ok_all = False
            else:
                summary = ", ".join(f"{lib.title} ({lib.item_count})" for lib in libs)
                print(f"✅ Local Plex reachable — libraries: {summary or 'none matched filter'}")
        else:
            print("ℹ️  Local Plex: skipped (PLEX_URL not set; streaming-only mode)")

        # 2. Plex Discover
        try:
            cands = await engine.search_candidates("The Matrix", year=1999, media_type="movie", limit=1)
            if cands:
                print(f"✅ Plex Discover auth OK (matched '{cands[0].title} ({cands[0].year})')")
            else:
                print("⚠️  Plex Discover reachable, but test query returned no results.")
                ok_all = False
        except (httpx.HTTPError, ValueError) as exc:
            print(f"❌ Plex Discover failed: {exc}")
            ok_all = False

        # 3. Overseerr
        if cfg.overseerr_enabled:
            ov_ok, ov_msg = await engine.check_overseerr_status()
            print(f"{'✅' if ov_ok else '❌'} Overseerr/Jellyseerr: {ov_msg}")
            if not ov_ok:
                ok_all = False

    # 4. MCP client status
    print("\nDetected MCP client configs:")
    for name, path in detect_mcp_client_paths().items():
        if not path.exists():
            print(f"  - {name.title()}: not installed ({path})")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            registered = "plex-triage" in (data.get("mcpServers") or {})
            status = "✅ registered" if registered else "⚪ not registered"
        except (OSError, json.JSONDecodeError, ValueError):
            status = "⚠️  unreadable JSON"
        print(f"  - {name.title()}: {status} ({path})")

    return 0 if ok_all else 1


def print_mcp_config_snippet(
    config_file: Path | None = None,
    use_local_repo: Path | None = None,
) -> int:
    """Print a ready-to-paste MCP client JSON config block."""
    cfg_path = config_file or DEFAULT_CONFIG_FILE
    entry = build_mcp_server_entry(cfg_path, use_local_repo=use_local_repo)
    print(json.dumps({"mcpServers": {"plex-triage": entry}}, indent=2))
    return 0
