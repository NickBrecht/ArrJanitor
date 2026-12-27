"""Map Sonarr/Radarr v3 JSON records to contract dataclasses.

Shapes verified against sanitized real Sonarr 4.0.20 and Radarr 7.0.3 responses:
- history record: ``id``, ``date`` ("2026-12-26T13:08:52Z"), ``eventType`` (camelCase string), ``downloadId``
  (UPPERCASE hex; key absent on file-deleted records), ``sourceTitle``, ``episodeId`` + ``seriesId`` (Sonarr)
  or ``movieId`` (Radarr), and ``data`` whose values are strings or null (``fileId``/``size`` are strings;
  ``releaseGroup``/``indexer`` may be null).
- import ``data``: ``importedPath``, ``droppedPath``, ``fileId`` (-> imported_file_id), ``downloadClient``,
  ``downloadClientName``.
- delete ``data``: ``reason`` ("Upgrade", "MissingFromDisk", ...).
- grab ``data``: ``indexer``, ``downloadClient``, ``downloadClientName``, ``torrentInfoHash``.
- rename ``data``: ``sourcePath`` (old absolute path, also the record's ``sourceTitle``), ``path`` (new), plus
  ``sourceRelativePath``/``relativePath``; verified on real Sonarr ``episodeFileRenamed`` records. Radarr
  ``movieFileRenamed`` is assumed to use the same keys (no real record).
- event types are mapped from the ``eventType`` STRING; the integer filter enums differ between the apps.
"""

from __future__ import annotations

from typing import Any

from arrjanitor.contracts.models import (
    ArrHistoryEvent,
    HistoryEventType,
    LibraryItem,
    MediaFile,
    MediaRef,
    MediaType,
    normalize_hash,
    normalize_path,
)

from ..common import parse_dt, to_int

EVENT_TYPES: dict[str, HistoryEventType] = {
    "grabbed": HistoryEventType.GRABBED,
    "downloadfolderimported": HistoryEventType.IMPORTED,
    "seriesfolderimported": HistoryEventType.IMPORTED,
    "moviefolderimported": HistoryEventType.IMPORTED,
    "downloadfailed": HistoryEventType.DOWNLOAD_FAILED,
    "episodefiledeleted": HistoryEventType.FILE_DELETED,
    "moviefiledeleted": HistoryEventType.FILE_DELETED,
    "episodefilerenamed": HistoryEventType.FILE_RENAMED,
    "moviefilerenamed": HistoryEventType.FILE_RENAMED,
    "downloadignored": HistoryEventType.IGNORED,
}


def map_event_type(value: Any) -> HistoryEventType:
    if isinstance(value, str):
        return EVENT_TYPES.get(value.strip().lower(), HistoryEventType.OTHER)
    return HistoryEventType.OTHER


def _str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def parse_history_record(record: Any, *, instance_id: int, media_type: MediaType) -> ArrHistoryEvent | None:
    """One history record -> ArrHistoryEvent, or None if it is OTHER or unusable (no id/date/media)."""
    if not isinstance(record, dict):
        return None
    event_type = map_event_type(record.get("eventType"))
    if event_type is HistoryEventType.OTHER:
        return None
    event_id = to_int(record.get("id"))
    occurred_at = parse_dt(record.get("date"))
    media_key = "episodeId" if media_type is MediaType.EPISODE else "movieId"
    media_id = to_int(record.get(media_key))
    if event_id is None or occurred_at is None or not media_id:
        return None
    data = record.get("data")
    if not isinstance(data, dict):
        data = {}
    ev: dict[str, Any] = {}
    if event_type is HistoryEventType.IMPORTED:
        file_id = to_int(_str(data.get("fileId")))  # a string in the real API ("221517")
        ev["imported_file_id"] = file_id if file_id and file_id > 0 else None
        ev["imported_path"] = normalize_path(_str(data.get("importedPath")))
        ev["dropped_path"] = normalize_path(_str(data.get("droppedPath")))
    elif event_type is HistoryEventType.FILE_RENAMED:
        ev["renamed_from"] = normalize_path(_str(data.get("sourcePath")))
        ev["renamed_to"] = normalize_path(_str(data.get("path")))
    elif event_type is HistoryEventType.FILE_DELETED:
        ev["delete_reason"] = _str(data.get("reason"))
    elif event_type is HistoryEventType.GRABBED:
        ev["indexer"] = _str(data.get("indexer"))
    if event_type in (HistoryEventType.GRABBED, HistoryEventType.IMPORTED):
        ev["download_client_name"] = _str(data.get("downloadClientName")) or _str(data.get("downloadClient"))
    return ArrHistoryEvent(
        instance_id=instance_id,
        event_id=event_id,
        event_type=event_type,
        occurred_at=occurred_at,
        media=MediaRef(instance_id, media_type, media_id),
        download_id=normalize_hash(_str(record.get("downloadId"))),
        source_title=_str(record.get("sourceTitle")),
        **ev,
    )


def parse_media_file(obj: Any) -> MediaFile | None:
    if not isinstance(obj, dict):
        return None
    file_id = to_int(obj.get("id"))
    path = normalize_path(_str(obj.get("path")))
    if not file_id or not path:
        return None
    return MediaFile(
        file_id=file_id,
        path=path,
        size_bytes=to_int(obj.get("size")),
        date_added=parse_dt(obj.get("dateAdded")),
    )


def episode_title(series_title: str, episode: dict[str, Any]) -> str:
    season = to_int(episode.get("seasonNumber")) or 0
    number = to_int(episode.get("episodeNumber")) or 0
    title = _str(episode.get("title"))
    base = f"{series_title} - S{season:02d}E{number:02d}"
    return f"{base} - {title}" if title else base


def movie_title(movie: dict[str, Any]) -> str:
    title = _str(movie.get("title")) or f"Movie {movie.get('id')}"
    year = to_int(movie.get("year"))
    return f"{title} ({year})" if year else title


def parse_sonarr_library(instance_id: int, series_title: str, episodes: Any, files: Any) -> dict[MediaRef, LibraryItem]:
    by_id: dict[int, MediaFile] = {}
    for f in files if isinstance(files, list) else []:
        mf = parse_media_file(f)
        if mf is not None:
            by_id[mf.file_id] = mf
    out: dict[MediaRef, LibraryItem] = {}
    for ep in episodes if isinstance(episodes, list) else []:
        if not isinstance(ep, dict):
            continue
        ep_id = to_int(ep.get("id"))
        if not ep_id:
            continue
        file_id = to_int(ep.get("episodeFileId")) or 0
        current = by_id.get(file_id) if file_id else None
        # episodeFileId set but the file is not in /episodefile: treat as "no file" (protective: MISSING)
        ref = MediaRef(instance_id, MediaType.EPISODE, ep_id)
        out[ref] = LibraryItem(media=ref, title=episode_title(series_title, ep), current_file=current)
    return out


def parse_radarr_library(instance_id: int, movies: Any) -> dict[MediaRef, LibraryItem]:
    out: dict[MediaRef, LibraryItem] = {}
    for mv in movies if isinstance(movies, list) else []:
        if not isinstance(mv, dict):
            continue
        movie_id = to_int(mv.get("id"))
        if not movie_id:
            continue
        current = parse_media_file(mv.get("movieFile")) if mv.get("hasFile") else None
        ref = MediaRef(instance_id, MediaType.MOVIE, movie_id)
        out[ref] = LibraryItem(media=ref, title=movie_title(mv), current_file=current)
    return out
