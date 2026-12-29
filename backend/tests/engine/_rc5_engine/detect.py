"""Superseded detection (SPEC section 5).

A torrent is superseded only when we can positively prove, for every instance that grabbed or imported it,
that every library item it fed is now served by a file from a later import of a different download.
Anything ambiguous is kept with a reason.
"""

from __future__ import annotations

import dataclasses
import posixpath
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from arrjanitor.contracts.engine import (
    MediaAssessment,
    MediaServerCheck,
    MediaServerMatch,
    Reason,
    TorrentAssessment,
    TorrentKey,
    TrackerObservation,
    UnregisteredAssessment,
)
from arrjanitor.contracts.models import (
    ArrHistoryEvent,
    ArrSnapshot,
    CrossSeedInput,
    HistoryEventType,
    LibraryItem,
    MediaRef,
    MediaServerFile,
    MediaServerSnapshot,
    MediaStatus,
    MediaType,
    ReasonCode,
    ScanSnapshot,
    TorrentInfo,
    TrackerClass,
    TrackerWatch,
    apply_path_mappings,
    normalize_hash,
    normalize_path,
    tracker_host,
)
from arrjanitor.contracts.tracker_messages import sanitize_tracker_message

from . import cross_seed as xs
from ._common import as_utc, fmt_dt, fold_name, known_size, noun, require_aware, title_list, torrent_files
from .imported import Source, unaccounted_files
from .trackers import classify_trackers, watch_of, watches_by_key

IMPORT_MATCH_TOLERANCE = timedelta(seconds=120)

# Most protective first (SPEC 5.2 step 6).
_MEDIA_REASON_ORDER: tuple[tuple[MediaStatus, ReasonCode], ...] = (
    (MediaStatus.CURRENT, ReasonCode.STILL_CURRENT),
    (MediaStatus.UNKNOWN, ReasonCode.CURRENT_FILE_UNMATCHED),
    (MediaStatus.MISSING, ReasonCode.MEDIA_FILE_MISSING),
    (MediaStatus.REMOVED, ReasonCode.MEDIA_REMOVED),
)


@dataclass(frozen=True, slots=True)
class _Ev:
    """Normalised view of one history event (UTC time, lowercase id, normalised paths)."""

    at: datetime
    event_id: int
    type: HistoryEventType
    media: MediaRef
    download_id: str | None
    file_id: int | None
    imported_path: str | None
    dropped_path: str | None
    renamed_from: str | None
    renamed_to: str | None
    source_title: str | None

    @property
    def order(self) -> tuple[datetime, int]:
        return (self.at, self.event_id)


def _norm_event(e: ArrHistoryEvent) -> _Ev:
    file_id = e.imported_file_id
    return _Ev(
        at=as_utc(e.occurred_at),
        event_id=e.event_id,
        type=e.event_type,
        media=e.media,
        download_id=normalize_hash(e.download_id),
        file_id=file_id if isinstance(file_id, int) else None,
        imported_path=normalize_path(e.imported_path),
        dropped_path=normalize_path(e.dropped_path),
        renamed_from=normalize_path(e.renamed_from),
        renamed_to=normalize_path(e.renamed_to),
        source_title=e.source_title,
    )


