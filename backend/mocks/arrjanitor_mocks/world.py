"""The mock world: one JSON document describing every mocked Sonarr/Radarr instance and download client.

All five mocks share one world so hashes line up across them. Build it in code with the builder methods
(``add_series``, ``add_episode``, ``add_movie``, ``add_torrent``, ``add_cross_seed``, ``remove_torrent``, ``grab``,
``import_``, ``rename``, ``move_file``, ``delete_file``, ``remove_media``, ``fail_download``, ``ignore_download``,
``queue``, ``advance``, ``add_magnet``, ``break_file_list``) or load it from a scenario file
with ``MockWorld.from_file``.

Broken file lists (SPEC 4.4 unknown sizes / unusable lists): ``world.break_file_list(client, hash, fault,
index=0)`` or, while running, ``POST <client mock>/__mock__/break_files {"hash", "fault", "index"}`` (fault null
restores). Faults: ``missing_size``, ``negative_size``, ``text_size`` (file ``index`` gets no usable size),
``missing_name`` (file ``index`` has no name), ``not_a_list`` (no file list). Stored per torrent
(``Torrent.file_fault``), so scenario files can carry them too.

Unreliable services (fields of the world, so scenario files and PUT /__mock__/world carry them): client
``list_fault``, ``load_steps``, ``late_torrents``, ``ignore_removals``, ``hosts``/``connected_host`` (Deluge),
``login_204`` (qBittorrent 5.2+); arr ``queue_fault``; torrent ``tracker_status`` (``set_tracker_status``,
``set_tracker_host_status``). Ready-made worlds: safety_scenarios.py.

Names: ``instances`` and ``clients`` are keyed by name. The default names equal the kinds ("sonarr",
"radarr", "deluge", "qbittorrent", "transmission"); add a second Sonarr with
``world.add_instance("sonarr-anime", "sonarr")`` (case D13).

Download ids are stored the way the *arrs store them: UPPERCASE (as in real Sonarr 4 / Radarr 7 history),
while the download clients report lowercase hashes (case D16 is therefore exercised by default).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

ArrKindName = Literal["sonarr", "radarr"]
ClientKindName = Literal["deluge", "qbittorrent", "transmission"]
TorrentStateName = Literal["seeding", "downloading", "paused", "queued", "checking", "moving", "error"]
# What a full torrent listing answers instead of the truth (single-torrent lookups stay correct): no torrents at all,
# or the last torrent as an unreadable row / a row without its hash / a row without its save path.
ListFault = Literal["empty", "malformed_row", "missing_hash", "missing_save_path"]
# short_page: totalRecords is right but a page comes back empty (page 2 onwards, or page 1 when all fit in one);
# changes_once / changes_always: totalRecords differs on page 2 of the first read / of every read.
QueueFault = Literal["short_page", "changes_once", "changes_always"]
# How a client may report a torrent's file list badly (rendered by every client mock, see clients_common):
# one file without a size / with a negative or non-numeric size / without a name, or no list at all.
FileFault = Literal["missing_size", "negative_size", "text_size", "missing_name", "not_a_list"]

DEFAULT_ANCHOR = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
# Where a cross-seed tool in link mode puts the torrents it injects: <link dir>/<tracker name>/<torrent data>,
# with hardlinks to the original's files (cross-seed v6 "linkDirs" layout). qBittorrent in another container sees
# the same folder under its own mount point.
LINK_DIR = "/downloads/cross-seed/linkdir"
QBIT_LINK_DIR = "/data/torrents/cross-seed/linkdir"

CREDENTIALS: dict[str, dict[str, str]] = {
    "sonarr": {"api_key": "mock-sonarr-key"},
    "radarr": {"api_key": "mock-radarr-key"},
    "deluge": {"password": "mock-deluge"},
    "qbittorrent": {"username": "admin", "password": "mock-qbit"},
    "transmission": {"username": "mock", "password": "mock-transmission"},
    "plex": {"token": "mock-plex-token"},
    "prowlarr": {"api_key": "mock-prowlarr-key"},
}
VERSIONS = {
    "sonarr": "4.0.20.2911",
    "radarr": "7.0.3.9950",
    "deluge": "2.1.1",
    "qbittorrent": "v5.0.2",
    "transmission": "4.0.6 (38c164933e)",
    "plex": "1.43.5.11079-b3b13e506",
    "prowlarr": "3.2.0.5840",
}


# ------------------------------------------------------------------------------------------------ arr
class Series(BaseModel):
    id: int
    title: str
    year: int | None = None
    path: str


class Episode(BaseModel):
    id: int
    series_id: int
    season: int
    episode: int
    title: str
    file_id: int = 0  # 0 = no file (Sonarr's episodeFileId)


class LibraryFile(BaseModel):
    id: int
    path: str
    size: int
    date_added: datetime
    quality: str = "WEBDL-1080p"
    release_group: str | None = None
    scene_name: str | None = None
    series_id: int | None = None  # Sonarr
    season: int | None = None  # Sonarr
    movie_id: int | None = None  # Radarr


class Movie(BaseModel):
    id: int
    title: str
    year: int
    path: str
    file_id: int = 0


class HistoryRecord(BaseModel):
    id: int
    event_type: str  # real camelCase string, e.g. "downloadFolderImported"
    date: datetime
    source_title: str
    download_id: str | None = None  # stored as the arr stores it (uppercase)
    episode_id: int | None = None
    series_id: int | None = None
    movie_id: int | None = None
    quality: str = "WEBDL-1080p"
    data: dict[str, str | None] = Field(default_factory=dict)


class QueueItem(BaseModel):
    id: int
    download_id: str | None
    title: str
    episode_id: int | None = None
    series_id: int | None = None
    movie_id: int | None = None
    status: str = "downloading"
    size: int = 1_000_000_000
    sizeleft: int = 500_000_000


class ArrState(BaseModel):
    kind: ArrKindName
    api_key: str
    version: str
    series: list[Series] = Field(default_factory=list)
    episodes: list[Episode] = Field(default_factory=list)
    movies: list[Movie] = Field(default_factory=list)
    files: list[LibraryFile] = Field(default_factory=list)
    history: list[HistoryRecord] = Field(default_factory=list)
    queue: list[QueueItem] = Field(default_factory=list)
    queue_fault: QueueFault | None = None

    def next_id(self, items: list[Any]) -> int:
        return max((i.id for i in items), default=0) + 1

    def file(self, file_id: int) -> LibraryFile | None:
        return next((f for f in self.files if f.id == file_id), None) if file_id else None

    def episode(self, episode_id: int) -> Episode:
        for e in self.episodes:
            if e.id == episode_id:
                return e
        raise KeyError(f"episode {episode_id} not in world")

    def movie(self, movie_id: int) -> Movie:
        for m in self.movies:
            if m.id == movie_id:
                return m
        raise KeyError(f"movie {movie_id} not in world")

    def series_of(self, series_id: int) -> Series:
        for s in self.series:
            if s.id == series_id:
                return s
        raise KeyError(f"series {series_id} not in world")


# ---------------------------------------------------------------------------------------- clients
class TorrentFile(BaseModel):
    path: str  # relative to save_path (includes the top folder for multi-file torrents)
    size: int


class Torrent(BaseModel):
    hash: str  # lowercase
    name: str
    save_path: str
    files: list[TorrentFile]
    state: TorrentStateName = "seeding"
    progress: float = 1.0  # 0..1
    added_at: datetime
    completed_at: datetime | None = None
    seeding_time_s: int = 0
    ratio: float | None = 1.0
    uploaded: int = 0
    trackers: list[str] = Field(default_factory=list)  # synthetic announce URLs with fake passkeys
    label: str | None = None  # Deluge label / qBittorrent category
    tags: list[str] = Field(default_factory=list)  # qBittorrent tags / Transmission labels
    error: bool = False
    file_fault: FileFault | None = None  # None = the file list is reported correctly
    file_fault_index: int = 0  # which file the per-file faults hit
    # Result of the latest announce in Deluge's wording: "" (nothing yet, e.g. after a restart), "Announce OK",
    # "Announce Sent", "Warning: ...", "Error: ...". It belongs to trackers[tracker_status_index]; the other trackers
    # announce fine (qBittorrent and Transmission report each tracker, Deluge only this one text).
    tracker_status: str = "Announce OK"
    tracker_status_index: int = 0
    # False: a magnet still fetching its metadata. ``name`` is its display name (or the hash) and ``files`` what it will
    # turn out to hold; clients report size 0 and no files until then
    has_metadata: bool = True
    # Seeders of the swarm as the tracker counts them, ourselves included; -1 = the tracker does not say. qBittorrent
    # then reports the seeders among its known peers instead: ``known_seeders``
    seeders: int = 12
    known_seeders: int = 0
    files_skipped: bool = False  # every file deselected: complete, wanted size 0

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files) if self.has_metadata else 0

    @property
    def wanted(self) -> int:
        return 0 if self.files_skipped else self.size


class DaemonHost(BaseModel):
    """An entry of the Deluge Web UI's Connection Manager."""

    id: str
    host: str = "127.0.0.1"
    port: int = 58846
    online: bool = True


