"""ArrClient protocol: what Engine needs from one Sonarr (v4, API v3) or Radarr (v5/v6, API v3) instance.

Supported versions: Sonarr 4.x, Radarr 5.x and later (owner runs Radarr 7.0.3; never hard-reject newer
majors, log a warning instead).

Implemented by Integrations in ``arrjanitor.integrations.arr``. Factories:
``arrjanitor.integrations.factory.make_arr_client(config: ArrInstanceConfig, *, history_store:
HistoryStateStore | None = None) -> ArrClient`` (``contracts.history_store``; None = in-process cache only).

All methods are synchronous (httpx.Client) and may raise only ``contracts.errors`` exceptions.
The mapping "download id -> imported library files" is NOT a client method: Engine derives it from
IMPORTED / FILE_RENAMED events, so the clients stay thin and the logic stays testable in one place.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from .models import (
    ArrHistoryEvent,
    ArrInstanceConfig,
    ArrKind,
    ArrSnapshot,
    ConnectionTestResult,
    LibraryItem,
    MediaRef,
)


@runtime_checkable
class ArrClient(Protocol):
    config: ArrInstanceConfig

    @property
    def kind(self) -> ArrKind: ...

    def test_connection(self) -> ConnectionTestResult:
        """GET /api/v3/system/status. Never raises: failures become ok=False with a sanitized message."""
        ...

    def fetch_history(self) -> list[ArrHistoryEvent]:
        """Full history, all pages (GET /api/v3/history?page=N&pageSize=1000&sortKey=date&sortDirection=ascending).

        Only GRABBED, IMPORTED, DOWNLOAD_FAILED, FILE_DELETED, FILE_RENAMED, IGNORED are required; OTHER may be
        dropped. Sonarr returns one record per episode; keep that granularity (a season pack grab yields one
        GRABBED event per episode). download_id must be normalize_hash()ed.
        """
        ...

    def fetch_library(self) -> Mapping[MediaRef, LibraryItem]:
        """Every episode (Sonarr) / movie (Radarr) currently in the library with its current file or None.

        Sonarr: GET /api/v3/series, then per series GET /api/v3/episode?seriesId=X and
        GET /api/v3/episodefile?seriesId=X, joined on episode.episodeFileId (0 = no file).
        Radarr: GET /api/v3/movie (movie.movieFile embedded; hasFile false -> None).
        """
        ...

    def fetch_queue_download_ids(self) -> frozenset[str]:
        """Lowercased downloadId of every record in GET /api/v3/queue (all pages)."""
        ...

    def snapshot(self) -> ArrSnapshot:
        """Convenience: history + library + queue in one call (fetched_at = now UTC)."""
        ...

    def close(self) -> None:
        """Release the HTTP session. The runner always calls it (try/finally)."""
        ...