@dataclass(slots=True)
class _InstanceIndex:
    snap: ArrSnapshot
    grabs: dict[str, list[_Ev]] = field(default_factory=lambda: defaultdict(list))
    imports_from: dict[str, list[_Ev]] = field(default_factory=lambda: defaultdict(list))
    imports_of: dict[MediaRef, list[_Ev]] = field(default_factory=lambda: defaultdict(list))
    renames_of: dict[MediaRef, list[_Ev]] = field(default_factory=lambda: defaultdict(list))
    _paths: dict[tuple[int, datetime, MediaRef], frozenset[str]] = field(default_factory=dict)
    _orphans: dict[MediaRef, dict[tuple[datetime, int], tuple[datetime, int]]] = field(default_factory=dict)

    @classmethod
    def build(cls, snap: ArrSnapshot) -> _InstanceIndex:
        idx = cls(snap)
        # De-duplicate (overlapping history pages deliver the same record twice) and sort.
        unique: dict[ArrHistoryEvent, None] = dict.fromkeys(snap.events)
        events = sorted((_norm_event(e) for e in unique), key=lambda ev: ev.order)
        for ev in events:
            if ev.type is HistoryEventType.GRABBED and ev.download_id:
                idx.grabs[ev.download_id].append(ev)
            elif ev.type is HistoryEventType.IMPORTED:
                idx.imports_of[ev.media].append(ev)
                if ev.download_id:
                    idx.imports_from[ev.download_id].append(ev)
            elif ev.type is HistoryEventType.FILE_RENAMED:
                idx.renames_of[ev.media].append(ev)
        return idx

    def paths(self, e: _Ev) -> frozenset[str]:
        """Library paths the file written by import ``e`` has had (SPEC 5.1 rename chain)."""
        key = (e.event_id, e.at, e.media)
        cached = self._paths.get(key)
        if cached is not None:
            return cached
        found: set[str] = {e.imported_path} if e.imported_path else set()
        for r in self.renames_of.get(e.media, ()):
            if r.at >= e.at and r.renamed_from in found and r.renamed_to:
                found.add(r.renamed_to)
        result = frozenset(found)
        self._paths[key] = result
        return result

    def _orphan_renames(self, m: MediaRef) -> dict[tuple[datetime, int], tuple[datetime, int]]:
        """Renames whose source is in no earlier import's chain (the file was moved without a history event,
        e.g. a series root-folder move) -> order of the latest import before them, whose file the arr renamed."""
        cached = self._orphans.get(m)
        if cached is not None:
            return cached
        out: dict[tuple[datetime, int], tuple[datetime, int]] = {}
        imports = self.imports_of.get(m, [])
        for r in self.renames_of.get(m, ()):
            earlier = [e for e in imports if e.order < r.order]
            if earlier and not any(r.renamed_from in self.paths(e) for e in earlier):
                out[r.order] = earlier[-1].order
        self._orphans[m] = out
        return out

    def server_paths(self, e: _Ev) -> set[str]:
        """Paths for the media-server check (SPEC 5.5): the rename chain of ``e`` plus orphan renames of its file.

        Protective extension: only used to keep torrents (never to attribute the current file in 5.2).
        """
        orphans = self._orphan_renames(e.media)
        found: set[str] = {e.imported_path} if e.imported_path else set()
        for r in self.renames_of.get(e.media, ()):
            if r.at >= e.at and r.renamed_to and (r.renamed_from in found or orphans.get(r.order) == e.order):
                found.add(r.renamed_to)
        return found

    def producer(self, item: LibraryItem) -> tuple[_Ev | None, str]:
        """Import event that produced the item's current file, and how it was matched."""
        f = item.current_file
        assert f is not None
        imports = self.imports_of.get(item.media, [])
        if not imports:
            return None, "none"
        # 0. file id (strongest; requires ArrHistoryEvent.imported_file_id)
        by_id = [e for e in imports if e.file_id is not None and e.file_id == f.file_id]
        if by_id:
            return by_id[-1], "file id"
        # a. path match incl. rename chain
        fpath = normalize_path(f.path)
        if fpath:
            by_path = [e for e in imports if fpath in self.paths(e)]
            if by_path:
                return by_path[-1], "path"
        # b. time match: all events within tolerance must agree on one download id
        if f.date_added is not None:
            added = as_utc(f.date_added)
            near = [e for e in imports if abs(e.at - added) <= IMPORT_MATCH_TOLERANCE]
            if near and len({e.download_id for e in near}) == 1:
                return near[-1], "time"
        return None, "none"


# ------------------------------------------------------------------------------- media servers (5.5)

_MAX_MATCHES = 10


