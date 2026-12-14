# plex-triage-mcp

[![CI](https://github.com/baseman70/plex-triage-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/baseman70/plex-triage-mcp/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/plex-triage-mcp.svg)](https://pypi.org/project/plex-triage-mcp/)
[![Python versions](https://img.shields.io/pypi/pyversions/plex-triage-mcp.svg)](https://pypi.org/project/plex-triage-mcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

An **MCP server** and **CLI** that triages movie and TV lists (handwritten notes, screenshots, podcast recs, Letterboxd lists) and picks the best video file encodes for your Plex hardware:

1. **Your local Plex Media Server** — checks which titles are already in your library (with library name and resolution)
2. **Live streaming availability via Plex Discover** — finds titles included with your active streaming subscriptions (with direct watch links)
3. **Plex Universal Watchlist** — adds matched titles to your Watchlist (synced across Shield, Apple TV, mobile, and web)
4. **Optional Overseerr / Jellyseerr** — requests missing *"Add to Plex"* titles with automatic TMDB ID resolution
5. **Hardware-Aware Media Release Picker** — drops a screenshot or pasted list of video encodes and ranks them for Direct Play compatibility, HDR/audio quality, and storage efficiency against your specific Plex server & clients

**One token, zero extra streaming API keys.** Everything uses your Plex account token (via built-in browser PIN login or `PLEX_TOKEN`) — no TMDB key, no JustWatch scraping, and no paid streaming API subscription required.

---

## Screenshots

### Handwritten Movie List → 3-Bucket Triage & Plex Watchlist
![Handwritten movie list triaged across local Plex, streaming subscriptions, and Plex Watchlist](https://raw.githubusercontent.com/baseman70/plex-triage-mcp/main/docs/images/triage-before-after.png)

### Hardware-Aware Media Release Picker (`rank_media_releases` / `plex-triage pick`)
![Hardware-aware Plex media release ranking showing top pick, all-client alternative, storage cap, and AV1 flags](https://raw.githubusercontent.com/baseman70/plex-triage-mcp/main/docs/images/media-picker-demo.png)

---

## Features

- **Interactive installer & setup wizard (`plex-triage init`):** Signs in via official Plex browser PIN OAuth, auto-discovers your local Plex server and libraries, configures subscriptions, optional Overseerr/Jellyseerr, and your hardware profile, saves secrets to `chmod 600` `~/.config/plex-triage/plex.env`, and safely registers `plex-triage` in Claude Desktop, Cursor, or Antigravity (never writing tokens into client JSON files).
- **Self-check diagnostics (`plex-triage doctor`):** Verifies config permissions, local Plex reachability, Plex Discover auth, Overseerr connectivity, hardware profile, and MCP client registration.
- **Pick the best encode for your Plex setup (`rank_media_releases` / `plex-triage pick`):**
  - Scores resolution, Dolby Vision / HDR10 fallback, codec hardware decode (penalizes AV1 when `av1_hw_decode: false`), lossless vs. all-client audio (`home_theater` vs. `household` vs. `wan`), per-episode bitrate sweet spots, and soft GiB storage caps.
  - Auto-skips unplayable disc folders (`BDMV`, `ISO`, `VIDEO_TS`) and `CAM`/`TS` captures, flags Dolby Vision Profile 5 / PGS subtitle burn-in risks, and surfaces an **All-Client Alternative** when the #1 AVR pick uses TrueHD/DTS-HD.
- **Async & fast:** Concurrent Plex Discover lookups (bounded semaphore) + 5-minute TTL-cached local Plex library index.
- **Smart channel add-on filtering:** Ignores `"HBO Max via Prime Video"` upsell bundles so you don't get false positives.
- **Safe MCP design (SDK v2):** Read-only tools (`triage_titles`, `search_candidates`, `list_plex_libraries`, `rank_media_releases`) are strictly separated from write tools (`add_to_plex_watchlist`, optional `request_in_overseerr`), plus built-in `triage_list` and `pick_best_release` prompts and a sanitized `plex-triage://config` resource.

---

## Quick Start (2 Commands)

Install with [`uv`](https://docs.astral.sh/uv/) and run the interactive setup wizard:

```bash
uv tool install plex-triage-mcp
plex-triage init
```

Or run from a local checkout:

```bash
git clone https://github.com/baseman70/plex-triage-mcp.git
cd plex-triage-mcp
uv run plex-triage init --local-repo .
```

Then verify everything works:

```bash
plex-triage doctor
```

---

## Manual MCP Client Setup

If you prefer configuring your MCP client manually (without `plex-triage init`), add this to Claude Desktop, Cursor, or Antigravity:

```json
{
  "mcpServers": {
    "plex-triage": {
      "command": "uvx",
      "args": ["plex-triage-mcp"],
      "env": {
        "PLEX_URL": "http://192.168.1.50:32400",
        "PLEX_TOKEN": "your-plex-token",
        "PLEX_TRIAGE_SUBSCRIPTIONS": "netflix,max,prime-video,apple-tv",
        "PLEX_TRIAGE_COUNTRY": "US"
      }
    }
  }
}
```

Or point to the config file generated by `plex-triage init` (recommended — keeps all tokens out of client JSON):

```json
{
  "mcpServers": {
    "plex-triage": {
      "command": "uvx",
      "args": ["plex-triage-mcp"],
      "env": {
        "PLEX_TRIAGE_CONFIG": "~/.config/plex-triage/config.yaml"
      }
    }
  }
}
```

You can print the exact snippet for your machine anytime with `plex-triage mcp-config`.

---

## Configuration

| Environment Variable | Description | Default |
| :--- | :--- | :--- |
| `PLEX_URL` | Local Plex Media Server URL (optional — omit for streaming-only mode) | *(empty)* |
| `PLEX_TOKEN` | Plex account token (required for triage/Watchlist; not required for offline `pick`) | *(required)* |
| `PLEX_ENV_FILE` | Optional `chmod 600` env file with `PLEX_URL`, `PLEX_TOKEN`, `OVERSEERR_*` | `~/.config/plex-triage/plex.env` |
| `PLEX_TRIAGE_CONFIG` | Optional YAML config path (see [examples/config.example.yaml](examples/config.example.yaml)) | `~/.config/plex-triage/config.yaml` |
| `PLEX_TRIAGE_COUNTRY` | ISO 3166-1 country code for streaming availability | `US` |
| `PLEX_TRIAGE_SUBSCRIPTIONS` | Comma-separated presets (`netflix`, `max`, `prime-video`, `apple-tv`, `disney-plus`, `hulu`, `peacock`, `paramount-plus`, `criterion`, `mubi`, `shudder`, `amc-plus`, `mgm-plus`, `starz`) or custom Plex platform slugs | `netflix,max,prime-video,apple-tv` |
| `PLEX_TRIAGE_LIBRARIES` | Comma-separated local Plex library names to index (empty = all movie & TV libraries) | *(all)* |
| `OVERSEERR_URL` / `JELLYSEERR_URL` | Optional Overseerr or Jellyseerr base URL (enables `request_in_overseerr`) | *(empty)* |
| `OVERSEERR_API_KEY` / `JELLYSEERR_API_KEY` | Optional Overseerr or Jellyseerr API key | *(empty)* |
| `PLEX_TRIAGE_PICKER_MODE` | Default media picker mode (`home_theater`, `household`, `wan`) | `home_theater` |
| `PLEX_TRIAGE_SOFT_MAX_GB` | Soft storage size cap in GiB for media release ranking | `30.0` |
| `PLEX_TRIAGE_AV1_HW_DECODE` | Whether your server/clients have hardware AV1 decode (`true`/`false`) | `false` |
| `PLEX_TRIAGE_CACHE_TTL` | Local library cache TTL in seconds | `300` |
| `PLEX_TRIAGE_CONCURRENCY` | Max concurrent Plex Discover / Overseerr requests | `5` |

---

## MCP Tools, Resources & Prompts

| Primitive | Type | Mode | Purpose |
| :--- | :--- | :---: | :--- |
| `triage_titles` | Tool | Read-only | Batch-triage titles into `on_plex`, `streaming`, `add_to_plex`, and `not_found` |
| `search_candidates` | Tool | Read-only | Disambiguate remakes, documentaries, or movie vs. TV collisions |
| `list_plex_libraries` | Tool | Read-only | Inspect indexed local Plex sections and item counts |
| `rank_media_releases` | Tool | Read-only | Score & rank video file encodes against your Plex hardware profile (Direct Play, HDR, audio, GiB efficiency) |
| `add_to_plex_watchlist` | Tool | Write | Push Discover `rating_key`s to your Plex Universal Watchlist |
| `request_in_overseerr` | Tool *(optional)* | Write | Request *"Add to Plex"* items in Overseerr / Jellyseerr (auto-resolves TMDB IDs from Plex Discover) |
| `plex-triage://config` | Resource | Read-only | Exposes sanitized config & hardware profile (never tokens or API keys) to the LLM |
| `triage_list` | Prompt | — | End-to-end prompt for transcribing photos/notes, disambiguating, and triaging |
| `pick_best_release` | Prompt | — | End-to-end prompt for extracting release rows from a screenshot and picking the best encode for your Plex setup |

---

## CLI Usage

```bash
# Interactive setup wizard & diagnostics
plex-triage init
plex-triage doctor
plex-triage mcp-config

# Pipe a plain-text movie/TV list (one title per line, optional release year)
printf "Days of Heaven (1978)\nPortrait of a Lady on Fire (2019)\nDark Waters (2019)\n" \
  | plex-triage

# Rank video file encodes for your Plex hardware setup
plex-triage pick --type movie --mode home_theater <<'EOF'
Example.Movie.2024.2160p.BluRay.10bit.DV.HDR.TrueHD.Atmos.7.1.x265 | 19.4 GiB
Example.Movie.2024.2160p.WEB-DL.DDP5.1.Atmos.H.265 | 15.2 GiB
Example.Movie.2024.2160p.AV1.10bit.HDR.DDP5.1 | 9.8 GiB
Example.Movie.2024.2160p.REMUX.TrueHD.7.1 | 68.5 GiB
EOF

# JSON input + push streaming matches to Plex Watchlist + request missing in Overseerr
plex-triage --add-plex-watchlist streaming --request-overseerr missing <<'EOF'
[
  {"title": "25th Hour", "year": 2002, "media_type": "movie"},
  {"title": "Dark Waters", "year": 2019, "media_type": "movie"},
  {"title": "Crystal Lake", "year": 2026, "media_type": "tv"}
]
EOF
```

---

## Development

```bash
uv sync --group dev
uv run pytest -v
uv run ruff check src tests
uv build
```

### Caveat
Plex Discover (`discover.provider.plex.tv`) is an unofficial Plex API without a formal SLA. Response shapes and platform slugs may change over time; PRs are welcome.

## License
MIT
