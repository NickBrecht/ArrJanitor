"""Tiny scenario builder for engine tests: builds contract dataclasses (no fakes of our own logic)."""

from __future__ import annotations

import dataclasses
import itertools
from datetime import UTC, datetime, timedelta

from arrjanitor.contracts.models import (
    ArrHistoryEvent,
    ArrKind,
    ArrSnapshot,
    ClientKind,
    ClientSnapshot,
    CrossSeedInput,
    CrossSeedPolicy,
    Exclusion,
    HistoryEventType,
    LibraryItem,
    MediaFile,
    MediaRef,
    MediaServerFile,
    MediaServerKind,
    MediaServerSnapshot,
    MediaType,
    PathMapping,
    Policy,
    Rule,
    RuleAction,
    ScanSnapshot,
    SeedRequirement,
    SourceFailure,
    TorrentInfo,
    TorrentState,
)

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
SOURCE = "x.mkv"  # placeholder for the source file of an import
HAS_FILE_ID = True  # ArrHistoryEvent.imported_file_id is in the contract (cad3ca5)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def h(n: int | str) -> str:
    """Deterministic 40-hex lowercase hash."""
    return f"{n}".rjust(40, "0")[-40:] if isinstance(n, int) else n.lower()


class World:
    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self._file_ids = itertools.count(1000)
        self.instances: dict[int, dict] = {}
        self.torrents: dict[int, list[TorrentInfo]] = {}
        self.failures: list[SourceFailure] = []
        self.servers: dict[int, dict] = {}
        self.whole_imports = True
        self.instance(1, ArrKind.SONARR, "tv")

    # ---------------------------------------------------------------- arr side
    def instance(self, iid: int, kind: ArrKind = ArrKind.SONARR, name: str | None = None) -> None:
        self.instances[iid] = {"kind": kind, "name": name or f"arr{iid}", "events": [], "library": {}, "queue": set()}

    def ep(self, media_id: int, inst: int = 1) -> MediaRef:
        kind = self.instances[inst]["kind"]
        mt = MediaType.EPISODE if kind is ArrKind.SONARR else MediaType.MOVIE
        return MediaRef(inst, mt, media_id)

    def _event(self, inst: int, **kw) -> ArrHistoryEvent:
        if not HAS_FILE_ID:
            kw.pop("imported_file_id", None)
        e = ArrHistoryEvent(instance_id=inst, event_id=next(self._ids), **kw)
        self.instances[inst]["events"].append(e)
        return e

    def grab(self, dl: str | None, media: MediaRef, when: datetime) -> ArrHistoryEvent:
        return self._event(
            media.instance_id, event_type=HistoryEventType.GRABBED, occurred_at=when, media=media, download_id=dl
        )

    def imp(
        self,
        dl: str | None,
        media: MediaRef,
        when: datetime,
        path: str,
        *,
        set_current: bool = True,
        file_id: int | None = None,
        record_file_id: bool = False,
        date_added: datetime | None = None,
        size: int | None = 1,
        dropped: str | None = SOURCE,
    ) -> ArrHistoryEvent:
        """``dropped``: the file name in the download folder; None = the history has no source path. By default the
        imports of a torrent cover all of its files (see ``_whole_imports``)."""
        fid = file_id if file_id is not None else next(self._file_ids)
        e = self._event(
            media.instance_id,
            event_type=HistoryEventType.IMPORTED,
            occurred_at=when,
            media=media,
            download_id=dl,
            imported_path=path,
            dropped_path=None if dropped is None else f"/downloads/{dl}/{dropped}",
            imported_file_id=fid if record_file_id else None,
            source_title=f"release-{dl}",
        )
        if set_current:
            self.set_file(media, path, date_added if date_added is not None else when, file_id=fid, size=size)
        return e

    def rename(self, media: MediaRef, frm: str, to: str, when: datetime, *, move_file: bool = True) -> None:
        self._event(
            media.instance_id,
            event_type=HistoryEventType.FILE_RENAMED,
            occurred_at=when,
            media=media,
            download_id=None,
            renamed_from=frm,
            renamed_to=to,
        )
        if move_file:
            item = self.instances[media.instance_id]["library"][media]
            cf = item.current_file
            self.set_file(media, to, cf.date_added, file_id=cf.file_id, size=cf.size_bytes)

    def delete_event(self, media: MediaRef, when: datetime, reason: str = "Upgrade") -> None:
        self._event(
            media.instance_id,
            event_type=HistoryEventType.FILE_DELETED,
            occurred_at=when,
            media=media,
            download_id=None,
            delete_reason=reason,
        )

    def set_file(
        self,
        media: MediaRef,
        path: str | None,
        date_added: datetime | None,
        *,
        file_id: int | None = None,
        size: int | None = 1,
    ) -> None:
        lib = self.instances[media.instance_id]["library"]
        title = lib[media].title if media in lib else f"Show - S01E{media.media_id:02d}"
        f = None if path is None else MediaFile(file_id or next(self._file_ids), path, size, date_added)
        lib[media] = LibraryItem(media, title, f)

    def remove_item(self, media: MediaRef) -> None:
        self.instances[media.instance_id]["library"].pop(media, None)

    def queue(self, dl: str, inst: int = 1) -> None:
        self.instances[inst]["queue"].add(dl)

    def fail_instance(self, iid: int, name: str = "broken") -> None:
        self.failures.append(SourceFailure("arr", iid, name, "unreachable"))

    # ------------------------------------------------------------- media servers
    def server(self, sid: int = 1, name: str = "home", mappings: tuple[tuple[str, str], ...] = ()) -> None:
        self.servers[sid] = {"name": name, "mappings": tuple(PathMapping(a, b) for a, b in mappings), "files": []}

    def plex_file(self, path: str, size: int | None = 1, title: str = "Item", sid: int = 1, library: str = "Movies"):
        files = self.servers[sid]["files"]
        files.append(MediaServerFile(path, size, f"k{len(files) + 1}", title, library))

    def fail_server(self, sid: int, name: str = "plex-down") -> None:
        self.failures.append(SourceFailure("media_server", sid, name, "unreachable"))

    # ------------------------------------------------------------- client side
    def torrent(self, dl: str, client: int = 1, **kw) -> TorrentInfo:
        name = kw.pop("name", f"rel-{dl[-6:]}")
        save = kw.pop("save_path", "/downloads")
        defaults = dict(
            client_id=client,
            hash=dl.lower(),
            name=name,
            save_path=save,
            content_path=f"{save}/{name}",
            size_bytes=1_000,
            state=TorrentState.SEEDING,
            progress=1.0,
            is_complete=True,
            added_at=T0 - timedelta(days=60),
            completed_at=T0 - timedelta(days=60),
            seeding_time=timedelta(days=60),
            ratio=5.0,
            uploaded_bytes=5_000,
            trackers=("https://tracker.example.org/announce/PASSKEY",),
            category="sonarr",
            tags=(),
            files=None,
            file_sizes=None,
        )
        defaults.update(kw)
        t = TorrentInfo(**defaults)
        self.torrents.setdefault(client, []).append(t)
        return t

    def _whole_imports(self, events: list[ArrHistoryEvent]) -> list[ArrHistoryEvent]:
        """An ordinary history: the imports of a torrent took every file it lists. Spreads its file names over its
        imports that name no source file; with more files than imports, imports are repeated."""
        files: dict[str, list[str]] = {}
        for ts in self.torrents.values():
            for t in ts:
                for f in t.files or ():
                    files.setdefault(t.hash, []).append(f.rsplit("/", 1)[-1])
        own: dict[str, list[ArrHistoryEvent]] = {}
        for e in events:
            if (e.dropped_path or "").endswith(f"/{SOURCE}") and (e.download_id or "").lower() in files:
                own.setdefault(e.download_id.lower(), []).append(e)
        if not self.whole_imports:
            own = {}
        named: dict[int, list[ArrHistoryEvent]] = {}
        for dl, es in own.items():
            names = list(dict.fromkeys(files[dl]))
            for i, e in enumerate(es):
                mine = names[i :: len(es)] or [names[i % len(names)]]
                named[id(e)] = [dataclasses.replace(e, dropped_path=f"/downloads/{dl}/{n}") for n in mine]
        return [x for e in events for x in named.get(id(e), [e])]

    def snapshot(self, *, events_transform=None) -> ScanSnapshot:
        arr = []
        for iid, d in sorted(self.instances.items()):
            events = self._whole_imports(d["events"])
            if events_transform:
                events = events_transform(events)
            arr.append(
                ArrSnapshot(
                    instance_id=iid,
                    kind=d["kind"],
                    name=d["name"],
                    fetched_at=at(1000),
                    events=tuple(events),
                    library=dict(d["library"]),
                    queue_download_ids=frozenset(d["queue"]),
                )
            )
        clients = tuple(
            ClientSnapshot(cid, ClientKind.DELUGE, f"client{cid}", at(1000), tuple(ts))
            for cid, ts in sorted(self.torrents.items())
        )
        servers = tuple(
            MediaServerSnapshot(sid, MediaServerKind.PLEX, d["name"], at(1000), d["mappings"], tuple(d["files"]))
            for sid, d in sorted(self.servers.items())
        )
        return ScanSnapshot(arr=tuple(arr), clients=clients, failures=tuple(self.failures), media_servers=servers)