@dataclass(slots=True)
class _ServerIndex:
    snap: MediaServerSnapshot
    label: str
    by_path: dict[str, list[MediaServerFile]]
    by_name_size: dict[tuple[str, int], list[MediaServerFile]]
    by_name: dict[str, list[MediaServerFile]]  # for torrent files whose own size is unknown (4.4 step 8)

    @classmethod
    def build(cls, snap: MediaServerSnapshot) -> _ServerIndex:
        by_path: dict[str, list[MediaServerFile]] = defaultdict(list)
        by_name_size: dict[tuple[str, int], list[MediaServerFile]] = defaultdict(list)
        by_name: dict[str, list[MediaServerFile]] = defaultdict(list)
        for f in snap.files:
            raw = normalize_path(f.path)
            if not raw:
                continue
            mapped = apply_path_mappings(raw, snap.path_mappings)
            # Protective: the unmapped path is indexed too, so a mapping that does not apply cannot hide a file.
            for p in {mapped, raw}:
                by_path[p].append(f)
            if isinstance(f.size_bytes, int) and f.size_bytes >= 0:
                by_name_size[(fold_name(posixpath.basename(raw)), f.size_bytes)].append(f)
                by_name[fold_name(posixpath.basename(raw))].append(f)
        label = f"{snap.kind.value.capitalize()} '{snap.name}'"
        return cls(snap, label, by_path, by_name_size, by_name)

    def check(
        self, paths: set[str], files: list[tuple[str, int | None]], current: dict[str, set[int | None]]
    ) -> tuple[MediaServerCheck, int]:
        """``paths``: every library path from this torrent's imports. ``current``: current-file path -> arr sizes
        of the torrent's REPLACED items (R12)."""
        found: dict[tuple[str, str], MediaServerMatch] = {}
        for p in paths | current.keys():
            sizes = current.get(p)
            for f in self.by_path.get(p, ()):
                if sizes is not None and f.size_bytes is not None and sizes == {f.size_bytes}:
                    # R12: the server lists the replacement itself (it has rescanned); this path does not protect
                    continue
                # imported path, or (protective R12b) a replaced item's current path listed with a different or
                # unknown size: the server still shows an older file there, possibly ours
                found.setdefault((f.item_key, f.path), _match(f, "path"))
        for name, size in files:
            hits = self.by_name.get(name, ()) if size is None else self.by_name_size.get((name, size), ())
            for f in hits:
                found.setdefault((f.item_key, f.path), _match(f, "name_size"))
        matches = sorted(found.values(), key=lambda m: (m.item_title, m.server_path))
        check = MediaServerCheck(self.snap.server_id, self.snap.name, bool(matches), tuple(matches[:_MAX_MATCHES]))
        return check, len(matches)


def _match(f: MediaServerFile, how: str) -> MediaServerMatch:
    return MediaServerMatch(f.item_key, f.item_title, f.library, f.path, how)


def _media_server_files(t: TorrentInfo) -> list[tuple[str, int | None]]:
    """Torrent files for the name+size match (SPEC 5.5 step 4), always including the file-less fallback
    (basename(content_path), size_bytes): monotonic in file lists. A file listed without sizes at all
    (``file_sizes`` None) never matches (rc.1). A single size the client did not give (None in ``file_sizes``,
    4.4 step 8) matches a listed file of the same base name with any known size: an unknown size may only keep a
    torrent, never let it go. The same holds for a torrent whose total size is 0 (unknown)."""
    sized = t.files is not None and t.file_sizes is not None and len(t.file_sizes) == len(t.files)
    files = [(n, s) for n, s in torrent_files(t) if s is not None or sized]
    if known_size(t.size_bytes) is None:
        files.append((fold_name(posixpath.basename(normalize_path(t.content_path) or "") or t.name), None))
    return files