class LateTorrent(BaseModel):
    after_listings: int  # joins the client once this many full listings have been answered
    torrent: Torrent


class ClientState(BaseModel):
    kind: ClientKindName
    username: str | None = None
    password: str
    version: str
    torrents: list[Torrent] = Field(default_factory=list)
    # Deluge
    daemon_connected: bool = False  # web UI must web.connect first (exercises the connect path)
    plugins: list[str] = Field(default_factory=lambda: ["Label", "Scheduler", "Stats", "ltConfig"])  # as real
    labels: list[str] = Field(default_factory=list)
    # status calls asking files/peers for more torrents than this fail like a stalled daemon
    max_heavy_torrents: int | None = None
    # Connection Manager entries; the mock always serves the same torrents, whichever daemon is connected
    hosts: list[DaemonHost] = Field(default_factory=lambda: [DaemonHost(id="c4f1d2e3b4a5968778695a4b3c2d1e0f")])
    connected_host: str | None = None  # id; None while daemon_connected = the first host
    # Every client: listing behaviour
    list_fault: ListFault | None = None
    load_steps: list[int] = Field(default_factory=list)  # torrents shown by the next full listings, one entry each
    late_torrents: list[LateTorrent] = Field(default_factory=list)
    listings: int = 0  # full listings answered so far
    ignore_removals: bool = False  # removal is answered OK, but the torrent stays listed
    # qBittorrent
    login_204: bool = False  # 5.2+: login answers 204 without a body, 401 on bad credentials
    webapi_version: str = "2.11.2"  # >= 2.11 -> /torrents/stop, else /torrents/pause
    sync_trackers: bool = True  # /sync/maindata carries the {announce URL: [hashes]} map (qBittorrent 4.5+?)
    # Transmission
    rpc_version: int = 17
    rpc_dialect: Literal["legacy", "jsonrpc2_only"] = "legacy"  # jsonrpc2_only: a 4.1+ build that refuses legacy

    # data paths deleted by "remove with data" (content roots, in removal order)
    deleted_data: list[str] = Field(default_factory=list)

    def torrent(self, h: str) -> Torrent | None:
        h = h.lower()
        return next((t for t in self.torrents if t.hash == h), None)

    def listing(self) -> list[Torrent]:
        """The torrents a full listing shows now (load_steps, late_torrents, list_fault "empty"); counts it."""
        for late in [x for x in self.late_torrents if x.after_listings <= self.listings]:
            self.torrents.append(late.torrent)
            self.late_torrents.remove(late)
        self.listings += 1
        if self.list_fault == "empty":
            return []
        return self.torrents[: self.load_steps.pop(0)] if self.load_steps else list(self.torrents)

    def remove(self, h: str, *, delete_data: bool) -> Torrent | None:
        """Remove a torrent as the real client does: it is gone from every later listing. With ``delete_data`` its
        data path is deleted, so any other torrent of this client whose data lives under the same path loses its
        files and goes to the error state ("missing files"). Torrents elsewhere (a link dir holding hardlinks, or
        another client) are not affected. Returns the removed torrent, None if the hash is unknown."""
        t = self.torrent(h)
        if t is None:
            return None
        if self.ignore_removals:
            return t
        self.torrents.remove(t)
        if delete_data:
            root = _content_root(t)
            self.deleted_data.append(root)
            for other in self.torrents:
                o = _content_root(other)
                if o == root or o.startswith(root + "/") or root.startswith(o + "/"):
                    other.state = "paused"  # the client stops it: files missing
                    other.error = True
        return t


