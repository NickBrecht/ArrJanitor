"""Domain value types shared by Integrations, Engine and the API layer.

Conventions (binding for every layer):
- All datetimes are timezone-aware UTC (``tzinfo=timezone.utc``). Naive datetimes are a bug.
- Torrent hashes / download ids are lowercase hex strings (``normalize_hash``).
- Sizes are integer bytes. Durations are ``timedelta``.
- Paths are strings exactly as the remote service reports them, normalised with ``normalize_path``.
- All types are frozen; collections are tuples / frozensets / read-only mappings.
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum


def normalize_hash(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().lower()
    return value or None


def normalize_path(value: str | None) -> str | None:
    """Unify separators, collapse '..'/'//' and drop a trailing slash. Case is preserved (Linux)."""
    if not value:
        return None
    p = value.replace("\\", "/")
    p = posixpath.normpath(p)
    return p


def tracker_host(url: str) -> str | None:
    """Lowercase hostname of an announce URL (http/https/udp) without a trailing dot, None if it has none.

    Engine rule matching and the persisted ``tracker_hosts`` both use this, so they always agree. Never log ``url``.
    """
    from urllib.parse import urlsplit

    try:
        host = urlsplit(url.strip()).hostname
    except ValueError:
        return None
    host = host.lower().rstrip(".") if host else None  # "Tracker.Example.org." -> "tracker.example.org"
    return host or None


def tracker_hosts(urls: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Distinct hosts in tracker order. This is the only tracker data that may be persisted or returned."""
    seen: dict[str, None] = {}
    for u in urls:
        h = tracker_host(u)
        if h:
            seen.setdefault(h, None)
    return tuple(seen)


# --------------------------------------------------------------------------------------------- enums


class ArrKind(StrEnum):
    SONARR = "sonarr"
    RADARR = "radarr"


class ClientKind(StrEnum):
    DELUGE = "deluge"
    QBITTORRENT = "qbittorrent"
    TRANSMISSION = "transmission"


class MediaServerKind(StrEnum):
    PLEX = "plex"  # Jellyfin/Emby later: same MediaServerClient protocol


class MediaType(StrEnum):
    EPISODE = "episode"
    MOVIE = "movie"


class HistoryEventType(StrEnum):
    """Normalised arr history event types.

    Sonarr v3 API eventType -> ours: grabbed->GRABBED, downloadFolderImported->IMPORTED,
    seriesFolderImported->IMPORTED (download_id usually None), downloadFailed->DOWNLOAD_FAILED,
    episodeFileDeleted->FILE_DELETED, episodeFileRenamed->FILE_RENAMED, downloadIgnored->IGNORED.
    Radarr: grabbed, downloadFolderImported, movieFolderImported, downloadFailed, movieFileDeleted,
    movieFileRenamed, downloadIgnored map the same way. Anything else -> OTHER (adapters may drop OTHER).
    """

    GRABBED = "grabbed"
    IMPORTED = "imported"
    DOWNLOAD_FAILED = "download_failed"
    FILE_DELETED = "file_deleted"
    FILE_RENAMED = "file_renamed"
    IGNORED = "ignored"
    OTHER = "other"


class TorrentState(StrEnum):
    DOWNLOADING = "downloading"
    SEEDING = "seeding"
    PAUSED = "paused"  # stopped/paused, see TorrentInfo.is_complete for completeness
    QUEUED = "queued"
    CHECKING = "checking"
    ERROR = "error"
    UNKNOWN = "unknown"


class RuleAction(StrEnum):
    REMOVE_WITH_DATA = "remove_with_data"
    REMOVE_KEEP_DATA = "remove_keep_data"
    PAUSE = "pause"
    TAG = "tag"  # add label/category/tag ``Rule.action_tag``; never deletes anything


class SeedRequirement(StrEnum):
    ALL = "all"  # every configured threshold must be met ("both")
    ANY = "any"  # at least one configured threshold must be met ("either")


class Mode(StrEnum):
    REPORT = "report"
    MANUAL = "manual"
    AUTO = "auto"


class CrossSeedPolicy(StrEnum):
    REMOVE_TORRENT_ONLY = "remove_torrent_only"  # downgrade remove_with_data -> remove_keep_data
    SKIP = "skip"  # do not act on the torrent at all


class ExclusionKind(StrEnum):
    LABEL = "label"  # matches TorrentInfo.category or any of TorrentInfo.tags, case-insensitive, exact
    HASH = "hash"  # matches TorrentInfo.hash