def _media_server_reasons(
    results: list[tuple[MediaServerCheck, int]], labels: dict[int, str], failed: list[str]
) -> list[Reason]:
    out: list[Reason] = []
    if failed:
        out.append(
            Reason(
                ReasonCode.MEDIA_SERVER_UNAVAILABLE,
                f"Could not read media server {title_list(failed)}; it may still list files from this torrent",
            )
        )
    listed = [(c, n) for c, n in results if c.listed]
    if listed:
        first = listed[0][0]
        m = first.matches[0]
        more = sum(n for _, n in listed) - 1
        extra = f" (+{more} more)" if more > 0 else ""
        others = f"; also listed by {len(listed) - 1} other server(s)" if len(listed) > 1 else ""
        out.append(
            Reason(
                ReasonCode.STILL_IN_MEDIA_SERVER,
                f"{labels[first.server_id]} still lists {m.item_title} ({m.library}){extra}{others}",
            )
        )
    return out


def _assess_media(idx: _InstanceIndex, h: str, m: MediaRef, own: list[_Ev]) -> MediaAssessment:
    last_own = own[-1]
    item = idx.snap.library.get(m)
    fallback_title = f"{m.media_type.value} #{m.media_id}"
    if item is None:
        return MediaAssessment(m, last_own.source_title or fallback_title, MediaStatus.REMOVED, last_own.at)
    title = item.title or fallback_title
    if item.current_file is None:
        return MediaAssessment(m, title, MediaStatus.MISSING, last_own.at)
    p, _how = idx.producer(item)
    if p is None:
        return MediaAssessment(m, title, MediaStatus.UNKNOWN, last_own.at)
    if p.download_id == h:
        return MediaAssessment(m, title, MediaStatus.CURRENT, last_own.at)
    if p.order > last_own.order:
        return MediaAssessment(
            m,
            title,
            MediaStatus.REPLACED,
            last_own.at,
            replaced_at=p.at,
            replaced_by_download_id=p.download_id,
        )
    # current file attributed to an import older than ours: inconsistent history, keep
    return MediaAssessment(m, title, MediaStatus.UNKNOWN, last_own.at)


def _media_reasons(media: list[MediaAssessment]) -> list[Reason]:
    total = len(media)
    types = [a.media.media_type for a in media]
    out: list[Reason] = []
    for status, code in _MEDIA_REASON_ORDER:
        hit = [a for a in media if a.status is status]
        if not hit:
            continue
        n = len(hit)
        what = f"{n} of {total} {noun(types, total)}"
        titles = title_list([a.title for a in hit])
        text = {
            MediaStatus.CURRENT: f"{what} still use a file from this torrent: {titles}",
            MediaStatus.UNKNOWN: f"{what}: the current library file could not be matched to an import: {titles}",
            MediaStatus.MISSING: f"{what} have no file in the library now (not replaced): {titles}",
            MediaStatus.REMOVED: f"{what} are no longer in the library: {titles}",
        }[status]
        out.append(Reason(code, text))
    return out


