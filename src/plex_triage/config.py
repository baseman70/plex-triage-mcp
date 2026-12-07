"""Configuration loading for plex-triage-mcp (environment variables + optional YAML)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, SecretStr

from plex_triage.models import HardwareProfileConfig, SubscriptionSpec

DEFAULT_CONFIG_DIR = Path("~/.config/plex-triage")
DEFAULT_CONFIG_FILE = DEFAULT_CONFIG_DIR / "config.yaml"
DEFAULT_ENV_FILE = DEFAULT_CONFIG_DIR / "plex.env"

# Built-in presets for zero-YAML setup via PLEX_TRIAGE_SUBSCRIPTIONS="netflix,max,prime-video,apple-tv"
SUBSCRIPTION_PRESETS: dict[str, SubscriptionSpec] = {
    "netflix": SubscriptionSpec(name="Netflix", platforms=["netflix", "netflix-basic-with-ads"]),
    "max": SubscriptionSpec(name="HBO Max", platforms=["max", "hbo-max"]),
    "hbo-max": SubscriptionSpec(name="HBO Max", platforms=["max", "hbo-max"]),
    "prime-video": SubscriptionSpec(
        name="Prime Video", platforms=["amazon-prime-video", "prime-video"]
    ),
    "prime": SubscriptionSpec(name="Prime Video", platforms=["amazon-prime-video", "prime-video"]),
    "apple-tv": SubscriptionSpec(name="Apple TV", platforms=["appletv", "apple-tv-plus"]),
    "appletv": SubscriptionSpec(name="Apple TV", platforms=["appletv", "apple-tv-plus"]),
    "disney-plus": SubscriptionSpec(name="Disney+", platforms=["disney-plus", "disneyplus"]),
    "disney+": SubscriptionSpec(name="Disney+", platforms=["disney-plus", "disneyplus"]),
    "hulu": SubscriptionSpec(name="Hulu", platforms=["hulu"]),
    "peacock": SubscriptionSpec(name="Peacock", platforms=["peacock", "peacock-premium"]),
    "paramount-plus": SubscriptionSpec(
        name="Paramount+", platforms=["paramount-plus", "paramountplus"]
    ),
    "paramount+": SubscriptionSpec(
        name="Paramount+", platforms=["paramount-plus", "paramountplus"]
    ),
    "criterion": SubscriptionSpec(
        name="Criterion Channel", platforms=["criterion-channel", "criterion"]
    ),
    "mubi": SubscriptionSpec(name="MUBI", platforms=["mubi"]),
    "shudder": SubscriptionSpec(name="Shudder", platforms=["shudder"]),
    "amc-plus": SubscriptionSpec(name="AMC+", platforms=["amc-plus", "amcplus"]),
    "mgm-plus": SubscriptionSpec(name="MGM+", platforms=["mgm-plus", "mgmplus"]),
    "starz": SubscriptionSpec(name="STARZ", platforms=["starz"]),
}

CANONICAL_PRESET_KEYS: list[str] = [
    "netflix",
    "max",
    "prime-video",
    "apple-tv",
    "disney-plus",
    "hulu",
    "peacock",
    "paramount-plus",
    "criterion",
    "mubi",
    "shudder",
    "amc-plus",
    "mgm-plus",
    "starz",
]

DEFAULT_SUBSCRIPTIONS = [
    SUBSCRIPTION_PRESETS["netflix"],
    SUBSCRIPTION_PRESETS["max"],
    SUBSCRIPTION_PRESETS["prime-video"],
    SUBSCRIPTION_PRESETS["apple-tv"],
]


def _parse_env_file(path: Path) -> dict[str, str]:
    expanded = path.expanduser()
    if not expanded.exists():
        return {}
    out: dict[str, str] = {}
    for line in expanded.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        out[key.strip()] = val.strip().strip('"').strip("'")
    return out


def _parse_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _subscriptions_from_csv(raw: str) -> list[SubscriptionSpec]:
    specs: list[SubscriptionSpec] = []
    seen_names: set[str] = set()
    for token in _parse_csv(raw):
        key = token.lower()
        spec = SUBSCRIPTION_PRESETS.get(key)
        if spec is None:
            spec = SubscriptionSpec(name=token, platforms=[key])
        if spec.name not in seen_names:
            seen_names.add(spec.name)
            specs.append(spec)
    return specs


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _host_display(url: str) -> str:
    if not url:
        return "(not configured)"
    parsed = urlparse(url)
    return parsed.netloc or "(configured)"


class TriageConfig(BaseModel):
    """Runtime configuration for plex-triage-mcp."""

    plex_url: str = Field(default="", description="Local Plex Media Server base URL.")
    plex_token: SecretStr = Field(default=SecretStr(""), description="Plex auth token.")
    overseerr_url: str = Field(
        default="", description="Optional Overseerr or Jellyseerr base URL."
    )
    overseerr_api_key: SecretStr = Field(
        default=SecretStr(""), description="Optional Overseerr or Jellyseerr API key."
    )
    country: str = Field(default="US", description="ISO 3166-1 alpha-2 country code.")
    plex_libraries: list[str] = Field(
        default_factory=list,
        description="Local Plex library names to index (empty = all movie/TV libraries).",
    )
    subscriptions: list[SubscriptionSpec] = Field(
        default_factory=lambda: list(DEFAULT_SUBSCRIPTIONS),
        description="Active streaming subscriptions to match against Plex Discover.",
    )
    show_free_ad_supported_note: bool = True
    cache_ttl_seconds: int = Field(default=300, ge=0)
    max_concurrency: int = Field(default=5, ge=1, le=20)
    client_identifier: str = "plex-triage-mcp"
    default_reminders_list: str = "Movie Night"
    hardware_profile: HardwareProfileConfig = Field(
        default_factory=HardwareProfileConfig,
        description="Plex server & client hardware profile for ranking media releases.",
    )

    @property
    def overseerr_enabled(self) -> bool:
        return bool(self.overseerr_url and self.overseerr_api_key.get_secret_value())

    def platform_map(self) -> dict[str, str]:
        """Map lowercase Plex Discover platform slugs to canonical display names."""
        mapping: dict[str, str] = {}
        for sub in self.subscriptions:
            for plat in sub.platforms:
                mapping[plat.lower()] = sub.name
        return mapping

    def subscription_names(self) -> list[str]:
        return [sub.name for sub in self.subscriptions]

    def plex_headers(self) -> dict[str, str]:
        token = self.plex_token.get_secret_value()
        if not token:
            raise ValueError(
                "PLEX_TOKEN is not configured. Run `plex-triage init` or set PLEX_TOKEN."
            )
        return {
            "X-Plex-Token": token,
            "X-Plex-Client-Identifier": self.client_identifier,
            "X-Plex-Product": "plex-triage-mcp",
            "X-Plex-Version": "0.2.0",
            "Accept": "application/json",
        }

    def overseerr_headers(self) -> dict[str, str]:
        api_key = self.overseerr_api_key.get_secret_value()
        if not self.overseerr_url or not api_key:
            raise ValueError(
                "Overseerr/Jellyseerr is not configured. Set OVERSEERR_URL and OVERSEERR_API_KEY."
            )
        return {
            "X-Api-Key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def public_dict(self) -> dict[str, Any]:
        """Sanitized configuration safe to expose in MCP resources or diagnostics."""
        return {
            "country": self.country,
            "plex_server_configured": bool(self.plex_url),
            "plex_server_host": _host_display(self.plex_url),
            "plex_token_configured": bool(self.plex_token.get_secret_value()),
            "overseerr_configured": self.overseerr_enabled,
            "overseerr_host": _host_display(self.overseerr_url),
            "plex_libraries": self.plex_libraries or ["(all movie & TV libraries)"],
            "subscriptions": [
                {"name": s.name, "platforms": s.platforms} for s in self.subscriptions
            ],
            "show_free_ad_supported_note": self.show_free_ad_supported_note,
            "cache_ttl_seconds": self.cache_ttl_seconds,
            "max_concurrency": self.max_concurrency,
            "hardware_profile": self.hardware_profile.model_dump(exclude={"weights_override"}),
        }


def load_config(config_path: Path | str | None = None) -> TriageConfig:
    """Load TriageConfig from optional YAML file, optional plex.env file, and env vars.

    Precedence (highest to lowest):
      1. Direct environment variables (PLEX_URL, PLEX_TOKEN, OVERSEERR_*, PLEX_TRIAGE_*)
      2. YAML config file (argument, PLEX_TRIAGE_CONFIG, or ~/.config/plex-triage/config.yaml)
      3. Env file pointed to by PLEX_ENV_FILE, YAML's plex_env_path, or ~/.config/plex-triage/plex.env
      4. Sensible defaults
    """
    raw_yaml: dict[str, Any] = {}
    explicit_cfg = config_path or os.environ.get("PLEX_TRIAGE_CONFIG")
    if explicit_cfg:
        cfg_file = Path(explicit_cfg).expanduser()
        if not cfg_file.exists():
            raise FileNotFoundError(f"Config file not found: {cfg_file}")
        loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw_yaml = loaded
    else:
        default_cfg = DEFAULT_CONFIG_FILE.expanduser()
        if default_cfg.exists() and not _parse_bool(
            os.environ.get("PLEX_TRIAGE_IGNORE_DEFAULT_CONFIG"), False
        ):
            loaded = yaml.safe_load(default_cfg.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw_yaml = loaded

    env_file_vars: dict[str, str] = {}
    env_file_hint = os.environ.get("PLEX_ENV_FILE") or raw_yaml.get("plex_env_path")
    if env_file_hint:
        env_file_vars = _parse_env_file(Path(str(env_file_hint)))
    elif DEFAULT_ENV_FILE.expanduser().exists() and not _parse_bool(
        os.environ.get("PLEX_TRIAGE_IGNORE_DEFAULT_CONFIG"), False
    ):
        env_file_vars = _parse_env_file(DEFAULT_ENV_FILE)

    plex_url = (
        os.environ.get("PLEX_URL")
        or env_file_vars.get("PLEX_URL")
        or str(raw_yaml.get("plex_url") or "")
    ).strip()

    plex_token = (
        os.environ.get("PLEX_TOKEN")
        or env_file_vars.get("PLEX_TOKEN")
        or ""
    ).strip()

    overseerr_url = (
        os.environ.get("OVERSEERR_URL")
        or os.environ.get("JELLYSEERR_URL")
        or env_file_vars.get("OVERSEERR_URL")
        or env_file_vars.get("JELLYSEERR_URL")
        or str(raw_yaml.get("overseerr_url") or "")
    ).strip()

    overseerr_api_key = (
        os.environ.get("OVERSEERR_API_KEY")
        or os.environ.get("JELLYSEERR_API_KEY")
        or env_file_vars.get("OVERSEERR_API_KEY")
        or env_file_vars.get("JELLYSEERR_API_KEY")
        or ""
    ).strip()

    country = (
        os.environ.get("PLEX_TRIAGE_COUNTRY")
        or str(raw_yaml.get("country") or "US")
    ).strip().upper()

    env_libs = os.environ.get("PLEX_TRIAGE_LIBRARIES")
    if env_libs is not None:
        plex_libraries = _parse_csv(env_libs)
    else:
        plex_libraries = [str(x) for x in raw_yaml.get("plex_libraries", [])]

    env_subs = os.environ.get("PLEX_TRIAGE_SUBSCRIPTIONS")
    if env_subs is not None:
        subscriptions = _subscriptions_from_csv(env_subs)
    elif raw_yaml.get("subscriptions"):
        subscriptions = [
            SubscriptionSpec(
                name=str(row["name"]),
                platforms=[str(p).lower() for p in row.get("platforms", [])],
            )
            for row in raw_yaml["subscriptions"]
            if isinstance(row, dict) and row.get("name")
        ]
    else:
        subscriptions = list(DEFAULT_SUBSCRIPTIONS)

    show_free = _parse_bool(
        os.environ.get("PLEX_TRIAGE_SHOW_FREE"),
        bool(raw_yaml.get("show_free_ad_supported_note", True)),
    )

    cache_ttl = int(
        os.environ.get("PLEX_TRIAGE_CACHE_TTL")
        or raw_yaml.get("cache_ttl_seconds", 300)
    )
    max_concurrency = int(
        os.environ.get("PLEX_TRIAGE_CONCURRENCY")
        or raw_yaml.get("max_concurrency", 5)
    )
    default_reminders = str(raw_yaml.get("default_reminders_list", "Movie Night"))

    raw_hw = raw_yaml.get("hardware_profile")
    hw_data: dict[str, Any] = dict(raw_hw) if isinstance(raw_hw, dict) else {}
    if os.environ.get("PLEX_TRIAGE_PICKER_MODE"):
        raw_mode = os.environ["PLEX_TRIAGE_PICKER_MODE"].strip().lower().replace("-", "_")
        hw_data["default_mode"] = "home_theater" if raw_mode in {"shield", "avr"} else raw_mode
    if os.environ.get("PLEX_TRIAGE_SOFT_MAX_GB"):
        hw_data["soft_max_gb"] = float(os.environ["PLEX_TRIAGE_SOFT_MAX_GB"])
    if os.environ.get("PLEX_TRIAGE_AV1_HW_DECODE") is not None:
        hw_data["av1_hw_decode"] = _parse_bool(os.environ.get("PLEX_TRIAGE_AV1_HW_DECODE"), False)
    hardware_profile = HardwareProfileConfig(**hw_data)

    return TriageConfig(
        plex_url=plex_url,
        plex_token=SecretStr(plex_token),
        overseerr_url=overseerr_url,
        overseerr_api_key=SecretStr(overseerr_api_key),
        country=country,
        plex_libraries=plex_libraries,
        subscriptions=subscriptions,
        show_free_ad_supported_note=show_free,
        cache_ttl_seconds=cache_ttl,
        max_concurrency=max_concurrency,
        default_reminders_list=default_reminders,
        hardware_profile=hardware_profile,
    )