class MediaStatus(StrEnum):
    CURRENT = "current"  # the library file for this item came from the torrent
    REPLACED = "replaced"  # a later import from a different download produced the current file
    MISSING = "missing"  # item exists but has no file now
    REMOVED = "removed"  # item no longer in the library (series/movie deleted)
    UNKNOWN = "unknown"  # could not attribute the current file to any import


class DecisionStatus(StrEnum):
    KEEP = "keep"  # not superseded, or blocked permanently (exclusion / cross-seed skip)
    WAITING = "waiting"  # superseded, but grace / seed time / ratio not met yet
    ELIGIBLE = "eligible"  # superseded and all safety rules pass; may be planned


class ReasonCode(StrEnum):
    # detection (why a torrent is or is not superseded)
    NOT_GRABBED_BY_ARR = "not_grabbed_by_arr"
    NEVER_IMPORTED = "never_imported"
    STILL_CURRENT = "still_current"
    CURRENT_FILE_UNMATCHED = "current_file_unmatched"
    MEDIA_FILE_MISSING = "media_file_missing"
    MEDIA_REMOVED = "media_removed"
    IN_ARR_QUEUE = "in_arr_queue"
    INSTANCE_UNAVAILABLE = "instance_unavailable"
    STILL_IN_MEDIA_SERVER = "still_in_media_server"  # a media server still lists a file from this torrent
    MEDIA_SERVER_UNAVAILABLE = "media_server_unavailable"  # an enabled media server could not be read
    NOT_COMPLETE = "not_complete"
    SUPERSEDED = "superseded"
    # superseded cross-seeds (SPEC 5.6; only with Policy.clean_cross_seeds / ScanSnapshot.cross_seeds):
    SUPERSEDED_CROSS_SEED = "superseded_cross_seed"  # every media file proven by superseded arr-grabbed torrents
    CROSS_SEED_PARENT_NOT_SUPERSEDED = "cross_seed_parent_not_superseded"  # a matched grabbed torrent is not superseded
    CROSS_SEED_UNMATCHED = "cross_seed_unmatched"  # some media files match no grabbed torrent (or sizes unknown)
    # safety
    EXCLUDED_LABEL = "excluded_label"
    EXCLUDED_HASH = "excluded_hash"
    GRACE_NOT_ELAPSED = "grace_not_elapsed"
    SEED_TIME_NOT_MET = "seed_time_not_met"
    RATIO_NOT_MET = "ratio_not_met"
    SEED_DATA_UNKNOWN = "seed_data_unknown"
    CROSS_SEED_SKIPPED = "cross_seed_skipped"
    CROSS_SEED_DATA_KEPT = "cross_seed_data_kept"
    POSSIBLE_LINKED_COPY = "possible_linked_copy"  # same files in another dir of the same client (symlink risk)
    # SPEC 6.4b: may share data with a torrent of a client not read in this run (disabled / removed): data kept
    UNREAD_CLIENT_DATA_KEPT = "unread_client_data_kept"
    # SPEC 4.4: the client gave no usable file list for this torrent; its own data is never deleted
    FILE_LIST_UNUSABLE = "file_list_unusable"
    GROUP_WAITING = "group_waiting"  # SPEC 5.6 X9: data deleted together with its group once every member is eligible
    ELIGIBLE = "eligible"
    # planning
    CAP_REACHED = "cap_reached"
    NOT_APPROVED = "not_approved"
    REPORT_MODE = "report_mode"
    GROUP_INCOMPLETE = "group_incomplete"  # SPEC 5.6 X10: a data group can only be planned as a whole
    # runner (SPEC 4.4): a data-deleting action waits until every torrent's file list is known
    FILE_LISTS_INCOMPLETE = "file_lists_incomplete"


class ActionStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    DRY_RUN = "dry_run"  # would have been executed
    GONE = "gone"  # torrent vanished before execution (TorrentNotFoundError)
    ABORTED = "aborted"  # not attempted because the executor stopped (client unreachable)


# ---------------------------------------------------------------------------------------- configs
# Built by the API layer from DB rows and handed to Integrations' factories. Contain plaintext
# secrets: never log them, never return them from the API. repr() masks the secret.


