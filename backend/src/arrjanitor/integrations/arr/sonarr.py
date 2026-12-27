"""Sonarr v4 (API v3) client.

Library reads cost two requests per series (``/episode`` + ``/episodefile``), so they are incremental: after a
consistent read, a series is read again only when it could have changed:
- it has history records that are new since the previous consistent history read (any grab/import/delete/rename);
- its ``/series`` fingerprint changed (path, title, episode/file counts, sizeOnDisk): catches changes Sonarr
  records no history for (disk-scan imports, root-folder moves);
- it is new, or ``library_full_refresh`` (default 6 h) has passed since every series was read, or the history
  was read in full this time (the set of new records is then unknown).
Series reads run with bounded concurrency (``library_concurrency``, default 4). Without a history read by the same
client first (``snapshot`` does that), everything is read.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.contracts.models import ArrKind, LibraryItem, MediaRef, MediaType

from ..common import to_int
from .base import API, ArrClientBase
from .history_cache import LibraryState, SeriesEntry
from .parse import parse_sonarr_library

LIBRARY_CONCURRENCY = 4
LIBRARY_FULL_REFRESH = timedelta(hours=6)


def series_fingerprint(s: dict[str, Any]) -> str:
    stats = s.get("statistics") if isinstance(s.get("statistics"), dict) else {}
    key = [
        s.get("title"),
        s.get("path"),
        stats.get("episodeCount"),
        stats.get("totalEpisodeCount"),
        stats.get("episodeFileCount"),
        stats.get("sizeOnDisk"),
    ]
    return hashlib.sha256(json.dumps(key, default=str).encode()).hexdigest()[:24]


class SonarrClient(ArrClientBase):
    KIND = ArrKind.SONARR
    APP_NAME = "Sonarr"
    MEDIA_TYPE = MediaType.EPISODE
    MIN_MAJOR = 4
    QUEUE_UNKNOWN_PARAM = "includeUnknownSeriesItems"

    def __init__(
        self,
        config: Any,
        *,
        library_concurrency: int = LIBRARY_CONCURRENCY,
        library_full_refresh: timedelta = LIBRARY_FULL_REFRESH,
        **kwargs: Any,
    ) -> None:
        super().__init__(config, **kwargs)
        self.library_concurrency = max(1, min(library_concurrency, 16))
        self.library_full_refresh = library_full_refresh
        self.last_library_reads = 0  # series read by the last fetch_library (for logs/tests)

    def fetch_library(self) -> Mapping[MediaRef, LibraryItem]:
        series = self._get_json(f"{API}/series")
        if not isinstance(series, list):
            raise ProtocolError(f"{self.service}: unexpected series response", service=self.service)
        now = self._clock()
        prev = self._state.library if self._state is not None else None
        changed = self._changed_series
        full = prev is None or changed is None or now - prev.full_at >= self.library_full_refresh
        wanted: list[tuple[int, str, str]] = []  # (id, title, fingerprint)
        entries: dict[int, SeriesEntry] = {}
        for s in series:
            if not isinstance(s, dict):
                continue
            sid = to_int(s.get("id"))
            if not sid:
                continue
            title = str(s.get("title") or f"Series {sid}")
            fp = series_fingerprint(s)
            old = prev.series.get(sid) if prev is not None and not full else None
            if old is not None and old.fingerprint == fp and sid not in (changed or set()):
                entries[sid] = old
            else:
                wanted.append((sid, title, fp))
        if wanted:
            workers = min(self.library_concurrency, len(wanted))
            if workers == 1:
                results = [self._read_series(*w) for w in wanted]
            else:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sonarr-lib") as pool:
                    results = list(pool.map(lambda w: self._read_series(*w), wanted))
            for (sid, _t, _f), entry in zip(wanted, results, strict=True):
                entries[sid] = entry
        self.last_library_reads = len(wanted)
        self._remember_library(LibraryState(full_at=now if full else prev.full_at, series=entries))  # type: ignore[union-attr]
        out: dict[MediaRef, LibraryItem] = {}
        for entry in entries.values():
            out.update(entry.items)
        return out

    def _read_series(self, series_id: int, title: str, fingerprint: str) -> SeriesEntry:
        episodes = self._get_json(f"{API}/episode", params={"seriesId": series_id})
        files = self._get_json(f"{API}/episodefile", params={"seriesId": series_id})
        if not isinstance(episodes, list) or not isinstance(files, list):
            raise ProtocolError(f"{self.service}: unexpected episode/episodefile response", service=self.service)
        return SeriesEntry(fingerprint, parse_sonarr_library(self.config.id, title, episodes, files))
