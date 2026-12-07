"""Core package exports for plex-triage-mcp."""

from plex_triage.config import TriageConfig, load_config
from plex_triage.engine import TriageEngine, parse_input_entries, render_markdown
from plex_triage.models import (
    Bucket,
    ExternalIds,
    LibraryInfo,
    LocalPlexItem,
    MediaQuery,
    MediaType,
    OverseerrBatchResult,
    OverseerrRequestInput,
    OverseerrRequestOutcome,
    SearchCandidate,
    ServiceMatch,
    TriageItem,
    TriageReport,
    TriageSummary,
    WatchlistBatchResult,
)

__version__ = "0.1.0"

__all__ = [
    "Bucket",
    "ExternalIds",
    "LibraryInfo",
    "LocalPlexItem",
    "MediaQuery",
    "MediaType",
    "OverseerrBatchResult",
    "OverseerrRequestInput",
    "OverseerrRequestOutcome",
    "SearchCandidate",
    "ServiceMatch",
    "TriageConfig",
    "TriageEngine",
    "TriageItem",
    "TriageReport",
    "TriageSummary",
    "WatchlistBatchResult",
    "__version__",
    "load_config",
    "parse_input_entries",
    "render_markdown",
]