@dataclass(frozen=True, slots=True)
class ArrInstanceConfig:
    id: int
    name: str
    kind: ArrKind
    url: str  # base URL incl. any URL base, e.g. "http://127.0.0.1:18989" or "http://h:8989/sonarr"
    api_key: str = field(repr=False)
    timeout_s: float = 30.0
    verify_tls: bool = True


@dataclass(frozen=True, slots=True)
class DownloadClientConfig:
    id: int
    name: str
    kind: ClientKind
    url: str  # Deluge: web UI base ("http://h:8112"); qBit: "http://h:8080"; Transmission: "http://h:9091"
    username: str | None = None  # Deluge: unused; qBit/Transmission: optional
    password: str | None = field(default=None, repr=False)
    timeout_s: float = 30.0
    verify_tls: bool = True


@dataclass(frozen=True, slots=True)
class ConnectionTestResult:
    ok: bool
    message: str  # human readable, no secrets
    version: str | None = None  # e.g. "4.0.10.2544", "2.1.1"


@dataclass(frozen=True, slots=True)
class SourceFailure:
    """An instance or client that could not be read during a scan."""

    source_kind: str  # "arr" | "client"
    source_id: int
    name: str
    error: str  # sanitized message


# ------------------------------------------------------------------------------------------- arr


@dataclass(frozen=True, slots=True, order=True)
class MediaRef:
    """One episode or one movie inside one arr instance."""

    instance_id: int
    media_type: MediaType
    media_id: int  # Sonarr episodeId / Radarr movieId


@dataclass(frozen=True, slots=True)
class ArrHistoryEvent:
    instance_id: int
    event_id: int  # arr history record id (unique per instance)
    event_type: HistoryEventType
    occurred_at: datetime
    media: MediaRef
    download_id: str | None  # normalize_hash(record.downloadId); None for folder/manual imports w/o id
    source_title: str | None = None
    # IMPORTED: id of the library file the import created (int(data.fileId); the arr sends it as a string),
    # library path written by the import (data.importedPath) and source (data.droppedPath)
    imported_file_id: int | None = None
    imported_path: str | None = None
    dropped_path: str | None = None
    # FILE_RENAMED: data.sourcePath -> data.path
    renamed_from: str | None = None
    renamed_to: str | None = None
    # FILE_DELETED: data.reason ("Upgrade" | "MissingFromDisk" | "Manual" | ...), verbatim
    delete_reason: str | None = None
    # GRABBED: informational
    indexer: str | None = None
    download_client_name: str | None = None


@dataclass(frozen=True, slots=True)
class MediaFile:
    file_id: int
    path: str  # normalised absolute path in the arr's namespace
    size_bytes: int | None  # arr episodefile.size / movieFile.size; SPEC 5.5 R12 compares it with the server's size
    date_added: datetime | None


@dataclass(frozen=True, slots=True)
class LibraryItem:
    media: MediaRef
    title: str  # "Show Name - S01E02 - Episode Title" / "Movie Title (2019)"
    current_file: MediaFile | None  # None = item exists but has no file


@dataclass(frozen=True, slots=True)
class ArrSnapshot:
    """Everything Engine needs from one arr instance, read during one scan."""

    instance_id: int
    kind: ArrKind
    name: str
    fetched_at: datetime
    events: tuple[ArrHistoryEvent, ...]  # full history, any order (Engine sorts)
    library: Mapping[MediaRef, LibraryItem]  # every episode/movie currently in the library
    queue_download_ids: frozenset[str] = frozenset()  # lowercase ids currently in the arr queue


# ---------------------------------------------------------------------------------- download client


