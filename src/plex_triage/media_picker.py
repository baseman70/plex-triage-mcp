"""Hardware-aware Plex media release scorer (Direct Play, audio/HDR quality, storage efficiency)."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from plex_triage.models import (
    HardwareProfileConfig,
    MediaPickReport,
    MediaReleaseInput,
    PickerMediaType,
    PickerMode,
    RankedRelease,
    SkippedRelease,
)

HARD_SKIP_PATTERNS: list[tuple[str, str]] = [
    (
        r"\b(?:full[\s.-]*blu-?ray|complete[\s.-]*blu-?ray|bdmv|bd50|bd25|bd66|bd100|uhd[\s.-]*bd)\b",
        "Raw Blu-ray disc structure (Plex cannot play BDMV/ISO natively without remuxing)",
    ),
    (
        r"\b(?:video_ts|dvd-?r|dvd5|dvd9|iso)\b",
        "Raw disc image/folder (not natively playable in Plex)",
    ),
    (
        r"\b(?:hdcam|camrip|telesync|hdts|telecine|workprint)\b|\b(?:cam|ts|tc)\b(?=\s|$|\.)",
        "Low-quality theatrical capture",
    ),
]

SIZE_RE = re.compile(r"(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>TiB|TB|GiB|GB|MiB|MB)\b", re.IGNORECASE)

DEFAULT_WEIGHTS: dict[str, Any] = {
    "resolution": {
        "2160p": 28,
        "1080p": 20,
        "720p": 4,
        "480p": -10,
        "unknown": 0,
    },
    "dynamic_range_bonus": {
        "dv_hdr": 6,
        "hdr10_plus": 6,
        "hdr10": 4,
        "hdr": 4,
        "dv_only": 3,
        "hlg": 2,
        "sdr": 0,
    },
    "codec": {
        "hevc_10bit": 16,
        "hevc": 12,
        "h264": 9,
        "av1": -35,
        "mpeg2": -15,
        "vc1": -15,
        "unknown": 0,
    },
    "source": {
        "remux": 12,
        "bluray": 10,
        "webdl": 10,
        "webrip": 6,
        "hdtv": 2,
        "dvd": -6,
        "unknown": 0,
    },
    "audio_by_mode": {
        "home_theater": {
            "truehd_atmos": 22,
            "truehd": 20,
            "dts_x": 22,
            "dts_hd_ma": 20,
            "flac_multi": 18,
            "lpcm_multi": 18,
            "ddp_atmos": 18,
            "ddp": 16,
            "dts": 14,
            "ac3": 13,
            "opus_multi": 5,
            "aac_multi": 2,
            "stereo": -8,
            "mono": -12,
            "unknown": 0,
        },
        "household": {
            "ddp_atmos": 20,
            "ddp": 20,
            "ac3": 19,
            "truehd_atmos": 8,
            "truehd": 7,
            "dts_x": 7,
            "dts_hd_ma": 6,
            "dts": 8,
            "flac_multi": 8,
            "lpcm_multi": 8,
            "opus_multi": 4,
            "aac_multi": 2,
            "stereo": -6,
            "mono": -10,
            "unknown": 0,
        },
        "wan": {
            "ddp_atmos": 18,
            "ddp": 18,
            "ac3": 18,
            "aac_stereo": 12,
            "stereo": 6,
            "aac_multi": 6,
            "dts": 2,
            "truehd_atmos": -6,
            "truehd": -6,
            "dts_x": -6,
            "dts_hd_ma": -6,
            "flac_multi": -6,
            "lpcm_multi": -8,
            "opus_multi": 8,
            "mono": 0,
            "unknown": 0,
        },
    },
    "size_cap_penalties": {
        "movie": {"over_1_0x": -12, "over_1_33x": -24, "over_1_83x": -36},
        "season": {"over_1_0x": -7, "over_1_33x": -16, "over_1_83x": -28},
        "episode": {"over_1_0x": -25, "over_1_33x": -35, "over_1_83x": -45},
    },
    "efficiency_bands": {
        "movie": {
            "2160p_hevc": [6.0, 10.0, 25.0, 30.0],
            "2160p_h264": [12.0, 18.0, 28.0, 34.0],
            "1080p_hevc": [2.2, 4.0, 12.0, 18.0],
            "1080p_h264": [4.5, 8.0, 18.0, 26.0],
            "720p_any": [1.0, 2.0, 5.0, 8.0],
        },
        "episode": {
            "2160p_hevc": [1.4, 2.2, 4.5, 6.0],
            "2160p_h264": [2.5, 4.0, 7.0, 9.0],
            "1080p_hevc": [0.85, 1.3, 2.6, 3.8],
            "1080p_h264": [1.9, 2.8, 4.8, 6.0],
            "720p_any": [0.4, 0.7, 1.5, 2.0],
        },
    },
}

DR_LABELS = {
    "dv_hdr": "DV+HDR",
    "hdr10_plus": "HDR10+",
    "hdr10": "HDR10",
    "hdr": "HDR",
    "dv_only": "DV",
    "hlg": "HLG",
    "sdr": "",
}


def normalize_picker_mode(raw: str | None, default: PickerMode = "home_theater") -> PickerMode:
    """Normalize mode string, accepting 'shield' as a friendly alias for 'home_theater'."""
    if not raw:
        return default
    cleaned = raw.strip().lower().replace("-", "_")
    if cleaned in {"shield", "avr", "home_theater"}:
        return "home_theater"
    if cleaned == "household":
        return "household"
    if cleaned == "wan":
        return "wan"
    raise ValueError(f"Unsupported picker mode '{raw}'. Choose: home_theater, household, or wan.")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def parse_size_gib(text: str | float | None) -> float | None:
    """Parse a human-readable size string (e.g. '19.4 GiB', '950 MB') or numeric GiB."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    m = SIZE_RE.search(str(text))
    if not m:
        return None
    val = float(m.group("val"))
    unit = m.group("unit").lower()
    if unit == "tib":
        return val * 1024.0
    if unit == "tb":
        return val * 1000.0 / 1.073741824
    if unit == "gib":
        return val
    if unit == "gb":
        return val * 0.931322575
    if unit == "mib":
        return val / 1024.0
    if unit == "mb":
        return val / 1073.741824
    return None