def _assess_torrent(
    t: TorrentInfo,
    indexes: list[_InstanceIndex],
    queued: frozenset[str],
    failed_arr: list[str],
    servers: list[_ServerIndex],
    failed_servers: list[str],
) -> TorrentAssessment:
    h = normalize_hash(t.hash) or ""
    key = (t.client_id, h)
    grabbed_by = [ix for ix in indexes if ix.grabs.get(h)]
    # Protective extension of SPEC 5.2: also count instances that imported from h without a grab (Q2):
    # their library may still use the data even though the torrent is not "arr-grabbed".
    importers = [ix for ix in indexes if ix.imports_from.get(h)]
    involved = sorted({id(ix): ix for ix in grabbed_by + importers}.values(), key=lambda ix: ix.snap.instance_id)
    instance_ids = tuple(sorted(ix.snap.instance_id for ix in grabbed_by))

    def unavailable() -> Reason:
        return Reason(
            ReasonCode.INSTANCE_UNAVAILABLE,
            f"Could not read {title_list(failed_arr)}; it may still use this torrent",
        )

    if not grabbed_by:
        reasons = [Reason(ReasonCode.NOT_GRABBED_BY_ARR, "No Sonarr/Radarr instance grabbed this torrent")]
        if failed_arr:
            reasons.append(unavailable())
        return TorrentAssessment(key, t.name, t.size_bytes, False, None, (), (), tuple(reasons))

    pre: list[Reason] = []
    if not t.is_complete:
        pre.append(Reason(ReasonCode.NOT_COMPLETE, f"Download is not complete ({t.progress * 100:.1f}%)"))
    if h in queued:
        pre.append(Reason(ReasonCode.IN_ARR_QUEUE, "Still in the Sonarr/Radarr queue"))
    never = [ix.snap.name for ix in grabbed_by if not ix.imports_from.get(h)]
    if never:
        pre.append(Reason(ReasonCode.NEVER_IMPORTED, f"Grabbed but never imported by {title_list(never)}"))
    if failed_arr:
        # Protective extension: an unreadable instance may use this torrent too, so never supersede.
        pre.append(unavailable())

    media: list[MediaAssessment] = []
    replaced_current: dict[str, set[int | None]] = {}  # R12: current file path -> arr sizes of REPLACED items
    for ix in involved:
        per_media: dict[MediaRef, list[_Ev]] = defaultdict(list)
        for e in ix.imports_from.get(h, ()):
            per_media[e.media].append(e)  # already in (occurred_at, event_id) order
        for m, own in per_media.items():
            ma = _assess_media(ix, h, m, own)
            media.append(ma)
            if ma.status is MediaStatus.REPLACED:
                item = ix.snap.library.get(m)
                cf = item.current_file if item else None
                cp = normalize_path(cf.path) if cf else None
                if cp:
                    replaced_current.setdefault(cp, set()).add(cf.size_bytes)
    media.sort(key=lambda a: a.media)

    media_reasons = _media_reasons(media)
    all_replaced = bool(media) and all(a.status is MediaStatus.REPLACED for a in media)
    if not pre and all_replaced and (servers or failed_servers):
        # SPEC 5.5: only torrents that the arr apps alone would call superseded reach the media-server check.
        paths, _ = _server_inputs([h], involved, [])  # dropped paths too: a library pointed at the download folder
        files = _media_server_files(t)
        results = [srv.check(paths, files, replaced_current) for srv in servers]
        checks = [c for c, _ in results]
        ms_reasons = _media_server_reasons(results, {s.snap.server_id: s.label for s in servers}, failed_servers)
        if ms_reasons:
            return TorrentAssessment(
                key, t.name, t.size_bytes, False, None, instance_ids, tuple(media), tuple(ms_reasons), tuple(checks)
            )
        checks_out = tuple(checks)
    else:
        checks_out = ()
    if not pre and all_replaced:
        superseded_at = max(a.replaced_at for a in media if a.replaced_at is not None)
        n = len(media)
        msg = (
            f"All {n} {noun([a.media.media_type for a in media], n)} imported from this torrent now use "
            f"newer imports; the last one was replaced {fmt_dt(superseded_at)}"
        )
        reason = Reason(ReasonCode.SUPERSEDED, msg)
        return TorrentAssessment(
            key, t.name, t.size_bytes, True, superseded_at, instance_ids, tuple(media), (reason,), checks_out
        )
    reasons = pre + media_reasons
    if not reasons:  # e.g. imports exist but no media could be built; never happens, stay safe
        reasons = [Reason(ReasonCode.CURRENT_FILE_UNMATCHED, "Could not attribute any library file")]
    return TorrentAssessment(key, t.name, t.size_bytes, False, None, instance_ids, tuple(media), tuple(reasons))