@dataclass(frozen=True, slots=True)
class TorrentInfo:
    client_id: int
    hash: str  # lowercase info-hash (v1; for hybrid v2 torrents the id the arr uses)
    name: str
    save_path: str  # normalised directory the torrent saves into
    content_path: str  # normalised top-level data path (save_path/name for Deluge/Transmission)
    size_bytes: int  # total wanted size
    state: TorrentState
    progress: float  # 0.0 .. 1.0
    is_complete: bool  # all wanted pieces downloaded (progress == 1.0 and not checking)
    added_at: datetime | None
    completed_at: datetime | None  # None if never completed or unknown
    seeding_time: timedelta | None  # client-reported active seeding time, None if unsupported
    ratio: float | None  # None if unknown; adapters map negative/sentinel values to None
    uploaded_bytes: int | None
    # sanitized tracker URLs: ``scheme://host[:port]`` only, no path/query/userinfo (adapters strip passkeys before
    # the value leaves them). Still never returned by the API; ``tracker_host()`` works on these values.
    trackers: tuple[str, ...]
    category: str | None  # Deluge label, qBittorrent category, None for Transmission
    tags: tuple[str, ...] = ()  # qBittorrent tags, Transmission labels, () for Deluge
    # File list (two-phase, SPEC 4.4): ``list_torrents`` leaves both None; the runner fills them from its cache or
    # ``DownloadClientAdapter.fetch_files`` before Engine sees the snapshot. None = not fetched (unknown).
    files: tuple[str, ...] | None = None  # file paths relative to save_path
    # same order/length as ``files``; an entry is None when the client gave no usable size for that file (SPEC 4.4)
    file_sizes: tuple[int | None, ...] | None = None
    # SPEC 4.4: set when the client gave no usable file list for this torrent as a whole (not a list, or a file
    # without a name); then files == file_sizes == (). The torrent counts as indexed, is refetched every run (never
    # cached) and never deletes its own data (FILE_LIST_UNUSABLE). The text names the problem, never a file name.
    file_list_problem: str | None = None


@dataclass(frozen=True, slots=True)
class TorrentFiles:
    """Result of ``DownloadClientAdapter.fetch_files`` for one torrent."""

    files: tuple[str, ...]  # normalised, relative to save_path (same as TorrentInfo.files)
    sizes: tuple[int | None, ...]  # bytes, same order and length as ``files``; None = no usable size for that file
    problem: str | None = None  # whole list unusable (see TorrentInfo.file_list_problem); then files == sizes == ()

    def __post_init__(self) -> None:
        if len(self.files) != len(self.sizes):
            raise ValueError("TorrentFiles: files and sizes differ in length")


@dataclass(frozen=True, slots=True)
class ClientCapabilities:
    categories: bool  # supports a single label/category
    tags: bool  # supports multiple tags/labels
    pause: bool = True
    seeding_time: bool = True  # reports seeding_time natively


@dataclass(frozen=True, slots=True)
class ClientSnapshot:
    client_id: int
    kind: ClientKind
    name: str
    fetched_at: datetime
    torrents: tuple[TorrentInfo, ...]


# ------------------------------------------------------------------------------------ media server


@dataclass(frozen=True, slots=True)
class PathMapping:
    """Media-server path prefix -> arr path prefix (both absolute, normalised, no trailing slash)."""

    server_prefix: str
    arr_prefix: str


def apply_path_mappings(path: str, mappings: tuple[PathMapping, ...]) -> str:
    """Translate a media-server path into the arr namespace. Longest matching prefix wins; a prefix only
    matches whole path components ("/data/tv" matches "/data/tv/x" but not "/data/tv2/x"). Unmapped paths
    are returned normalised and unchanged."""
    p = normalize_path(path) or path
    best: PathMapping | None = None
    for m in mappings:
        sp = normalize_path(m.server_prefix) or m.server_prefix
        if (p == sp or p.startswith(sp.rstrip("/") + "/")) and (best is None or len(sp) > len(best.server_prefix)):
            best = PathMapping(sp, normalize_path(m.arr_prefix) or m.arr_prefix)
    if best is None:
        return p
    rest = p[len(best.server_prefix) :].lstrip("/")
    return normalize_path(f"{best.arr_prefix}/{rest}") if rest else best.arr_prefix


@dataclass(frozen=True, slots=True)
class MediaServerConfig:
    id: int
    name: str
    kind: MediaServerKind
    url: str  # e.g. "http://127.0.0.1:32400"
    token: str = field(repr=False)  # Plex: X-Plex-Token header only, never a query parameter, never logged
    path_mappings: tuple[PathMapping, ...] = ()
    timeout_s: float = 60.0
    verify_tls: bool = True


@dataclass(frozen=True, slots=True)
class MediaServerFile:
    """One file (Plex: one Media/Part) of a movie or episode in a media-server library."""

    path: str  # normalised, in the MEDIA SERVER's namespace (Engine applies path mappings)
    size_bytes: int | None  # Plex Part.size; None if unknown (R12: unknown never discounts a path match)
    item_key: str  # Plex ratingKey
    item_title: str  # "Show - S01E02 - Title" / "Movie (2024)"
    library: str  # section title, e.g. "Movies"
    media_type: MediaType | None = None


@dataclass(frozen=True, slots=True)
class MediaServerSnapshot:
    server_id: int
    kind: MediaServerKind
    name: str
    fetched_at: datetime
    path_mappings: tuple[PathMapping, ...]
    files: tuple[MediaServerFile, ...]