# -------------------------------------------------------------------------------------------- plex
class PlexPart(BaseModel):
    file: str  # path in the media server's namespace
    size: int


class PlexItem(BaseModel):
    rating_key: int
    type: Literal["movie", "episode"]
    title: str
    year: int | None = None
    grandparent_title: str | None = None  # show title (episodes)
    parent_index: int | None = None  # season
    index: int | None = None  # episode number
    media: list[list[PlexPart]] = Field(default_factory=list)  # one entry per Media (version), each with Parts
    added_at: datetime = DEFAULT_ANCHOR


class PlexSection(BaseModel):
    key: str
    type: Literal["movie", "show", "artist", "photo"]
    title: str
    locations: list[str] = Field(default_factory=list)
    uuid: str = ""
    items: list[PlexItem] = Field(default_factory=list)


class PlexServer(BaseModel):
    name: str = "plex"
    token: str = CREDENTIALS["plex"]["token"]
    version: str = VERSIONS["plex"]
    machine_identifier: str = "0123456789abcdef0123456789abcdef01234567"
    sections: list[PlexSection] = Field(default_factory=list)

    def section(self, title: str) -> PlexSection:
        for s in self.sections:
            if s.title == title:
                return s
        raise KeyError(f"Plex section {title!r} not in server {self.name!r}")

    def next_key(self) -> int:
        return max((i.rating_key for s in self.sections for i in s.items), default=50000) + 1


# ---------------------------------------------------------------------------------------- prowlarr
IndexerFailure = Literal["http_error", "unreadable", "silent"]


class ProwlarrRelease(BaseModel):
    title: str
    size: int
    info_hash: str
    seeders: int = 5
    freeleech: bool = False
    unsearchable: bool = False  # alive, but the site's search does not return it (seen for about 1 in 24)


class ProwlarrIndexer(BaseModel):
    id: int
    name: str
    base_url: str
    enabled: bool = True
    privacy: Literal["private", "semiPrivate", "public"] = "private"
    gives_hashes: bool = True
    only_freeleech: bool = False
    whole_words: bool = False  # "S01" finds only the season pack; False: also "S01E05" (sites differ)
    page_size: int | None = None  # the site silently cuts longer lists here; Prowlarr's ``limit`` never cuts
    query_limit: int | None = None
    queries: int = 0  # done so far
    blocked: bool = False  # after failures: Prowlarr does not ask it
    # What Prowlarr makes of a failure; the search answers 200 and [] every time. http_error: history record with
    # successful false; unreadable: successful true and 0 results, then blocked; silent (login refused, timeout): no
    # record, then blocked
    failure: IndexerFailure | None = None
    releases: list[ProwlarrRelease] = Field(default_factory=list)


class ProwlarrRecord(BaseModel):
    id: int
    indexer_id: int
    date: datetime
    query: str
    results: int
    successful: bool


class ProwlarrServer(BaseModel):
    name: str = "prowlarr"
    api_key: str = CREDENTIALS["prowlarr"]["api_key"]
    version: str = VERSIONS["prowlarr"]
    indexers: list[ProwlarrIndexer] = Field(default_factory=list)
    history: list[ProwlarrRecord] = Field(default_factory=list)

    def indexer(self, name: str) -> ProwlarrIndexer:
        return next(i for i in self.indexers if i.name == name)

    def add_indexer(self, name: str, **kw: Any) -> ProwlarrIndexer:
        i = max((x.id for x in self.indexers), default=0) + 1
        x = ProwlarrIndexer(id=i, name=name, base_url=kw.pop("base_url", f"https://{name.lower()}.example/"), **kw)
        self.indexers.append(x)
        return x