# ------------------------------------------------------------------------------------------ policy


def rule(
    rid: int = 1,
    *,
    default: bool = False,
    patterns: tuple[str, ...] = (),
    seed_hours: float | None = None,
    ratio: float | None = None,
    req: SeedRequirement = SeedRequirement.ANY,
    grace_hours: float = 0,
    action: RuleAction = RuleAction.REMOVE_WITH_DATA,
    tag: str | None = None,
    priority: int = 100,
    enabled: bool = True,
) -> Rule:
    return Rule(
        id=rid,
        name="default" if default else f"rule{rid}",
        is_default=default,
        priority=10000 if default else priority,
        tracker_patterns=() if default else patterns,
        min_seed_time=None if seed_hours is None else timedelta(hours=seed_hours),
        min_ratio=ratio,
        seed_requirement=req,
        grace=timedelta(hours=grace_hours),
        action=action,
        action_tag=tag,
        enabled=enabled,
    )


def policy(
    *rules: Rule,
    exclusions: tuple[Exclusion, ...] = (),
    cross: CrossSeedPolicy = CrossSeedPolicy.REMOVE_TORRENT_ONLY,
    max_actions: int = 100,
    default: Rule | None = None,
) -> Policy:
    d = default or rule(9999, default=True)
    return Policy(rules=(*rules, d), exclusions=exclusions, cross_seed_policy=cross, max_actions_per_run=max_actions)


def hardlinks(p: Policy, declared: object = True) -> Policy:
    """Copy of ``p`` with Policy.cross_seeds_use_hardlinks set (any value, to test "only literal True")."""
    return dataclasses.replace(p, cross_seeds_use_hardlinks=declared)


def with_cross_seeds(snap: ScanSnapshot, *, complete: bool = True, absent: tuple = ()) -> ScanSnapshot:
    """Snapshot as the runner builds it with the clean_cross_seeds setting on (SPEC 5.6)."""
    return dataclasses.replace(snap, cross_seeds=CrossSeedInput(file_lists_complete=complete, absent_parents=absent))


def cleaning(p: Policy, *, hardlinks: bool = False) -> Policy:
    """Policy with clean_cross_seeds on (and optionally cross_seeds_use_hardlinks)."""
    return dataclasses.replace(p, clean_cross_seeds=True, cross_seeds_use_hardlinks=hardlinks)