@dataclass
class _ParsedMedia:
    raw_name: str
    size_gib: float | None
    extra_meta: str = ""
    hard_skip_reason: str | None = None
    resolution: str = "unknown"
    codec: str = "unknown"
    bit_depth: int | None = None
    dynamic_range: str = "sdr"
    source: str = "unknown"
    audio_codec: str = "unknown"
    audio_channels: str = "unknown"
    has_atmos: bool = False
    is_season_pack: bool = False
    is_single_episode: bool = False
    score: float = 0.0
    breakdown: dict[str, float] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)


def _parse_item(name: str, size_raw: Any = None, meta: str = "") -> _ParsedMedia:
    size_gib = parse_size_gib(size_raw)
    if size_gib is None:
        size_gib = parse_size_gib(name)
    item = _ParsedMedia(raw_name=name.strip(), size_gib=size_gib, extra_meta=meta.strip())
    norm = name

    for pat, reason in HARD_SKIP_PATTERNS:
        if re.search(pat, norm, re.IGNORECASE):
            item.hard_skip_reason = reason
            break

    if re.search(r"\bS\d{1,2}E\d{1,2}\b|\b\d{1,2}x\d{2}\b", norm, re.IGNORECASE):
        item.is_single_episode = True
    elif re.search(
        r"\bS\d{1,2}(?:D\d{1,2}|-S?\d{1,2})?\b|\bSeason[\s._-]?\d{1,2}\b|\bComplete[\s._-]+Series\b|\bBoxset\b",
        norm,
        re.IGNORECASE,
    ):
        item.is_season_pack = True

    if re.search(r"\b(?:2160p|4K|UHD)\b", norm, re.IGNORECASE):
        item.resolution = "2160p"
    elif re.search(r"\b1080[pi]\b", norm, re.IGNORECASE):
        item.resolution = "1080p"
    elif re.search(r"\b720p\b", norm, re.IGNORECASE):
        item.resolution = "720p"
    elif re.search(r"\b(?:480p|576p|SD)\b", norm, re.IGNORECASE):
        item.resolution = "480p"

    if re.search(r"\b(?:10[\s.-]?bit|hi10p?)\b", norm, re.IGNORECASE):
        item.bit_depth = 10
    elif re.search(r"\b8[\s.-]?bit\b", norm, re.IGNORECASE):
        item.bit_depth = 8

    if re.search(r"\bAV1\b", norm, re.IGNORECASE):
        item.codec = "av1"
    elif re.search(r"\b(?:x265|h[\s._-]?265|hevc)\b", norm, re.IGNORECASE):
        item.codec = "hevc_10bit" if item.bit_depth == 10 else "hevc"
    elif re.search(r"\b(?:x264|h[\s._-]?264|avc)\b", norm, re.IGNORECASE):
        item.codec = "h264"
    elif re.search(r"\bVC-?1\b", norm, re.IGNORECASE):
        item.codec = "vc1"
    elif re.search(r"\bMPEG-?2\b", norm, re.IGNORECASE):
        item.codec = "mpeg2"

    has_dv = bool(re.search(r"\b(?:DoVi|Dolby[\s._-]*Vision|DV)\b", norm, re.IGNORECASE))
    has_hdr10p = bool(re.search(r"\bHDR10(?:\+|Plus)\b", norm, re.IGNORECASE))
    has_hdr10 = bool(re.search(r"\bHDR10\b", norm, re.IGNORECASE))
    has_hdr = bool(re.search(r"\bHDR\b", norm, re.IGNORECASE))
    has_hlg = bool(re.search(r"\bHLG\b", norm, re.IGNORECASE))
    if has_dv and (has_hdr10p or has_hdr10 or has_hdr):
        item.dynamic_range = "dv_hdr"
    elif has_hdr10p:
        item.dynamic_range = "hdr10_plus"
    elif has_hdr10:
        item.dynamic_range = "hdr10"
    elif has_dv:
        item.dynamic_range = "dv_only"
    elif has_hdr:
        item.dynamic_range = "hdr"
    elif has_hlg:
        item.dynamic_range = "hlg"
    else:
        item.dynamic_range = "sdr"

    if item.codec == "unknown" and item.resolution == "2160p":
        item.codec = "hevc_10bit" if item.dynamic_range != "sdr" else "hevc"
    elif item.codec == "hevc" and item.dynamic_range != "sdr":
        item.codec = "hevc_10bit"

    if re.search(r"\bREMUX\b", norm, re.IGNORECASE):
        item.source = "remux"
    elif re.search(r"\b(?:Blu-?Ray|BDRip|BRRip|BD[\s.-]?Rip)\b", norm, re.IGNORECASE):
        item.source = "bluray"
    elif re.search(
        r"\bWEB-?DL\b|\b(?:AMZN|NF|DSNP|ATVP|HMAX|PMTP|PCOK|HULU)\b", norm, re.IGNORECASE
    ):
        item.source = "webdl"
    elif re.search(r"\bWEBRip\b", norm, re.IGNORECASE):
        item.source = "webrip"
    elif re.search(r"\bHDTV\b", norm, re.IGNORECASE):
        item.source = "hdtv"
    elif re.search(r"\bDVDRip\b", norm, re.IGNORECASE):
        item.source = "dvd"

    if re.search(
        r"(?:^|[\s._-]|(?:DDP|EAC3|AC3|DD|AAC|DTS|TrueHD|FLAC|Opus|Atmos))7[\s._]?1\b",
        norm,
        re.IGNORECASE,
    ):
        item.audio_channels = "7.1"
    elif re.search(
        r"(?:^|[\s._-]|(?:DDP|EAC3|AC3|DD|AAC|DTS|TrueHD|FLAC|Opus|Atmos))5[\s._]?1\b",
        norm,
        re.IGNORECASE,
    ):
        item.audio_channels = "5.1"
    elif re.search(
        r"(?:^|[\s._-]|(?:DDP|EAC3|AC3|DD|AAC|DTS|TrueHD|FLAC|Opus))2[\s._]?0\b|\bStereo\b",
        norm,
        re.IGNORECASE,
    ):
        item.audio_channels = "2.0"
    elif re.search(
        r"(?:^|[\s._-]|(?:DDP|EAC3|AC3|DD|AAC|DTS|TrueHD|FLAC|Opus))1[\s._]?0\b|\bMono\b",
        norm,
        re.IGNORECASE,
    ):
        item.audio_channels = "1.0"

    item.has_atmos = bool(re.search(r"\bAtmos\b", norm, re.IGNORECASE))

    if re.search(r"\bTrueHD(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "truehd"
    elif re.search(r"\bDTS[\s.:_-]*X(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "dts_x"
    elif re.search(r"\bDTS[\s._-]*HD(?:[\s._-]*MA|[\s._-]*HR)?(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "dts_hd_ma"
    elif re.search(r"\b(?:DDP|DD\+|E-?AC-?3|EAC3)(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "ddp"
    elif re.search(r"\bFLAC(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "flac"
    elif re.search(r"\bL?PCM(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "lpcm"
    elif re.search(r"\bDTS(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "dts"
    elif re.search(
        r"\b(?:AC-?3|DD5[\s._]?1|DD2[\s._]?0|DD[\s._-]?5[\s._]?1|Dolby[\s._-]*Digital)(?=\b|\d)",
        norm,
        re.IGNORECASE,
    ):
        item.audio_codec = "ac3"
    elif re.search(r"\bOpus(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "opus"
    elif re.search(r"\bAAC(?=\b|\d)", norm, re.IGNORECASE):
        item.audio_codec = "aac"

    return item


def _detect_media_kind(
    items: list[_ParsedMedia], requested: PickerMediaType
) -> Literal["movie", "season", "episode"]:
    if requested == "movie":
        return "movie"
    if requested == "episode":
        return "episode"
    if requested == "tv":
        if any(i.is_single_episode and not i.is_season_pack for i in items) and not any(
            i.is_season_pack for i in items
        ):
            return "episode"
        return "season"

    season_votes = sum(1 for i in items if i.is_season_pack)
    ep_votes = sum(1 for i in items if i.is_single_episode and not i.is_season_pack)
    if season_votes >= max(1, len(items) // 3):
        return "season"
    if ep_votes >= max(1, len(items) // 3):
        return "episode"
    return "movie"


def _classify_audio_key(item: _ParsedMedia) -> str:
    ch = item.audio_channels
    ac = item.audio_codec
    if ch == "1.0":
        return "mono"
    if ch == "2.0":
        return "aac_stereo" if ac == "aac" else "stereo"
    if ac == "truehd":
        return "truehd_atmos" if item.has_atmos else "truehd"
    if ac == "dts_x":
        return "dts_x"
    if ac == "dts_hd_ma":
        return "dts_hd_ma"
    if ac == "ddp":
        return "ddp_atmos" if item.has_atmos else "ddp"
    if ac == "flac":
        return "flac_multi"
    if ac == "lpcm":
        return "lpcm_multi"
    if ac == "dts":
        return "dts"
    if ac == "ac3":
        return "ac3"
    if ac == "opus":
        return "opus_multi"
    if ac == "aac":
        return "aac_multi"
    return "unknown"


def _score_efficiency(
    item: _ParsedMedia,
    kind: Literal["movie", "season", "episode"],
    episodes: int,
    soft_max_gb: float,
    weights: dict[str, Any],
) -> tuple[float, float, list[str], list[str]]:
    if item.size_gib is None:
        return 0.0, 0.0, [], ["Size unknown — efficiency not scored"]

    strengths: list[str] = []
    flags: list[str] = []

    cap_cfg = weights["size_cap_penalties"][kind]
    cap_penalty = 0.0
    ratio = item.size_gib / soft_max_gb
    if ratio > 1.833:
        cap_penalty = float(cap_cfg["over_1_83x"])
        flags.append(f"Heavy storage ({item.size_gib:.1f} GiB >> {soft_max_gb:.0f} GiB target)")
    elif ratio > 1.333:
        cap_penalty = float(cap_cfg["over_1_33x"])
        flags.append(f"Well over {soft_max_gb:.0f} GiB cap ({item.size_gib:.1f} GiB)")
    elif ratio > 1.0:
        cap_penalty = float(cap_cfg["over_1_0x"])
        flags.append(f"Slightly over {soft_max_gb:.0f} GiB cap ({item.size_gib:.1f} GiB)")

    band_group = "movie" if kind == "movie" else "episode"
    unit_gib = item.size_gib / episodes if kind == "season" else item.size_gib

    res = item.resolution if item.resolution in {"2160p", "1080p", "720p"} else "1080p"
    fam = "hevc" if item.codec in {"hevc_10bit", "hevc", "av1"} else "h264"
    band_key = "720p_any" if res == "720p" else f"{res}_{fam}"
    bands = weights["efficiency_bands"][band_group]
    starved, ideal_min, ideal_max, accept_max = bands.get(band_key, [1.0, 2.0, 10.0, 15.0])

    unit_label = f"{unit_gib:.2f} GiB/ep" if kind == "season" else f"{unit_gib:.1f} GiB"

    if ideal_min <= unit_gib <= ideal_max:
        eff_pts = 18.0 if fam == "hevc" else 14.0
        strengths.append(f"Efficiency sweet spot ({unit_label})")
    elif starved <= unit_gib < ideal_min:
        eff_pts = 11.0 if fam == "hevc" else 8.0
        flags.append(f"Compact bitrate ({unit_label}) — slightly more compressed")
    elif ideal_max < unit_gib <= accept_max:
        eff_pts = 12.0 if fam == "hevc" else 9.0
    elif unit_gib < starved:
        eff_pts = -8.0 if fam == "hevc" else -11.0
        flags.append(f"Bitrate-starved for {res} {fam.upper()} ({unit_label})")
    else:
        eff_pts = 4.0 if res != "720p" else -6.0
        if res == "720p":
            flags.append(f"Oversized for 720p ({unit_label})")

    return eff_pts, cap_penalty, strengths, flags


def _format_specs(item: _ParsedMedia) -> str:
    parts = [
        item.resolution if item.resolution != "unknown" else "?",
        item.source.upper() if item.source != "unknown" else "",
        item.codec.replace("_", " ").upper() if item.codec != "unknown" else "?",
        DR_LABELS.get(item.dynamic_range, ""),
    ]
    audio = item.audio_codec.upper().replace("_", "-") if item.audio_codec != "unknown" else "?"
    if item.has_atmos and "ATMOS" not in audio:
        audio += " Atmos"
    if item.audio_channels != "unknown":
        audio += f" {item.audio_channels}"
    parts.append(audio)
    return " · ".join(p for p in parts if p)


def _score_one(
    raw_item: _ParsedMedia,
    kind: Literal["movie", "season", "episode"],
    episodes: int,
    mode: PickerMode,
    soft_max_gb: float,
    profile: HardwareProfileConfig,
    weights: dict[str, Any],
) -> _ParsedMedia:
    item = copy.deepcopy(raw_item)
    if item.hard_skip_reason:
        item.score = -999.0
        item.flags.append(item.hard_skip_reason)
        return item

    bd: dict[str, float] = {}

    # Video resolution & dynamic range
    res_pts = float(weights["resolution"].get(item.resolution, 0))
    dr_pts = (
        float(weights["dynamic_range_bonus"].get(item.dynamic_range, 0))
        if item.resolution == "2160p" and profile.has_4k_hdr_tv
        else 0.0
    )
    bd["video"] = res_pts + dr_pts
    if item.resolution == "2160p" and item.dynamic_range != "sdr" and profile.has_4k_hdr_tv:
        item.strengths.append(f"4K {DR_LABELS[item.dynamic_range]} for 4K HDR display")
    if item.dynamic_range == "dv_only":
        item.flags.append("DV-only (Profile 5) — fine on DV TVs, green/purple on non-DV screens")

    # Video codec
    if item.codec == "av1":
        if profile.av1_hw_decode:
            codec_pts = 14.0
            item.strengths.append("AV1 (hardware decode enabled in profile)")
        else:
            codec_pts = float(weights["codec"].get("av1", -35))
            item.flags.append("AV1: no hardware decode on configured server/clients (forces SW transcode)")
    else:
        codec_pts = float(weights["codec"].get(item.codec, 0))
        if item.codec == "h264" and mode in {"household", "wan"}:
            codec_pts += 3.0
        if item.codec == "hevc_10bit":
            item.strengths.append("10-bit HEVC (hardware Direct Play on modern clients)")
    bd["codec"] = codec_pts

    # Source
    src_pts = float(weights["source"].get(item.source, 0))
    if item.source == "webdl" and mode in {"household", "wan"}:
        src_pts += 2.0
    bd["source"] = src_pts
    if item.source in {"bluray", "remux"} and profile.pgs_burn_in_warning:
        item.flags.append("Blu-ray source: prefer external SRT subs on smart TVs/WAN to avoid PGS burn-in")

    # Audio
    audio_key = _classify_audio_key(item)
    audio_table = weights["audio_by_mode"][mode]
    audio_pts = float(audio_table.get(audio_key, 0))
    if not profile.has_surround_avr and audio_key in {"stereo", "mono"}:
        audio_pts = max(audio_pts, 0.0)
    bd["audio"] = audio_pts

    if audio_key in {"truehd_atmos", "truehd", "dts_x", "dts_hd_ma"}:
        pretty = audio_key.upper().replace("_", " ")
        if mode == "home_theater":
            item.strengths.append(f"Lossless {pretty} passthrough for AVR")
            if profile.secondary_clients_transcode_lossless:
                item.flags.append("Lossless audio may transcode on Apple TV / Smart TV clients")
        else:
            item.flags.append(f"{pretty} forces audio transcode on Apple TV / Smart TV / WAN clients")
    elif audio_key in {"ddp_atmos", "ddp", "ac3"}:
        item.strengths.append(f"{audio_key.upper().replace('_', ' ')} Direct Plays across clients")
    elif audio_key == "aac_multi":
        item.flags.append("AAC 5.1 often forces audio transcode or stereo downmix on TVs/AVRs")
    elif audio_key in {"stereo", "mono"} and profile.has_surround_avr:
        item.flags.append("Stereo/Mono audio — underutilizes surround AVR")

    # Efficiency & storage cap
    eff_pts, cap_pen, eff_strengths, eff_flags = _score_efficiency(
        item, kind, episodes, soft_max_gb, weights
    )
    bd["efficiency"] = eff_pts
    bd["size_cap"] = cap_pen
    item.strengths.extend(eff_strengths)
    item.flags.extend(eff_flags)

    # Extra WAN bitrate check
    if mode == "wan" and item.size_gib is not None:
        unit_gib = item.size_gib / episodes if kind == "season" else item.size_gib
        wan_limit = 8.0 if kind == "movie" else 2.5
        if unit_gib > wan_limit:
            bd["wan_bw"] = -12.0
            item.flags.append("High bitrate for remote WAN Direct Play")

    def _flag_priority(msg: str) -> int:
        if any(k in msg for k in ("AV1", "Heavy storage", "over ", "Bitrate-starved", "Oversized")):
            return 0
        if any(k in msg for k in ("AAC 5.1", "Stereo", "High bitrate", "DV-only")):
            return 1
        return 2

    item.flags.sort(key=_flag_priority)
    item.breakdown = bd
    item.score = round(sum(bd.values()), 1)
    return item


def _to_ranked_model(rank: int, item: _ParsedMedia) -> RankedRelease:
    return RankedRelease(
        rank=rank,
        score=item.score,
        name=item.raw_name,
        size_gib=round(item.size_gib, 2) if item.size_gib is not None else None,
        specs=_format_specs(item),
        resolution=item.resolution,
        codec=item.codec,
        dynamic_range=item.dynamic_range,
        source=item.source,
        audio_codec=item.audio_codec,
        audio_channels=item.audio_channels,
        has_atmos=item.has_atmos,
        breakdown=item.breakdown,
        strengths=item.strengths,
        flags=item.flags,
    )


def rank_media_releases(
    items: list[MediaReleaseInput],
    profile: HardwareProfileConfig | None = None,
    *,
    media_type: PickerMediaType = "auto",
    mode: str | None = None,
    episodes: int | None = None,
    soft_max_gb: float | None = None,
    av1_hw_decode: bool | None = None,
) -> MediaPickReport:
    """Evaluate and rank media release candidates against a Plex hardware profile."""
    eff_profile = profile or HardwareProfileConfig()
    if av1_hw_decode is not None:
        eff_profile = eff_profile.model_copy(update={"av1_hw_decode": av1_hw_decode})

    eff_mode = normalize_picker_mode(mode, default=eff_profile.default_mode)
    eff_max_gb = float(soft_max_gb if soft_max_gb is not None else eff_profile.soft_max_gb)
    eff_episodes = int(episodes if episodes is not None else eff_profile.default_season_eps)
    weights = (
        _deep_merge(DEFAULT_WEIGHTS, eff_profile.weights_override)
        if eff_profile.weights_override
        else DEFAULT_WEIGHTS
    )

    parsed = [_parse_item(entry.name, entry.size, entry.meta) for entry in items]
    kind = _detect_media_kind(parsed, media_type)

    scored = [
        _score_one(it, kind, eff_episodes, eff_mode, eff_max_gb, eff_profile, weights)
        for it in parsed
    ]
    ranked_raw = sorted(
        (i for i in scored if not i.hard_skip_reason),
        key=lambda x: x.score,
        reverse=True,
    )
    skipped_raw = [i for i in scored if i.hard_skip_reason]

    ranked = [_to_ranked_model(idx, it) for idx, it in enumerate(ranked_raw, start=1)]
    skipped = [
        SkippedRelease(
            name=it.raw_name,
            size_gib=round(it.size_gib, 2) if it.size_gib is not None else None,
            reason=it.hard_skip_reason or "Skipped",
        )
        for it in skipped_raw
    ]

    top_pick = ranked[0] if ranked else None

    # Compute an all-client (household) alternative when running in home_theater mode
    all_client_alt: RankedRelease | None = None
    if eff_mode == "home_theater" and len(ranked_raw) > 1:
        household_scored = sorted(
            (
                _score_one(it, kind, eff_episodes, "household", eff_max_gb, eff_profile, weights)
                for it in parsed
                if not it.hard_skip_reason
            ),
            key=lambda x: x.score,
            reverse=True,
        )
        if household_scored and top_pick and household_scored[0].raw_name != top_pick.name:
            all_client_alt = _to_ranked_model(1, household_scored[0])

    return MediaPickReport(
        mode=eff_mode,
        kind=kind,
        episodes=eff_episodes if kind == "season" else None,
        soft_max_gb=eff_max_gb,
        av1_hw_decode=eff_profile.av1_hw_decode,
        top_pick=top_pick,
        all_client_alternative=all_client_alt,
        ranked=ranked,
        skipped=skipped,
    )


def parse_release_entries(text: str) -> list[MediaReleaseInput]:
    """Parse JSON array/object or plain-text lines (pipe/tab/freeform) into MediaReleaseInput."""
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith(("[", "{")):
        data = json.loads(stripped)
        if isinstance(data, dict):
            data = data.get("items", [data])
        return [
            MediaReleaseInput(
                name=str(row.get("name", "")).strip(),
                size=row.get("size"),
                meta=str(row.get("meta", "")),
            )
            for row in data
            if isinstance(row, dict) and str(row.get("name", "")).strip()
        ]

    entries: list[MediaReleaseInput] = []
    for line in stripped.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            parts = [p.strip() for p in line.split("|")]
            name = parts[0]
            size = parts[1] if len(parts) > 1 else None
            meta = " · ".join(parts[2:]) if len(parts) > 2 else ""
            if name:
                entries.append(MediaReleaseInput(name=name, size=size, meta=meta))
        elif "\t" in line:
            parts = [p.strip() for p in line.split("\t") if p.strip()]
            name = parts[0]
            size = next((p for p in parts[1:] if SIZE_RE.search(p)), None)
            meta = " · ".join(p for p in parts[1:] if p != size)
            if name:
                entries.append(MediaReleaseInput(name=name, size=size, meta=meta))
        else:
            entries.append(MediaReleaseInput(name=line))
    return entries


def render_pick_markdown(report: MediaPickReport) -> str:
    """Render a MediaPickReport as a GitHub-flavored Markdown recommendation + ranked table."""
    kind_desc = (
        f"TV season pack ({report.episodes} eps)" if report.kind == "season" else report.kind
    )
    av1_label = "HW AV1" if report.av1_hw_decode else "No HW AV1"
    lines = [
        f"### Plex Media Evaluation (`mode={report.mode}` · `type={kind_desc}` · `cap={report.soft_max_gb:.0f} GiB` · `{av1_label}`)",
        "",
    ]

    if report.top_pick:
        tp = report.top_pick
        size_s = f" ({tp.size_gib:.1f} GiB)" if tp.size_gib is not None else ""
        lines.append(f"**🏆 #1 Top Pick:** `{tp.name}`{size_s} — **{tp.specs}** *(score {tp.score:.0f})*")
        if report.all_client_alternative:
            alt = report.all_client_alternative
            alt_size = f" ({alt.size_gib:.1f} GiB)" if alt.size_gib is not None else ""
            lines.append(
                f"**🏠 Best All-Client Alternative (`household`):** `{alt.name}`{alt_size} — **{alt.specs}**"
            )
        lines.append("")

    if report.ranked:
        lines.extend(
            [
                "| Rank | Score | Size | Specs | Name | Key Notes |",
                "| :--- | :---: | :---: | :--- | :--- | :--- |",
            ]
        )
        for item in report.ranked:
            size_str = f"{item.size_gib:.1f} GiB" if item.size_gib is not None else "?"
            if report.kind == "season" and item.size_gib is not None and report.episodes:
                size_str += f" ({item.size_gib / report.episodes:.1f}/ep)"
            notes = []
            if item.strengths:
                notes.append("✅ " + "; ".join(item.strengths[:2]))
            if item.flags:
                notes.append("⚠️ " + "; ".join(item.flags[:2]))
            lines.append(
                f"| **#{item.rank}** | **{item.score:.0f}** | {size_str} | {item.specs} | `{item.name}` | {' <br> '.join(notes)} |"
            )

    if report.skipped:
        lines.append("")
        lines.append("**Auto-Skipped:**")
        for item in report.skipped:
            size_str = f" ({item.size_gib:.1f} GiB)" if item.size_gib is not None else ""
            lines.append(f"- `{item.name}`{size_str} — {item.reason}")

    return "\n".join(lines).strip()
