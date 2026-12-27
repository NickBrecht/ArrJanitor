"""In-process cache that makes repeated full-history reads incremental.

Why: Engine needs the *full* history every run, and real instances have hundreds of thousands of records
(~2 KB of JSON each). Re-reading everything every 30 minutes is wasteful, so after one full read the client
only pages the newest records (sortDirection=descending) until it reaches records older than the newest
cached date minus an overlap window, merges them by record id, and checks the result against the
server's ``totalRecords``. Any inconsistency (records deleted by housekeeping, out-of-order inserts) or a
full-sync age above ``full_sync_every`` falls back to a full read. The cache is keyed by a digest of
(instance id, kind, URL, API key), so a changed configuration never reuses stale data. With a
``HistoryStateStore`` the state is also saved as a versioned blob (see ``encode_state``) after every consistent
read and loaded when the process cache is empty (after a restart).
"""

from __future__ import annotations

import hashlib
import json
import threading
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from arrjanitor.contracts.models import (
    ArrHistoryEvent,
    HistoryEventType,
    LibraryItem,
    MediaFile,
    MediaRef,
    MediaType,
)


@dataclass(slots=True)
class SeriesEntry:
    """Sonarr library items of one series and the /series fingerprint they were read under."""

    fingerprint: str
    items: dict[MediaRef, LibraryItem]


@dataclass(slots=True)
class LibraryState:
    full_at: datetime  # last time every series was read
    series: dict[int, SeriesEntry]


@dataclass(slots=True)
class HistoryState:
    events: dict[int, ArrHistoryEvent]  # kept events by record id (OTHER dropped)
    known_ids: set[int]  # every record id seen, including dropped ones (for the totalRecords check)
    newest: datetime | None  # newest record date seen
    full_synced_at: datetime
    synced_at: datetime
    library: LibraryState | None = None  # Sonarr per-series library cache (None = read everything)