def detect(snapshot: ScanSnapshot, now: datetime) -> list[TorrentAssessment]:
    """Superseded detection, SPEC section 5. One assessment per torrent in every client snapshot, sorted by key."""
    now = require_aware(now, "now")
    indexes = [_InstanceIndex.build(s) for s in snapshot.arr]
    queued: frozenset[str] = frozenset(
        h for s in snapshot.arr for h in (normalize_hash(x) for x in s.queue_download_ids) if h
    )
    failed_arr = [f.name for f in snapshot.failures if f.source_kind == "arr"]
    servers = [_ServerIndex.build(m) for m in sorted(snapshot.media_servers, key=lambda m: m.server_id)]
    failed_servers = [f.name for f in snapshot.failures if f.source_kind == "media_server"]
    # Defence in depth (runner treats it as a failure too): an empty listing means a wrong token or unmounted
    # library, never "nothing is listed".
    failed_servers += [s.snap.name for s in servers if not s.snap.files]
    servers = [s for s in servers if s.snap.files]
    assess = _make_assess(indexes, queued, failed_arr, servers, failed_servers)
    entries: list[tuple[TorrentInfo, TorrentAssessment]] = []
    for cs in snapshot.clients:
        for t in cs.torrents:
            entries.append((t, assess(t)))
    if snapshot.cross_seeds is not None:  # SPEC 5.6; None = off, output identical to rc.1
        entries = _cross_seeds(entries, snapshot.cross_seeds, indexes, queued, failed_arr, servers, failed_servers)
    out: dict[tuple[int, str], TorrentAssessment] = {}
    for _t, a in entries:
        prev = out.get(a.key)
        # A client listing the same hash twice: the non-superseded view wins (protective).
        if prev is None or (prev.superseded and not a.superseded):
            out[a.key] = a
    _count_unaccounted(out, entries, snapshot, indexes)
    if snapshot.unregistered is not None:  # SPEC 5.7; None = off, nothing below runs
        _unregistered(out, entries, snapshot, indexes, servers, now)
    return [out[k] for k in sorted(out)]


def _count_unaccounted(
    out: dict[TorrentKey, TorrentAssessment],
    entries: list[tuple[TorrentInfo, TorrentAssessment]],
    snapshot: ScanSnapshot,
    indexes: list[_InstanceIndex],
) -> None:
    """SPEC 5.8: ``unaccounted_files`` of every grabbed torrent; a cross-seed takes the highest number of its
    parents."""

    def count(t: TorrentInfo) -> int:
        h = normalize_hash(t.hash) or ""
        events = [(ix.snap.instance_id, e) for ix in indexes for e in ix.imports_from.get(h, ())]
        movies = bool(events) and all(e.media.media_type is MediaType.MOVIE for _, e in events)
        sources = [Source(i, e.dropped_path, e.file_id or e.imported_path or e.media) for i, e in events]
        return unaccounted_files(t, sources, movies=movies)

    counts: dict[TorrentKey, int] = {}
    for t, a in entries:
        if any(ix.grabs.get(a.key[1]) for ix in indexes):
            counts[a.key] = max(counts.get(a.key, 0), count(t))
    absent = snapshot.cross_seeds.absent_parents if snapshot.cross_seeds is not None else ()
    gone = {(p.client_id, normalize_hash(p.hash) or ""): p for p in absent}
    for a in list(out.values()):
        n = counts.get(a.key, 0)
        for p in a.cross_seed_parents:
            if p.key not in counts and p.key in gone:
                counts[p.key] = count(xs.absent_torrent(gone[p.key]))
            n = max(n, counts.get(p.key, 0))
        if n:
            out[a.key] = dataclasses.replace(a, unaccounted_files=n)


def _unregistered_assessment(o: TrackerObservation, t: TorrentInfo, w: TrackerWatch) -> UnregisteredAssessment:
    said = next((s for s, c in o.statuses if c is TrackerClass.UNREGISTERED), None)
    if said is not None:
        host, message = said.host, said.message
    else:  # not read in this run: only which tracker it was is known
        host = next((x for x in (tracker_host(u) for u in t.trackers) if x), None)
        message = ""
    return UnregisteredAssessment(
        host, sanitize_tracker_message(message), as_utc(w.since), max(0, w.scans), o.all_trackers
    )


