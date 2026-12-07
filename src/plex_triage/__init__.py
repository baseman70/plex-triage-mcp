"""Core package exports for plex-triage-mcp."""

from plex_triage.config import TriageConfig, load_config
from plex_triage.engine import TriageEngine, parse_input_entries, render_markdown
from plex_triage.media_picker import (
    parse_release_entries,
    rank_media_releases,
    render_pick_markdown,
)
from plex_triage.models import (
    Bucket,
    ExternalIds,
    HardwareProfileConfig,
    LibraryInfo,
    LocalPlexItem,
    MediaPickReport,
    MediaQuery,
    MediaReleaseInput,
    MediaType,
    OverseerrBatchResult,
    OverseerrRequestInput,
    OverseerrRequestOutcome,
    PickerMediaType,
    PickerMode,
    RankedRelease,
    SearchCandidate,
    ServiceMatch,
    SkippedRelease,
    TriageItem,
    TriageReport,
    TriageSummary,
    WatchlistBatchResult,
)

__version__ = "0.2.0"

__all__ = [
    "Bucket",
    "ExternalIds",
    "HardwareProfileConfig",
    "LibraryInfo",
    "LocalPlexItem",
    "MediaPickReport",
    "MediaQuery",
    "MediaReleaseInput",
    "MediaType",
    "OverseerrBatchResult",
    "OverseerrRequestInput",
    "OverseerrRequestOutcome",
    "PickerMediaType",
    "PickerMode",
    "RankedRelease",
    "SearchCandidate",
    "ServiceMatch",
    "SkippedRelease",
    "TriageConfig",
    "TriageEngine",
    "TriageItem",
    "TriageReport",
    "TriageSummary",
    "WatchlistBatchResult",
    "__version__",
    "load_config",
    "parse_input_entries",
    "parse_release_entries",
    "rank_media_releases",
    "render_markdown",
    "render_pick_markdown",
]