@dataclass
class HistoryCache:
    max_entries: int = 32
    full_sync_every: timedelta = timedelta(hours=24)
    overlap: timedelta = timedelta(hours=1)
    enabled: bool = True
    _data: OrderedDict[str, HistoryState] = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @staticmethod
    def key(instance_id: int, kind: str, url: str, api_key: str) -> str:
        raw = f"{instance_id}\x00{kind}\x00{url}\x00{api_key}".encode()
        return hashlib.sha256(raw).hexdigest()

    def get(self, key: str) -> HistoryState | None:
        if not self.enabled:
            return None
        with self._lock:
            state = self._data.get(key)
            if state is not None:
                self._data.move_to_end(key)
            return state

    def put(self, key: str, state: HistoryState) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._data[key] = state
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def drop(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


#: Process-wide default used by the factory (runner creates fresh clients per run).
DEFAULT_HISTORY_CACHE = HistoryCache()


def clear_history_cache() -> None:
    DEFAULT_HISTORY_CACHE.clear()


# ------------------------------------------------------------------------------ persisted blob (SPEC 4.5)
# The runner stores this blob per instance through ``contracts.history_store.HistoryStateStore``. Format:
# zlib-compressed JSON {"v": 1, "key": <cache-key digest>, "newest", "full_synced_at", "synced_at",
# "ids": delta-encoded sorted record ids, "events": [[field values in EVENT_FIELDS order], ...],
# "library": null | {"full_at", "series": [[series id, fingerprint, [[episode id, title, file id, path, size,
# date added], ...]], ...]}}. v1 blobs (no library) are ignored: one full read after upgrading.
# The digest ties the blob to (instance id, kind, URL, API key) without containing any of them: a changed URL or
# key, an unknown version or any decoding problem means "no blob" (full read). No secrets inside.
BLOB_VERSION = 2
EVENT_FIELDS = (
    "event_id",
    "event_type",
    "occurred_at",
    "media_type",
    "media_id",
    "download_id",
    "source_title",
    "imported_file_id",
    "imported_path",
    "dropped_path",
    "renamed_from",
    "renamed_to",
    "delete_reason",
    "indexer",
    "download_client_name",
)


def encode_state(key: str, state: HistoryState) -> bytes:
    def iso(d: datetime | None) -> str | None:
        return d.isoformat() if d is not None else None

    ids = sorted(state.known_ids)
    deltas = [b - a for a, b in zip([0, *ids[:-1]], ids, strict=True)]
    events = []
    for ev in state.events.values():
        events.append(
            [
                ev.event_id,
                ev.event_type.value,
                iso(ev.occurred_at),
                ev.media.media_type.value,
                ev.media.media_id,
                ev.download_id,
                ev.source_title,
                ev.imported_file_id,
                ev.imported_path,
                ev.dropped_path,
                ev.renamed_from,
                ev.renamed_to,
                ev.delete_reason,
                ev.indexer,
                ev.download_client_name,
            ]
        )
    doc = {
        "v": BLOB_VERSION,
        "key": key,
        "newest": iso(state.newest),
        "full_synced_at": iso(state.full_synced_at),
        "synced_at": iso(state.synced_at),
        "ids": deltas,
        "events": events,
        "library": _encode_library(state.library),
    }
    return zlib.compress(json.dumps(doc, separators=(",", ":")).encode(), 6)


def decode_state(blob: bytes | None, key: str, instance_id: int) -> HistoryState | None:
    """The state in ``blob`` if it belongs to ``key`` and decodes cleanly, else None (never raises)."""
    if not blob:
        return None
    try:
        doc = json.loads(zlib.decompress(blob, bufsize=1 << 20))
        if not isinstance(doc, dict) or doc.get("v") != BLOB_VERSION or doc.get("key") != key:
            return None
        ids: set[int] = set()
        cur = 0
        for d in doc["ids"]:
            cur += int(d)
            ids.add(cur)
        events: dict[int, ArrHistoryEvent] = {}
        for row in doc["events"]:
            if len(row) != len(EVENT_FIELDS):
                return None
            v = dict(zip(EVENT_FIELDS, row, strict=True))
            ev = ArrHistoryEvent(
                instance_id=instance_id,
                event_id=int(v["event_id"]),
                event_type=HistoryEventType(v["event_type"]),
                occurred_at=_dt(v["occurred_at"]),
                media=MediaRef(instance_id, MediaType(v["media_type"]), int(v["media_id"])),
                download_id=v["download_id"],
                source_title=v["source_title"],
                imported_file_id=v["imported_file_id"],
                imported_path=v["imported_path"],
                dropped_path=v["dropped_path"],
                renamed_from=v["renamed_from"],
                renamed_to=v["renamed_to"],
                delete_reason=v["delete_reason"],
                indexer=v["indexer"],
                download_client_name=v["download_client_name"],
            )
            if ev.event_id not in ids:
                return None
            events[ev.event_id] = ev
        newest = _dt(doc["newest"]) if doc["newest"] else None
        return HistoryState(
            events=events,
            known_ids=ids,
            newest=newest,
            full_synced_at=_dt(doc["full_synced_at"]),
            synced_at=_dt(doc["synced_at"]),
            library=_decode_library(doc.get("library"), instance_id),
        )
    except Exception:  # noqa: BLE001 - any corrupt/foreign blob just means "do a full read"
        return None


def _dt(value: str) -> datetime:
    d = datetime.fromisoformat(value)
    if d.tzinfo is None:
        raise ValueError("naive datetime in history blob")
    return d


def _encode_library(lib: LibraryState | None) -> dict | None:
    if lib is None:
        return None
    rows = []
    for sid, entry in lib.series.items():
        items = []
        for item in entry.items.values():
            f = item.current_file
            items.append(
                [
                    item.media.media_id,
                    item.title,
                    f.file_id if f else None,
                    f.path if f else None,
                    f.size_bytes if f else None,
                    f.date_added.isoformat() if f and f.date_added else None,
                ]
            )
        rows.append([sid, entry.fingerprint, items])
    return {"full_at": lib.full_at.isoformat(), "series": rows}


def _decode_library(doc: object, instance_id: int) -> LibraryState | None:
    if not isinstance(doc, dict):
        return None
    series: dict[int, SeriesEntry] = {}
    for sid, fp, items in doc["series"]:
        out: dict[MediaRef, LibraryItem] = {}
        for media_id, title, file_id, path, size, added in items:
            ref = MediaRef(instance_id, MediaType.EPISODE, int(media_id))
            current = (
                MediaFile(int(file_id), str(path), size, _dt(added) if added else None) if file_id is not None else None
            )
            out[ref] = LibraryItem(media=ref, title=str(title), current_file=current)
        series[int(sid)] = SeriesEntry(str(fp), out)
    return LibraryState(full_at=_dt(doc["full_at"]), series=series)