def _unregistered(
    out: dict[TorrentKey, TorrentAssessment],
    entries: list[tuple[TorrentInfo, TorrentAssessment]],
    snapshot: ScanSnapshot,
    indexes: list[_InstanceIndex],
    servers: list[_ServerIndex],
    now: datetime,
) -> None:
    """SPEC 5.7: mark the torrents their trackers call unregistered (or whose running streak could not be confirmed
    in this run) and fill in the facts U7 needs. Never changes ``superseded``, ``superseded_at`` or ``reasons``."""
    assert snapshot.unregistered is not None
    watches = watches_by_key(snapshot)
    torrents: dict[TorrentKey, list[TorrentInfo]] = defaultdict(list)
    for t, a in entries:
        torrents[a.key].append(t)
    for o in classify_trackers(snapshot, snapshot.unregistered.marks):
        pending = o.overall is TrackerClass.NOT_OBSERVED and o.key in watches
        if o.overall is not TrackerClass.UNREGISTERED and not pending:
            continue
        a = out[o.key]
        ts = torrents[o.key]
        media = a.media or _own_media(o.key[1], indexes)
        checks = a.media_server_checks
        if servers and not checks:  # not checked above: only superseded torrents are (5.5)
            hashes = [o.key[1], *(p.key[1] for p in a.cross_seed_parents)]
            paths, current = _server_inputs(hashes, indexes, list(media))
            files = [f for t in ts for f in _media_server_files(t)]
            checks = tuple(srv.check(paths, files, current)[0] for srv in servers)
        ua = _unregistered_assessment(o, ts[0], watch_of(watches, o.key, now))
        out[o.key] = dataclasses.replace(a, unregistered=ua, media=media, media_server_checks=checks)


def _own_media(h: str, indexes: list[_InstanceIndex]) -> tuple[MediaAssessment, ...]:
    """Items an arr imported from ``h`` without having grabbed it (Q2): they may use it all the same."""
    found: list[MediaAssessment] = []
    for ix in indexes:
        per_media: dict[MediaRef, list[_Ev]] = defaultdict(list)
        for e in ix.imports_from.get(h, ()):
            per_media[e.media].append(e)
        found += [_assess_media(ix, h, m, own) for m, own in per_media.items()]
    return tuple(sorted(found, key=lambda a: a.media))


def _make_assess(
    indexes: list[_InstanceIndex],
    queued: frozenset[str],
    failed_arr: list[str],
    servers: list[_ServerIndex],
    failed_servers: list[str],
) -> Callable[[TorrentInfo], TorrentAssessment]:
    def assess(t: TorrentInfo) -> TorrentAssessment:
        return _assess_torrent(t, indexes, queued, failed_arr, servers, failed_servers)

    return assess


def _server_inputs(
    hashes: list[str], indexes: list[_InstanceIndex], media: list[MediaAssessment]
) -> tuple[set[str], dict[str, set[int | None]]]:
    """Library paths imported from ``hashes`` (rename chains, orphan renames, dropped paths) and, for R12, the
    current-file path -> arr sizes of the REPLACED items in ``media``."""
    paths: set[str] = set()
    for h in hashes:
        for ix in indexes:
            for e in ix.imports_from.get(h, ()):
                paths |= ix.server_paths(e)
                if e.dropped_path:
                    paths.add(e.dropped_path)
    by_inst = {ix.snap.instance_id: ix for ix in indexes}
    current: dict[str, set[int | None]] = {}
    for ma in media:
        if ma.status is not MediaStatus.REPLACED:
            continue
        ix = by_inst.get(ma.media.instance_id)
        item = ix.snap.library.get(ma.media) if ix else None
        cf = item.current_file if item else None
        cp = normalize_path(cf.path) if cf else None
        if cp:
            current.setdefault(cp, set()).add(cf.size_bytes)
    return paths, current