# ------------------------------------------------------------------------------------------- world
class MockWorld(BaseModel):
    anchor: datetime = DEFAULT_ANCHOR  # scenario "now"; rebase() shifts every date relative to it
    cursor: datetime = DEFAULT_ANCHOR - timedelta(days=60)  # builder clock for events without at=
    instances: dict[str, ArrState] = Field(default_factory=dict)
    clients: dict[str, ClientState] = Field(default_factory=dict)
    plex: list[PlexServer] = Field(default_factory=list)
    prowlarr: ProwlarrServer | None = None
    # scenario metadata (ignored by the mocks): role -> lowercase hash (e.g. "original", "cross_seed_b") and a
    # short description of the expected outcome and any settings the case needs
    roles: dict[str, str] = Field(default_factory=dict)
    notes: str = ""

    # --------------------------------------------------------------------------------------- io
    @classmethod
    def from_file(cls, path: str | Path, *, rebase_to: datetime | None = None) -> MockWorld:
        world = cls.model_validate_json(Path(path).read_text(encoding="utf-8"))
        return world.rebased(rebase_to) if rebase_to is not None else world

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=1, sort_keys=False) + "\n"

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_json(), encoding="utf-8")

    def copy_world(self) -> MockWorld:
        return MockWorld.model_validate_json(self.model_dump_json())

    def rebased(self, now: datetime) -> MockWorld:
        """Copy with every datetime shifted so that ``anchor`` becomes ``now`` (keeps relative ages)."""
        delta = now - self.anchor
        data = self.model_dump()

        def shift(obj: Any) -> Any:
            if isinstance(obj, datetime):
                return obj + delta
            if isinstance(obj, dict):
                return {k: shift(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [shift(v) for v in obj]
            return obj

        return MockWorld.model_validate(shift(data))

    def advance(self, **delta: float) -> MockWorld:
        """Let time pass (``days=5``): every recorded date moves ``delta`` into the past while ``anchor`` ("now")
        stays, and every complete torrent that is seeding gains ``delta`` of seeding time. Use it to make a
        torrent reach its seed-time rule or grace period between two runs. Changes this world in place."""
        step = timedelta(**delta)
        anchor = self.anchor
        shifted = self.rebased(anchor - step)
        for field_name in type(self).model_fields:
            setattr(self, field_name, getattr(shifted, field_name))
        self.anchor = anchor
        secs = int(step.total_seconds())
        for c in self.clients.values():
            for t in c.torrents:
                if t.state == "seeding" and t.progress >= 1:
                    t.seeding_time_s += secs
        return self

    # --------------------------------------------------------------------------- containers
    def add_instance(self, name: str, kind: ArrKindName) -> ArrState:
        if name not in self.instances:
            key = CREDENTIALS[kind]["api_key"] if name == kind else f"mock-{name}-key"
            self.instances[name] = ArrState(kind=kind, api_key=key, version=VERSIONS[kind])
        return self.instances[name]

    def add_client(self, name: str, kind: ClientKindName) -> ClientState:
        if name not in self.clients:
            creds = CREDENTIALS[kind]
            self.clients[name] = ClientState(
                kind=kind, username=creds.get("username"), password=creds["password"], version=VERSIONS[kind]
            )
        return self.clients[name]

    def _arr(self, name: str, kind: ArrKindName | None = None) -> ArrState:
        if name not in self.instances:
            if kind is None and name in ("sonarr", "radarr"):
                kind = name  # type: ignore[assignment]
            if kind is None:
                raise KeyError(f"instance {name!r} not in world; call add_instance first")
            return self.add_instance(name, kind)
        return self.instances[name]

    def _client(self, name: str) -> ClientState:
        if name not in self.clients:
            if name in ("deluge", "qbittorrent", "transmission"):
                return self.add_client(name, name)  # type: ignore[arg-type]
            raise KeyError(f"client {name!r} not in world; call add_client first")
        return self.clients[name]

    def _at(self, at: datetime | None) -> datetime:
        if at is None:
            self.cursor = self.cursor + timedelta(minutes=10)
            return self.cursor
        if at.tzinfo is None:
            raise ValueError("naive datetime")
        if at > self.cursor:
            self.cursor = at
        return at

    def tick(self, **delta: float) -> datetime:
        self.cursor = self.cursor + timedelta(**delta)
        return self.cursor

    # ------------------------------------------------------------------------------- library
    def add_series(
        self, title: str, *, instance: str = "sonarr", year: int | None = None, path: str | None = None
    ) -> int:
        arr = self._arr(instance, "sonarr")
        sid = arr.next_id(arr.series)
        arr.series.append(Series(id=sid, title=title, year=year, path=path or f"/media/tv/{title}"))
        return sid

    def add_episode(
        self, series_id: int, season: int, episode: int, *, title: str | None = None, instance: str = "sonarr"
    ) -> int:
        arr = self._arr(instance, "sonarr")
        arr.series_of(series_id)
        eid = arr.next_id(arr.episodes) if arr.episodes else series_id * 1000 + 1
        arr.episodes.append(
            Episode(id=eid, series_id=series_id, season=season, episode=episode, title=title or f"Episode {episode}")
        )
        return eid

    def add_episodes(self, series_id: int, season: int, count: int, *, instance: str = "sonarr") -> list[int]:
        return [self.add_episode(series_id, season, n, instance=instance) for n in range(1, count + 1)]

    def add_movie(self, title: str, year: int, *, instance: str = "radarr", path: str | None = None) -> int:
        arr = self._arr(instance, "radarr")
        mid = arr.next_id(arr.movies) if arr.movies else 100
        arr.movies.append(Movie(id=mid, title=title, year=year, path=path or f"/media/movies/{title} ({year})"))
        return mid

    # ------------------------------------------------------------------------------- torrents
    def add_torrent(
        self,
        client: str,
        name: str,
        *,
        hash: str | None = None,  # noqa: A002 - domain name
        files: list[tuple[str, int]] | None = None,
        size: int = 2_000_000_000,
        save_path: str = "/downloads/complete",
        state: TorrentStateName = "seeding",
        progress: float = 1.0,
        added_at: datetime | None = None,
        completed_at: datetime | None = None,
        seeding_time: timedelta | None = None,
        ratio: float | None = 1.5,
        uploaded: int | None = None,
        trackers: list[str] | None = None,
        label: str | None = None,
        tags: list[str] | None = None,
    ) -> str:
        """Add a torrent; returns its lowercase hash. ``files`` paths are relative to the top folder."""
        c = self._client(client)
        h = (hash or _fake_hash(f"{client}:{name}:{len(c.torrents)}")).lower()
        if files is None:
            single = name.lower().endswith((".mkv", ".mp4", ".avi", ".ts"))
            tfiles = [TorrentFile(path=name if single else f"{name}/{name}.mkv", size=size)]
        else:
            tfiles = [TorrentFile(path=f"{name}/{p}", size=s) for p, s in files]
        added = added_at or (self.cursor - timedelta(minutes=5))
        done = completed_at if completed_at is not None else (added + timedelta(minutes=5) if progress >= 1 else None)
        if seeding_time is None and done is not None:
            seeding_time = max(timedelta(0), self.anchor - done)
        total = sum(f.size for f in tfiles)
        c.torrents.append(
            Torrent(
                hash=h,
                name=name,
                save_path=save_path,
                files=tfiles,
                state=state,
                progress=progress,
                added_at=added,
                completed_at=done,
                seeding_time_s=int(seeding_time.total_seconds()) if seeding_time else 0,
                ratio=ratio,
                uploaded=uploaded if uploaded is not None else int(total * (ratio or 0)),
                trackers=trackers if trackers is not None else [_fake_announce("tracker.example.org", h)],
                label=label,
                tags=list(tags or []),
            )
        )
        if label and c.kind == "deluge" and label not in c.labels:
            c.labels.append(label)
        return h

    def add_cross_seed(
        self,
        client: str,
        of_hash: str,
        *,
        hash: str | None = None,  # noqa: A002
        tracker_host: str = "other-tracker.example.net",
        label: str | None = "cross-seed",
        source_client: str | None = None,
        save_path: str | None = None,
        name: str | None = None,
        drop_files: tuple[str, ...] | list[str] = (),
        extra_files: list[tuple[str, int]] | None = None,
        added_at: datetime | None = None,
        seeding_time: timedelta | None = None,
        ratio: float | None = None,
        uploaded: int | None = None,
        tags: list[str] | None = None,
    ) -> str:
        """A torrent with the same data as ``of_hash`` from another tracker, not grabbed by any arr.

        With only the defaults it is an exact copy (name, save_path, files, dates, seed stats) with a new hash and
        tracker. Cross-seed tool shapes:
          ``save_path=link_dir("TrackerB")``: injected into a link folder (hardlinks to the original's files);
          ``name=``: the other tracker's torrent name; for a multi-file torrent the top folder follows it (file base
          names and sizes stay, which is what matching uses); for a single-file torrent it IS the file name;
          ``drop_files`` (base names) / ``extra_files`` ((path below the top folder, size)): a partial match, the
          other tracker's torrent lacks or adds files;
          ``added_at`` / ``seeding_time`` / ``ratio`` / ``uploaded``: its own seed stats (each tracker differs).
        """
        src = self._client(source_client or client).torrent(of_hash)
        if src is None:
            raise KeyError(f"torrent {of_hash} not in client {source_client or client}")
        c = self._client(client)
        seed = f"xseed:{of_hash}:{client}"
        h = (hash or _fake_hash(seed)).lower()
        n = 0
        while hash is None and any(x.torrent(h) is not None for x in self.clients.values()):
            n += 1
            h = _fake_hash(f"{seed}:{tracker_host}:{n}")
        t = src.model_copy(deep=True)
        t.hash = h
        t.trackers = [_fake_announce(tracker_host, h)]
        t.label = label
        t.tags = list(tags or [])
        multi = any("/" in f.path for f in src.files)
        if name is not None:
            if multi:
                t.files = [TorrentFile(path=f"{name}/{f.path.split('/', 1)[1]}", size=f.size) for f in t.files]
            else:
                t.files = [TorrentFile(path=name, size=f.size) for f in t.files]
            t.name = name
        if drop_files:
            drop = set(drop_files)
            t.files = [f for f in t.files if f.path.rsplit("/", 1)[-1] not in drop]
        if extra_files:
            top = t.files[0].path.split("/", 1)[0] if multi and t.files else t.name
            t.files += [TorrentFile(path=f"{top}/{p}", size=sz) for p, sz in extra_files]
        if not t.files:
            raise ValueError("a cross-seed needs at least one file")
        if save_path is not None:
            t.save_path = save_path
        if added_at is not None:
            t.added_at = added_at
            t.completed_at = added_at + timedelta(minutes=2)  # linked data: the recheck completes at once
            if seeding_time is None:
                seeding_time = max(timedelta(0), self.anchor - t.completed_at)
        if seeding_time is not None:
            t.seeding_time_s = int(seeding_time.total_seconds())
        if ratio is not None:
            t.ratio = ratio
            if uploaded is None:
                uploaded = int(t.size * ratio)
        if uploaded is not None:
            t.uploaded = uploaded
        c.torrents.append(t)
        if label and c.kind == "deluge" and label not in c.labels:
            c.labels.append(label)
        return h

    def remove_torrent(self, client: str, h: str, *, delete_data: bool = False) -> Torrent:
        """Remove a torrent by hand (as the user would in the client's UI); arr history is untouched."""
        t = self._client(client).remove(h, delete_data=delete_data)
        if t is None:
            raise KeyError(f"torrent {h} not in client {client}")
        return t

    def add_magnet(
        self, client: str, name: str | None = None, *, save_path: str = "/downloads/complete", **kw: Any
    ) -> str:
        """A magnet that has no metadata yet; without ``name`` the client shows its info-hash."""
        h = self.add_torrent(
            client,
            name or "magnet",
            files=[("data.bin", 1_000_000_000)],
            save_path=save_path,
            state=kw.pop("state", "downloading"),
            progress=0.0,
            ratio=None,
            **kw,
        )
        t = self.torrent(client, h)
        t.has_metadata, t.tracker_status = False, ""
        t.name = name or h
        t.files = [TorrentFile(path=f"{t.name}/data.bin", size=1_000_000_000)]
        return h

    def set_tracker_status(self, client: str, h: str, status: str, *, index: int = 0) -> None:
        """Latest announce result of torrent ``h`` in Deluge's wording (see Torrent.tracker_status)."""
        t = self.torrent(client, h)
        t.tracker_status, t.tracker_status_index = status, index

    def set_tracker_host_status(self, client: str, host: str, status: str) -> list[str]:
        """The same announce result for every torrent of ``client`` on tracker ``host``; returns their hashes."""
        out = []
        for t in self._client(client).torrents:
            for i, u in enumerate(t.trackers):
                if (urlsplit(u).hostname or "") == host:
                    t.tracker_status, t.tracker_status_index = status, i
                    out.append(t.hash)
                    break
        return out

    def break_file_list(self, client: str, h: str, fault: FileFault | None, *, index: int = 0) -> None:
        """Make the client report torrent ``h``'s file list badly (``fault``; None restores it). Per-file faults hit
        file ``index``; ``not_a_list`` replaces the whole list. Only file-list answers change (listing does not)."""
        t = self.torrent(client, h)
        if fault is not None and fault != "not_a_list" and not 0 <= index < len(t.files):
            raise IndexError(f"torrent {h} has {len(t.files)} file(s)")
        t.file_fault, t.file_fault_index = fault, index

    def torrent(self, client: str, h: str) -> Torrent:
        t = self._client(client).torrent(h)
        if t is None:
            raise KeyError(f"torrent {h} not in client {client}")
        return t

    # -------------------------------------------------------------------------------- history
    def _record(
        self,
        arr: ArrState,
        event_type: str,
        at: datetime,
        title: str,
        media_id: int,
        *,
        download_id: str | None,
        data: dict[str, str | None],
        quality: str = "WEBDL-1080p",
    ) -> int:
        rid = arr.next_id(arr.history) if arr.history else 1000
        data = dict(data)
        # per-app data keys as seen in real Sonarr 4.0.20 / Radarr 7.0.3 records
        if arr.kind == "sonarr" and event_type in ("episodeFileDeleted", "downloadIgnored"):
            data.setdefault("releaseType", "SingleEpisode")
        if arr.kind == "radarr" and event_type == "downloadIgnored":
            data.setdefault("indexer", "MockIndexer (Prowlarr)")
        rec = HistoryRecord(
            id=rid,
            event_type=event_type,
            date=at,
            source_title=title,
            download_id=download_id.upper() if download_id else None,
            quality=quality,
            data=data,
        )
        if arr.kind == "sonarr":
            rec.episode_id = media_id
            rec.series_id = arr.episode(media_id).series_id
        else:
            rec.movie_id = media_id
        arr.history.append(rec)
        return rid

    def _title_for(self, h: str | None, fallback: str) -> str:
        if h:
            for c in self.clients.values():
                t = c.torrent(h)
                if t is not None:
                    return t.name
        return fallback

    def grab(
        self,
        instance: str,
        h: str,
        media: int | list[int],
        *,
        at: datetime | None = None,
        title: str | None = None,
        quality: str = "WEBDL-1080p",
        client_name: str = "Deluge",
    ) -> list[int]:
        """One ``grabbed`` record per episode (Sonarr) / for the movie (Radarr)."""
        arr = self._arr(instance)
        when = self._at(at)
        title = title or self._title_for(h, "Release")
        size = str(self._size_for(h))
        ids = []
        for m in _as_list(media):
            data: dict[str, str | None] = {
                "indexer": "MockIndexer (Prowlarr)",
                "nzbInfoUrl": "https://indexer.example.org/details/1",
                "releaseGroup": _group(title),
                "age": "0",
                "ageHours": "1.5",
                "ageMinutes": "90",
                "publishedDate": _fmt(when - timedelta(hours=1)),
                "downloadClient": client_name,
                "downloadClientName": client_name,
                "size": size,
                "downloadUrl": "https://indexer.example.org/download/1",
                "guid": f"mock-{h}",
                "protocol": "2",
                "customFormatScore": "0",
                "releaseSource": "Rss",
                "indexerFlags": "0",
                "torrentInfoHash": h.upper(),
            }
            if arr.kind == "sonarr":
                data.update(
                    {
                        "tvdbId": "1",
                        "tvRageId": "0",
                        "imdbId": "tt0000001",
                        "seriesMatchType": "Id",
                        "releaseType": "SingleEpisode" if len(_as_list(media)) == 1 else "SeasonPack",
                    }
                )
            else:
                data.update({"tmdbId": "1", "imdbId": "tt0000001", "movieMatchType": "Id", "indexerId": "1"})
            ids.append(self._record(arr, "grabbed", when, title, m, download_id=h, data=data, quality=quality))
        return ids

    def _file_size_for(self, h: str | None) -> int:
        """Size of one library file imported from torrent ``h`` (largest file of the torrent)."""
        if h:
            for c in self.clients.values():
                t = c.torrent(h)
                if t is not None and t.files:
                    return max(f.size for f in t.files)
        return 1_000_000_000

    def _size_for(self, h: str | None) -> int:
        if h:
            for c in self.clients.values():
                t = c.torrent(h)
                if t is not None:
                    return t.size
        return 1_000_000_000

    def import_(
        self,
        instance: str,
        h: str | None,
        media: int | list[int],
        *,
        path: str | None = None,
        at: datetime | None = None,
        size: int | None = None,
        quality: str = "WEBDL-1080p",
        dropped_path: str | None = None,
        event_type: str | None = None,
        upgrade_reason: str = "Upgrade",
        client_name: str = "Deluge",
    ) -> int:
        """Import one library file for ``media`` (several episode ids = one multi-episode file).

        Writes one import record per episode (``downloadFolderImported``; ``event_type`` overrides, e.g.
        "seriesFolderImported"), replaces the previous file (with an ``*FileDeleted`` record, reason
        ``upgrade_reason``, one second earlier, like the real apps) and points the media at the new file.
        ``h=None`` models a manual import without download id (D11). Returns the new file id.
        """
        arr = self._arr(instance)
        when = self._at(at)
        items = _as_list(media)
        title = self._title_for(h, "Manual.Import")
        fsize = size if size is not None else self._file_size_for(h)
        fid = arr.next_id(arr.files) if arr.files else 5000
        if arr.kind == "sonarr":
            first = arr.episode(items[0])
            series = arr.series_of(first.series_id)
            nums = "".join(f"E{arr.episode(i).episode:02d}" for i in items)
            fpath = path or (
                f"{series.path}/Season {first.season}/{series.title} - S{first.season:02d}{nums} - "
                f"{first.title} {quality}.mkv"
            )
            new = LibraryFile(
                id=fid,
                path=fpath,
                size=fsize,
                date_added=when,
                quality=quality,
                release_group=_group(title),
                scene_name=title,
                series_id=series.id,
                season=first.season,
            )
            old_ids = {arr.episode(i).file_id for i in items} - {0}
        else:
            movie = arr.movie(items[0])
            fpath = path or f"{movie.path}/{title}.mkv"
            new = LibraryFile(
                id=fid,
                path=fpath,
                size=fsize,
                date_added=when,
                quality=quality,
                release_group=_group(title),
                scene_name=title,
                movie_id=movie.id,
            )
            old_ids = {movie.file_id} - {0}
        for oid in sorted(old_ids):
            self._drop_file(arr, oid, when - timedelta(seconds=1), upgrade_reason)
        arr.files.append(new)
        etype = event_type or "downloadFolderImported"
        drop = dropped_path or f"/downloads/complete/{title}/{fpath.rsplit('/', 1)[-1]}"
        for m in items:
            data: dict[str, str | None] = {
                "fileId": str(fid),
                "droppedPath": drop,
                "importedPath": fpath,
                "downloadClient": client_name,
                "downloadClientName": client_name,
                "releaseGroup": _group(title),
                "customFormatScore": "0",
                "size": str(fsize),
                "indexerFlags": "0",
            }
            if arr.kind == "sonarr":
                data["releaseType"] = "SingleEpisode" if len(items) == 1 else "MultiEpisode"
            self._record(arr, etype, when, title, m, download_id=h, data=data, quality=quality)
            if arr.kind == "sonarr":
                arr.episode(m).file_id = fid
            else:
                arr.movie(m).file_id = fid
        return fid

    def _drop_file(self, arr: ArrState, file_id: int, at: datetime, reason: str) -> None:
        f = arr.file(file_id)
        if f is None:
            return
        etype = "episodeFileDeleted" if arr.kind == "sonarr" else "movieFileDeleted"
        users = (
            [e.id for e in arr.episodes if e.file_id == file_id]
            if arr.kind == "sonarr"
            else [m.id for m in arr.movies if m.file_id == file_id]
        )
        for m in users:
            self._record(
                arr,
                etype,
                at,
                f.path,
                m,
                download_id=None,
                quality=f.quality,
                data={"reason": reason, "releaseGroup": f.release_group, "size": str(f.size), "indexerFlags": "0"},
            )
            if arr.kind == "sonarr":
                arr.episode(m).file_id = 0
            else:
                arr.movie(m).file_id = 0
        arr.files = [x for x in arr.files if x.id != file_id]

    def _current_file(self, arr: ArrState, media: int) -> LibraryFile:
        fid = arr.episode(media).file_id if arr.kind == "sonarr" else arr.movie(media).file_id
        f = arr.file(fid)
        if f is None:
            raise KeyError(f"media {media} has no file")
        return f

    def rename(self, instance: str, media: int, new_path: str, *, at: datetime | None = None) -> None:
        """Rename the current file (``*FileRenamed`` record with sourcePath/path, one per episode using it)."""
        arr = self._arr(instance)
        when = self._at(at)
        f = self._current_file(arr, media)
        old = f.path
        etype = "episodeFileRenamed" if arr.kind == "sonarr" else "movieFileRenamed"
        users = (
            [e.id for e in arr.episodes if e.file_id == f.id]
            if arr.kind == "sonarr"
            else [m.id for m in arr.movies if m.file_id == f.id]
        )
        root = (
            arr.series_of(f.series_id).path
            if arr.kind == "sonarr" and f.series_id
            else (arr.movie(media).path if arr.kind == "radarr" else "")
        )
        for m in users:
            self._record(
                arr,
                etype,
                when,
                old,
                m,
                download_id=None,
                quality=f.quality,
                data={
                    "sourcePath": old,
                    "sourceRelativePath": old.removeprefix(root + "/"),
                    "path": new_path,
                    "relativePath": new_path.removeprefix(root + "/"),
                    "releaseGroup": f.release_group,
                    "size": str(f.size),
                    "indexerFlags": "0",
                    # real Sonarr rename data has releaseType; Radarr rename data is unverified (no sample)
                    **({"releaseType": "SingleEpisode"} if arr.kind == "sonarr" else {}),
                },
            )
        f.path = new_path

    def move_file(self, instance: str, media: int, new_path: str) -> None:
        """Change the current file's path without any history record (root-folder move, case D8)."""
        self._current_file(self._arr(instance), media).path = new_path

    def delete_file(self, instance: str, media: int, *, reason: str = "Manual", at: datetime | None = None) -> None:
        arr = self._arr(instance)
        f = self._current_file(arr, media)
        self._drop_file(arr, f.id, self._at(at), reason)

    def remove_media(self, instance: str, media: int) -> None:
        """Delete an episode/movie from the library (history stays, like the real apps until housekeeping)."""
        arr = self._arr(instance)
        if arr.kind == "sonarr":
            e = arr.episode(media)
            arr.episodes = [x for x in arr.episodes if x.id != media]
            if e.file_id and not any(x.file_id == e.file_id for x in arr.episodes):
                arr.files = [f for f in arr.files if f.id != e.file_id]
        else:
            m = arr.movie(media)
            arr.movies = [x for x in arr.movies if x.id != media]
            arr.files = [f for f in arr.files if f.id != m.file_id]

    def fail_download(
        self,
        instance: str,
        h: str,
        media: int | list[int],
        *,
        at: datetime | None = None,
        message: str = "Manually marked as failed",
    ) -> list[int]:
        arr = self._arr(instance)
        when = self._at(at)
        title = self._title_for(h, "Release")
        return [
            self._record(
                arr,
                "downloadFailed",
                when,
                title,
                m,
                download_id=h,
                data={
                    "downloadClient": "Deluge",
                    "downloadClientName": "Deluge",
                    "message": message,
                    "releaseGroup": _group(title),
                    "size": str(self._size_for(h)),
                    **({"indexer": "MockIndexer (Prowlarr)"} if arr.kind == "radarr" else {}),
                },
            )
            for m in _as_list(media)
        ]

    def ignore_download(
        self, instance: str, h: str, media: int | list[int], *, at: datetime | None = None
    ) -> list[int]:
        arr = self._arr(instance)
        when = self._at(at)
        title = self._title_for(h, "Release")
        return [
            self._record(
                arr,
                "downloadIgnored",
                when,
                title,
                m,
                download_id=h,
                data={
                    "downloadClient": "Deluge",
                    "downloadClientName": "Deluge",
                    "message": "Manually ignored",
                    "releaseGroup": _group(title),
                    "size": str(self._size_for(h)),
                },
            )
            for m in _as_list(media)
        ]

    def queue(
        self,
        instance: str,
        h: str | None,
        media: int | None = None,
        *,
        title: str | None = None,
        status: str = "downloading",
    ) -> int:
        """Add a queue record (media None = an unknown item, only listed with includeUnknown*Items)."""
        arr = self._arr(instance)
        qid = arr.next_id(arr.queue) if arr.queue else 1
        item = QueueItem(
            id=qid, download_id=h.upper() if h else None, title=title or self._title_for(h, "Release"), status=status
        )
        if media is not None:
            if arr.kind == "sonarr":
                item.episode_id = media
                item.series_id = arr.episode(media).series_id
            else:
                item.movie_id = media
        arr.queue.append(item)
        return qid

    # ----------------------------------------------------------------------------------------- plex
    def add_plex(self, name: str = "plex") -> PlexServer:
        """A Plex server with "Movies" (key 1), "TV Shows" (key 2) and a "Music" library (skipped by clients)."""
        for p in self.plex:
            if p.name == name:
                return p
        token = CREDENTIALS["plex"]["token"] if name == "plex" else f"mock-{name}-token"
        srv = PlexServer(
            name=name,
            token=token,
            sections=[
                PlexSection(
                    key="1",
                    type="movie",
                    title="Movies",
                    locations=["/media/movies"],
                    uuid="00000000-0000-4000-8000-000000000001",
                ),
                PlexSection(
                    key="2",
                    type="show",
                    title="TV Shows",
                    locations=["/media/tv"],
                    uuid="00000000-0000-4000-8000-000000000002",
                ),
                PlexSection(
                    key="3",
                    type="artist",
                    title="Music",
                    locations=["/media/music"],
                    uuid="00000000-0000-4000-8000-000000000003",
                ),
            ],
        )
        self.plex.append(srv)
        return srv

    def add_prowlarr(self) -> ProwlarrServer:
        if self.prowlarr is None:
            self.prowlarr = ProwlarrServer()
        return self.prowlarr

    def list_on_indexer(self, indexer: str, client: str, h: str, **kw: Any) -> ProwlarrRelease:
        """The site behind ``indexer`` lists torrent ``h`` (by default under the torrent's own name)."""
        t = self.torrent(client, h)
        name = re.sub(r"\.mkv$", "", t.name)
        r = ProwlarrRelease(**{"title": name, "size": t.size, "info_hash": h, **kw})
        self.add_prowlarr().indexer(indexer).releases.append(r)
        return r

    def _plex(self, server: str) -> PlexServer:
        for p in self.plex:
            if p.name == server:
                return p
        if server == "plex":
            return self.add_plex()
        raise KeyError(f"Plex server {server!r} not in world; call add_plex first")

    @staticmethod
    def _plex_media(files: str | tuple[str, int] | list[str | tuple[str, int]]) -> list[list[PlexPart]]:
        entries = files if isinstance(files, list) else [files]
        out = []
        for e in entries:
            path, size = (e, 1_000_000_000) if isinstance(e, str) else e
            out.append([PlexPart(file=path, size=size)])
        return out

    def plex_add_movie(
        self,
        title: str,
        year: int,
        files: str | tuple[str, int] | list[str | tuple[str, int]],
        *,
        server: str = "plex",
        section: str = "Movies",
    ) -> int:
        """List a movie in Plex; each entry of ``files`` (path or (path, size)) is one Media version."""
        srv = self._plex(server)
        key = srv.next_key()
        srv.section(section).items.append(
            PlexItem(
                rating_key=key,
                type="movie",
                title=title,
                year=year,
                media=self._plex_media(files),
                added_at=self.cursor,
            )
        )
        return key

    def plex_add_episode(
        self,
        show: str,
        season: int,
        episode: int,
        files: str | tuple[str, int] | list[str | tuple[str, int]],
        *,
        title: str | None = None,
        server: str = "plex",
        section: str = "TV Shows",
    ) -> int:
        srv = self._plex(server)
        key = srv.next_key()
        srv.section(section).items.append(
            PlexItem(
                rating_key=key,
                type="episode",
                title=title or f"Episode {episode}",
                grandparent_title=show,
                parent_index=season,
                index=episode,
                media=self._plex_media(files),
                added_at=self.cursor,
            )
        )
        return key

    def plex_remove(self, rating_key: int | None = None, *, path: str | None = None, server: str = "plex") -> int:
        """Remove an item (by rating key) or every Part with ``path``; returns the number of parts removed."""
        srv = self._plex(server)
        removed = 0
        for sec in srv.sections:
            keep = []
            for item in sec.items:
                if rating_key is not None and item.rating_key == rating_key:
                    removed += sum(len(m) for m in item.media)
                    continue
                if path is not None:
                    before = sum(len(m) for m in item.media)
                    item.media = [[p for p in m if p.file != path] for m in item.media]
                    item.media = [m for m in item.media if m]
                    removed += before - sum(len(m) for m in item.media)
                    if not item.media:
                        continue
                keep.append(item)
            sec.items = keep
        return removed

    def plex_sync_from_arr(
        self,
        instance: str,
        *,
        server: str = "plex",
        prefix: tuple[str, str] | None = None,
        extra_paths: dict[int, list[str | tuple[str, int]]] | None = None,
    ) -> list[int]:
        """List every current library file of ``instance`` in Plex (what a fully scanned Plex shows).

        ``prefix=(arr_prefix, plex_prefix)`` rewrites paths into Plex's namespace (to exercise path mappings);
        ``extra_paths`` maps a media id to additional (stale) paths or (path, size) Plex still lists (case D17)."""
        arr = self._arr(instance)

        def tr(p: str) -> str:
            if prefix and (p == prefix[0] or p.startswith(prefix[0].rstrip("/") + "/")):
                return prefix[1].rstrip("/") + p[len(prefix[0].rstrip("/")) :]
            return p

        keys = []
        extra: dict[int, list[tuple[str, int]]] = {
            k: [(p, 1_000_000_000) if isinstance(p, str) else p for p in v] for k, v in (extra_paths or {}).items()
        }
        if arr.kind == "radarr":
            for m in arr.movies:
                f = arr.file(m.file_id)
                paths = ([(tr(f.path), f.size)] if f else []) + [(tr(p), sz) for p, sz in extra.get(m.id, [])]
                if paths:
                    keys.append(self.plex_add_movie(m.title, m.year, paths, server=server))  # type: ignore[arg-type]
        else:
            for e in arr.episodes:
                f = arr.file(e.file_id)
                paths = ([(tr(f.path), f.size)] if f else []) + [(tr(p), sz) for p, sz in extra.get(e.id, [])]
                if paths:
                    show = arr.series_of(e.series_id).title
                    keys.append(
                        self.plex_add_episode(
                            show,
                            e.season,
                            e.episode,
                            paths,
                            title=e.title,  # type: ignore[arg-type]
                            server=server,
                        )
                    )
        return keys


# ------------------------------------------------------------------------------------------ helpers
def _as_list(v: int | list[int]) -> list[int]:
    return [v] if isinstance(v, int) else list(v)


def link_dir(tracker: str, base: str = LINK_DIR) -> str:
    """Save path of a cross-seed injected into a link folder for ``tracker`` (e.g. link_dir("TrackerB"))."""
    return f"{base.rstrip('/')}/{tracker}"


def _content_root(t: Torrent) -> str:
    first = t.files[0].path if t.files else t.name
    return f"{t.save_path.rstrip('/')}/{first.split('/', 1)[0]}"


def _fake_hash(seed: str) -> str:
    return hashlib.sha1(seed.encode(), usedforsecurity=False).hexdigest()


def _fake_announce(host: str, h: str) -> str:
    """Synthetic announce URL with a fake passkey in the path and query (adapters must strip both)."""
    passkey = hashlib.sha256(f"passkey:{host}:{h}".encode()).hexdigest()[:32]
    return f"https://{host}/{passkey}/announce?passkey={passkey}"


def _group(title: str) -> str | None:
    return title.rsplit("-", 1)[-1].split(".")[0] if "-" in title else None


def _fmt(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fake_passkey_fragments(world: MockWorld) -> set[str]:
    """Every passkey-ish fragment in the world's announce URLs (tests assert none leaks)."""
    out: set[str] = set()
    for c in world.clients.values():
        for t in c.torrents:
            for u in t.trackers:
                parts = u.replace("?", "/").replace("=", "/").split("/")
                out.update(p for p in parts if len(p) >= 16 and all(ch in "0123456789abcdef" for ch in p))
    return out