@dataclass(frozen=True, slots=True)
class PersistedParent:
    """SPEC 5.6 X6: an arr-grabbed torrent that proved a cross-seed while present and is no longer in any client
    that was read successfully. Stored by the runner (table ``cross_seed_link``); re-verified every run."""

    client_id: int
    hash: str
    name: str
    size_bytes: int
    files: tuple[str, ...]  # as TorrentInfo.files when last seen
    file_sizes: tuple[int | None, ...]  # None = size unknown (SPEC 4.4)
    instance_ids: tuple[int, ...]  # instances that grabbed it, sorted
    media: tuple[MediaRef, ...]  # items it fed (imports), sorted
    superseded: bool  # verdict when last evaluated while present (or last re-verified)
    superseded_at: datetime | None
    children: tuple[tuple[int, str], ...]  # cross-seed keys linked while it was present; only these may use it


@dataclass(frozen=True, slots=True)
class CrossSeedInput:
    """Present iff the ``clean_cross_seeds`` setting is on (SPEC 5.6). None = feature off, behaviour unchanged."""

    file_lists_complete: bool  # False while any enabled client is still indexing (X4: no cross-seed candidates)
    absent_parents: tuple[PersistedParent, ...] = ()  # sorted by (client_id, hash)


@dataclass(frozen=True, slots=True)
class UnreadClient:
    """SPEC 6.4b: a download client that held torrents but is not read in this run (disabled, or removed from
    ArrJanitor within RETIRED_TORRENT_DAYS). Its last-seen torrents are possible users of data, never candidates.

    ``client_id`` is the client's id when disabled, and minus its former id when removed (never equal to a live
    client id); every torrent in ``torrents`` carries the same ``client_id``. ``files``/``file_sizes`` are the cached
    lists where they were known (None otherwise); ``trackers`` is always () and states are as last seen."""

    client_id: int
    name: str
    reason: str  # "disabled" | "removed"
    last_seen_at: datetime | None  # newest last-seen time of its torrents
    torrents: tuple[TorrentInfo, ...]


RETIRED_TORRENT_DAYS = 30  # how long a removed client's torrents keep protecting data (SPEC 6.4b)


@dataclass(frozen=True, slots=True)
class ScanSnapshot:
    """Input to Engine for one run. Built by the API/runner layer from Integrations output."""

    arr: tuple[ArrSnapshot, ...]
    clients: tuple[ClientSnapshot, ...]
    failures: tuple[SourceFailure, ...] = ()  # source_kind: "arr" | "client" | "media_server"
    media_servers: tuple[MediaServerSnapshot, ...] = ()  # enabled servers read successfully
    cross_seeds: CrossSeedInput | None = None  # SPEC 5.6; None = superseded cross-seed detection off
    unread_clients: tuple[UnreadClient, ...] = ()  # SPEC 6.4b; sorted by client_id


# ------------------------------------------------------------------------------------------ policy


@dataclass(frozen=True, slots=True)
class Rule:
    id: int
    name: str
    is_default: bool
    priority: int  # lower first; default rule is always evaluated last regardless of priority
    tracker_patterns: tuple[str, ...]  # see SPEC "Tracker matching"; empty for the default rule
    min_seed_time: timedelta | None
    min_ratio: float | None
    seed_requirement: SeedRequirement
    grace: timedelta  # counted from superseded_at
    action: RuleAction
    action_tag: str | None = None  # required when action == TAG
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class Exclusion:
    kind: ExclusionKind
    value: str


@dataclass(frozen=True, slots=True)
class Policy:
    rules: tuple[Rule, ...]  # must contain exactly one enabled default rule
    exclusions: tuple[Exclusion, ...]
    cross_seed_policy: CrossSeedPolicy = CrossSeedPolicy.REMOVE_TORRENT_ONLY
    max_actions_per_run: int = 10  # 0 = plan nothing
    # Owner declares that same-client cross-seeds in other directories are hardlinks or copies, never symlinks
    # (SPEC 6.4 "possible linked copies"). Default False = protective: such data is kept. Only literal True counts.
    cross_seeds_use_hardlinks: bool = False
    # SPEC 5.6: superseded cross-seeds can become candidates; data groups are removed together (X9-X11).
    # False = behaviour identical to 2.0.0-rc.1.
    clean_cross_seeds: bool = False