def _cross_seeds(
    entries: list[tuple[TorrentInfo, TorrentAssessment]],
    inputs: CrossSeedInput,
    indexes: list[_InstanceIndex],
    queued: frozenset[str],
    failed_arr: list[str],
    servers: list[_ServerIndex],
    failed_servers: list[str],
) -> list[tuple[TorrentInfo, TorrentAssessment]]:
    """SPEC 5.6 X1-X8: replace the assessment of every not-grabbed torrent that has a parent."""
    by_inst = {ix.snap.instance_id: ix for ix in indexes}

    def grabbed(h: str) -> bool:
        return any(ix.grabs.get(h) for ix in indexes)

    def imported(h: str) -> bool:
        return any(ix.imports_from.get(h) for ix in indexes)

    def library_status(m: MediaRef) -> tuple[MediaStatus | None, str]:
        ix = by_inst.get(m.instance_id)
        fallback = f"{m.media_type.value} #{m.media_id}"
        item = ix.snap.library.get(m) if ix else None
        if ix is None:
            return None, fallback
        if item is None:
            return MediaStatus.REMOVED, fallback
        if item.current_file is None:
            return MediaStatus.MISSING, item.title or fallback
        return None, item.title or fallback

    sizes_memo: dict[tuple[int, str], set[int]] = {}

    def current_sizes(p) -> set[int]:
        got = sizes_memo.get(p.key)
        if got is None:
            got = sizes_memo[p.key] = _current_sizes(p)
        return got

    def _current_sizes(p) -> set[int]:
        out: set[int] = set()
        for ma in p.media:
            ix = by_inst.get(ma.media.instance_id)
            item = ix.snap.library.get(ma.media) if ix else None
            cf = item.current_file if item else None
            if cf is not None and isinstance(cf.size_bytes, int):
                out.add(cf.size_bytes)
        return out

    keys = {a.key for _, a in entries}
    merged: dict[tuple[int, str], TorrentAssessment] = {}
    for _t, a in entries:  # parents use the protective merged view (R3)
        prev = merged.get(a.key)
        if prev is None or (prev.superseded and not a.superseded):
            merged[a.key] = a
    parents = [(t, merged[a.key]) for t, a in entries if grabbed(a.key[1])]
    assess = _make_assess(indexes, queued, failed_arr, servers, failed_servers)
    idx = xs.build_index(
        parents, inputs, keys, assess, library_status, set(by_inst), bool(failed_arr),
        lambda h: grabbed(h) or imported(h),
    )  # fmt: skip
    if not idx.by_key:
        return entries
    out: list[tuple[TorrentInfo, TorrentAssessment]] = []
    for t, a in entries:
        h = a.key[1]
        # Not grabbed only; an arr that imported straight from this hash (Q2) may still use it: never a cross-seed.
        res = None if grabbed(h) or imported(h) else xs.examine(
            t, a.key, idx, inputs, current_sizes, h in queued, bool(failed_arr)
        )  # fmt: skip
        if res is None:
            out.append((t, a))
            continue
        records = xs.parent_records(res)
        if res.reasons:
            out.append(
                (
                    t,
                    TorrentAssessment(
                        a.key, t.name, t.size_bytes, False, None, (), (), tuple(res.reasons), (), records
                    ),
                )
            )
            continue
        at, ids, media, reason = xs.proven_assessment(t, a.key, res)
        checks_out: tuple[MediaServerCheck, ...] = ()
        if servers or failed_servers:  # X8: the parents' import paths + the cross-seed's own name + size
            hashes = [p.server_hash for p in res.parents if p.server_hash]
            paths, current = _server_inputs(hashes, indexes, list(media))
            results = [srv.check(paths, _media_server_files(t), current) for srv in servers]
            labels = {s.snap.server_id: s.label for s in servers}
            ms_reasons = _media_server_reasons(results, labels, failed_servers)
            checks_out = tuple(c for c, _ in results)
            if ms_reasons:
                out.append(
                    (t, TorrentAssessment(
                        a.key, t.name, t.size_bytes, False, None, ids, media, tuple(ms_reasons), checks_out, records
                    ))
                )  # fmt: skip
                continue
        out.append(
            (t, TorrentAssessment(a.key, t.name, t.size_bytes, True, at, ids, media, (reason,), checks_out, records))
        )
    return out
