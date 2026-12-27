"""Scan/apply run orchestration (SPEC section 7).

One run at a time (``RunManager``). A run reads every enabled instance and client, calls the Engine
(detect -> evaluate -> plan -> execute) and persists the torrent snapshot, candidates, audit and stats.
Hard rule: a run with any source failure executes no real actions and changes no candidate state
(status ``partial``).
"""

from __future__ import annotations

import dataclasses
import inspect
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from arrjanitor.api.schemas import (
    CandidateStatus,
    MediaOut,
    RunGroupMemberOut,
    RunGroupOut,
    RunStats,
    RunStatus,
    RunTrigger,
)
from arrjanitor.contracts import models as c
from arrjanitor.contracts.arr import ArrClient
from arrjanitor.contracts.download_client import FILE_FETCH_MAX_HASHES, DownloadClientAdapter
from arrjanitor.contracts.engine import (
    MEDIA_SERVER_CHECK,
    ActionPlan,
    ActionResult,
    CandidateDecision,
    DeferredAction,
    Reason,
    TorrentAssessment,
    TorrentKey,
)
from arrjanitor.contracts.errors import IntegrationError
from arrjanitor.contracts.media_server import MediaServerClient
from arrjanitor.db import models

from . import configs, lifecycle
from .audit import audit
from .bootstrap import get_settings
from .urls import UrlError, check_target

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class Integrations:
    make_arr_client: Callable[[c.ArrInstanceConfig], ArrClient]
    make_download_client: Callable[[c.DownloadClientConfig], DownloadClientAdapter]
    check_target: Callable[[str], None] = field(default=check_target)
    make_media_server_client: Callable[[c.MediaServerConfig], MediaServerClient] | None = None

    def media_server_factory(self) -> Callable[[c.MediaServerConfig], MediaServerClient]:
        if self.make_media_server_client is None:
            raise NotImplementedError("media server client")
        return self.make_media_server_client

    @classmethod
    def default(cls) -> Integrations:
        from arrjanitor.integrations import factory

        return cls(
            factory.make_arr_client,
            factory.make_download_client,
            make_media_server_client=getattr(factory, "make_media_server_client", None),
        )


def _utc(t: datetime) -> datetime:
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def _replacing_titles(snapshot: c.ScanSnapshot, media: list[Any]) -> dict[Any, str]:
    """Release name (arr history ``sourceTitle``) of the import that replaced each REPLACED media item.

    Matches the IMPORTED event of the same item at ``replaced_at`` (and with the same download id when there is
    one); purely informational, never used for decisions.
    """
    wanted = {m.media for m in media if m.replaced_at is not None}
    if not wanted:
        return {}
    imports: dict[Any, list[c.ArrHistoryEvent]] = {}
    for arr in snapshot.arr:
        for e in arr.events:
            if e.event_type is c.HistoryEventType.IMPORTED and e.media in wanted and e.source_title:
                imports.setdefault(e.media, []).append(e)
    out: dict[Any, str] = {}
    for m in media:
        if m.replaced_at is None:
            continue
        at = _utc(m.replaced_at)
        for e in imports.get(m.media, ()):
            same_id = m.replaced_by_download_id is None or e.download_id == m.replaced_by_download_id
            if same_id and _utc(e.occurred_at) == at:
                out[m] = e.source_title
                break
    return out


class _FetchError(Exception):
    pass


FILE_FETCH_BATCH_MAX = FILE_FETCH_MAX_HASHES  # SPEC 4.4: never more hashes per fetch_files call


def _has_unknown_size(row: models.Torrent) -> bool:
    return any(x is None for x in row.file_sizes or ())


def _sizes(values: list[Any] | tuple[Any, ...]) -> tuple[int | None, ...]:
    """Stored/cached sizes back to the contract form; None (no usable size, SPEC 4.4) stays None."""
    return tuple(None if x is None else int(x) for x in values)


def _apply_files(cs: c.ClientSnapshot, got: dict[str, c.TorrentFiles], gone: set[str]) -> c.ClientSnapshot:
    torrents = []
    for t in cs.torrents:
        if t.hash in gone:  # removed from the client between listing and fetch: not part of this run
            continue
        f = got.get(t.hash)
        if f is not None and f.problem:  # SPEC 4.4: unusable list -> indexed with no files, refetched every run
            torrents.append(dataclasses.replace(t, files=(), file_sizes=(), file_list_problem=f.problem))
        elif f is not None:
            torrents.append(dataclasses.replace(t, files=f.files, file_sizes=f.sizes))
        else:
            torrents.append(t)
    return dataclasses.replace(cs, torrents=tuple(torrents))


def _blocked_deletes(snapshot: c.ScanSnapshot, incomplete: dict[int, tuple[int, int]]) -> dict[int, str]:
    """client_id -> reason message for clients whose data-deleting actions must wait (SPEC 4.4).

    One client: only an incompletely indexed client is blocked. Several clients: any incomplete client blocks
    deletes everywhere, because its unknown file lists may be cross-client sharers (F3) of any candidate.
    """
    if not incomplete:
        return {}
    names = {cs.client_id: cs.name for cs in snapshot.clients}
    progress = "; ".join(f"{names.get(cid, cid)} {k:,} of {n:,}" for cid, (k, n) in sorted(incomplete.items()))
    msg = f"still indexing file lists ({progress}); data is not deleted until every torrent's file list is known"
    targets = names if len(snapshot.clients) > 1 else incomplete
    return {cid: msg for cid in targets}


def _defer_blocked(
    plan: ActionPlan, blocked: dict[int, str], decisions: list[CandidateDecision] | None = None
) -> ActionPlan:
    """Hold back data-deleting actions of blocked clients (SPEC 4.4). In every mode (report/manual too) every
    eligible delete-data decision of a blocked client gets the ``FILE_LISTS_INCOMPLETE`` reason instead of its
    planning reason, so "ready now" matches what automatic mode would do."""
    if not blocked:
        return plan

    def reason(key: TorrentKey) -> DeferredAction:
        msg = blocked.get(key[0]) or "a torrent with the same data waits for file-list indexing; the group waits"
        return DeferredAction(key, Reason(c.ReasonCode.FILE_LISTS_INCOMPLETE, msg))

    held = {
        d.assessment.key
        for d in decisions or ()
        if d.delete_data and d.status is c.DecisionStatus.ELIGIBLE and d.assessment.key[0] in blocked
    }
    held |= {a.key for a in plan.actions if a.delete_data and a.key[0] in blocked}
    # SPEC 5.6 X10: a data group runs all-or-none, so one held member holds the whole group
    held_groups = {a.group for a in plan.actions if a.key in held and a.group is not None}
    held |= {a.key for a in plan.actions if a.group in held_groups}
    keep = [a for a in plan.actions if a.key not in held]
    deferred = [x for x in plan.deferred if x.key not in held] + [reason(k) for k in sorted(held)]
    return ActionPlan(tuple(keep), tuple(deferred))


_GROUP_STOPPED = (c.ActionStatus.FAILED, c.ActionStatus.ABORTED)


def _record_groups(
    db: Session, run_id: int, results: list[ActionResult], client_names: dict[int, str], stats: RunStats
) -> None:
    """SPEC 5.6 X10/X11: one RunGroupOut per data group in the results, and one ``group_aborted`` audit entry for a
    group that stopped, naming the member that failed first (the cause)."""
    by_group: dict[str, list[ActionResult]] = {}
    for r in results:
        if r.planned.group is not None:
            by_group.setdefault(r.planned.group, []).append(r)
    for gid, rs in by_group.items():
        members = [
            RunGroupMemberOut(
                client_id=r.planned.key[0],
                hash=r.planned.key[1],
                name=r.planned.name,
                action=r.planned.action,
                delete_data=r.planned.delete_data,
                result=r.status,
                error=r.error,
            )
            for r in rs
        ]
        first = next((r for r in rs if r.status in _GROUP_STOPPED), None)
        if all(r.status is c.ActionStatus.DRY_RUN for r in rs):
            stats.groups.append(RunGroupOut(group=gid, result="dry_run", members=members))
            continue
        if first is None:
            stats.groups.append(RunGroupOut(group=gid, result="ok", members=members))
            continue
        cause = f"{first.planned.name}: {first.status.value}" + (f" ({first.error})" if first.error else "")
        stats.groups.append(RunGroupOut(group=gid, result="aborted", cause=cause, members=members))
        stats.groups_aborted += 1
        done = sum(1 for r in rs if r.status is c.ActionStatus.OK)
        stopped = sum(1 for r in rs if r.status in _GROUP_STOPPED) - 1
        audit(
            db,
            actor="system",
            event="group_aborted",
            result="aborted",
            run_id=run_id,
            client_id=first.planned.key[0],
            client_name=client_names.get(first.planned.key[0]),
            hash=first.planned.key[1],
            torrent_name=first.planned.name,
            rule_id=first.planned.rule_id,
            size_bytes=sum(r.planned.size_bytes for r in rs),
            message=(
                f"group of {len(rs)} torrent(s) sharing data stopped: {cause}; {stopped} not attempted, "
                f"{done} already done"
            ),
            details={
                "group": gid,
                "cause": {
                    "client_id": first.planned.key[0],
                    "hash": first.planned.key[1],
                    "name": first.planned.name,
                    "result": first.status.value,
                    "error": first.error,
                },
                "members": [m.model_dump(mode="json") for m in members],
            },
            group=gid,
            commit=False,
        )


def _cached_files(row: models.Torrent) -> tuple[list[Any] | None, list[Any] | None]:
    """The file list only while it is valid for the row's name + size (SPEC 4.4 cache rule)."""
    if (
        row.files is None
        or row.file_sizes is None
        or len(row.files) != len(row.file_sizes)
        or (row.files_for_name, row.files_for_size) != (row.name, row.size_bytes)
    ):
        return None, None
    return list(row.files), list(row.file_sizes)


def retire_client_torrents(db: Session, client: models.DownloadClient, now: datetime | None = None) -> int:
    """SPEC 6.4b: copy a client's last-seen torrents to ``retired_torrent`` before the client row (and with it its
    snapshot) is deleted. Returns the number kept. The caller commits."""
    now = now or utcnow()
    db.query(models.RetiredTorrent).filter(models.RetiredTorrent.former_client_id == client.id).delete()
    n = 0
    for t in db.scalars(select(models.Torrent).where(models.Torrent.client_id == client.id)):
        files, sizes = _cached_files(t)
        db.add(
            models.RetiredTorrent(
                former_client_id=client.id,
                hash=t.hash,
                client_name=client.name,
                name=t.name,
                size_bytes=t.size_bytes,
                save_path=t.save_path,
                content_path=t.content_path,
                files=files,
                file_sizes=sizes,
                last_seen_at=t.last_seen_at,
                retired_at=now,
            )
        )
        n += 1
    return n


def _stale_info(cid: int, row: models.Torrent | models.RetiredTorrent) -> c.TorrentInfo:
    """A last-seen torrent of an unread client as TorrentInfo (SPEC 6.4b); retired rows carry no state/stats."""
    files, sizes = _cached_files(row) if isinstance(row, models.Torrent) else (row.files, row.file_sizes)
    progress = float(getattr(row, "progress", 1.0))
    return c.TorrentInfo(
        client_id=cid,
        hash=row.hash,
        name=row.name,
        save_path=row.save_path,
        content_path=row.content_path,
        size_bytes=row.size_bytes,
        state=_torrent_state(getattr(row, "state", "unknown")),
        progress=progress,
        is_complete=progress >= 1.0,
        added_at=getattr(row, "added_at", None),
        completed_at=getattr(row, "completed_at", None),
        seeding_time=None,
        ratio=getattr(row, "ratio", None),
        uploaded_bytes=None,
        trackers=(),
        category=getattr(row, "category", None),
        tags=tuple(getattr(row, "tags", None) or ()),
        files=tuple(files) if files is not None else None,
        file_sizes=_sizes(sizes) if sizes is not None else None,
    )


def _torrent_state(value: str) -> c.TorrentState:
    try:
        return c.TorrentState(value)
    except ValueError:
        return c.TorrentState.UNKNOWN


def _unread_clients(db: Session, snapshot: c.ScanSnapshot, now: datetime) -> tuple[c.UnreadClient, ...]:
    """SPEC 6.4b: disabled clients' last-seen torrents, and removed clients' retired torrents (pruned after
    RETIRED_TORRENT_DAYS). Clients that were read, or failed (the run is partial and executes nothing), are not
    listed."""

    read = {s.client_id for s in snapshot.clients} | {
        f.source_id for f in snapshot.failures if f.source_kind == "client"
    }
    out: list[c.UnreadClient] = []
    for client in db.scalars(select(models.DownloadClient).where(models.DownloadClient.enabled.is_(False))):
        if client.id in read:
            continue
        rows = list(db.scalars(select(models.Torrent).where(models.Torrent.client_id == client.id)))
        if not rows:
            continue
        torrents = [_stale_info(client.id, t) for t in sorted(rows, key=lambda r: r.hash)]
        out.append(
            c.UnreadClient(client.id, client.name, "disabled", max(r.last_seen_at for r in rows), tuple(torrents))
        )
    cutoff = now - timedelta(days=c.RETIRED_TORRENT_DAYS)
    db.query(models.RetiredTorrent).filter(models.RetiredTorrent.retired_at < cutoff).delete()
    live = {t.hash for cs in snapshot.clients for t in cs.torrents}
    retired: dict[int, list[models.RetiredTorrent]] = {}
    for r in db.scalars(select(models.RetiredTorrent).order_by(models.RetiredTorrent.hash)):
        if (
            r.hash in live
        ):  # seen again in a client that was read (e.g. the client was added back): it speaks for itself
            db.delete(r)
            continue
        retired.setdefault(r.former_client_id, []).append(r)
    for former, rows in retired.items():
        cid = -former
        torrents = [_stale_info(cid, r) for r in rows]
        out.append(
            c.UnreadClient(cid, rows[0].client_name, "removed", max(r.last_seen_at for r in rows), tuple(torrents))
        )
    return tuple(sorted(out, key=lambda u: u.client_id))


def _failed_client(snapshot: c.ScanSnapshot, client_id: int) -> bool:
    return any(f.source_kind == "client" and f.source_id == client_id for f in snapshot.failures)


def _with_cached_files(cs: c.ClientSnapshot, cache: dict[TorrentKey, models.Torrent]) -> c.ClientSnapshot:
    def apply(t: c.TorrentInfo) -> c.TorrentInfo:
        if t.files is not None:
            return t
        row = cache.get((t.client_id, t.hash))
        if (
            row is None
            or row.files is None
            or row.files_for_name != t.name
            or row.files_for_size != t.size_bytes
            or row.content_path != t.content_path
            or row.save_path != t.save_path
            or row.file_sizes is None
            or len(row.files) != len(row.file_sizes)
            or _has_unknown_size(row)  # SPEC 4.4: a list with an unknown size is fetched again every run
        ):
            return t
        return dataclasses.replace(t, files=tuple(row.files), file_sizes=_sizes(row.file_sizes))

    return dataclasses.replace(cs, torrents=tuple(apply(t) for t in cs.torrents))


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


class DbHistoryStore:
    """``contracts.history_store.HistoryStateStore`` on the run's DB session (committed with the source state)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def load(self, instance_id: int) -> bytes | None:
        try:
            row = self.db.get(models.ArrHistoryState, instance_id)
        except Exception:  # noqa: BLE001 - a broken cache only costs a full read
            log.exception("history state load failed for instance %s", instance_id)
            return None
        return bytes(row.blob) if row is not None else None

    def save(self, instance_id: int, blob: bytes) -> None:
        row = self.db.get(models.ArrHistoryState, instance_id)
        if row is None:
            self.db.add(models.ArrHistoryState(instance_id=instance_id, blob=bytes(blob)))
        else:
            row.blob = bytes(blob)


class RunInProgressError(Exception):
    def __init__(self, run_id: int | None) -> None:
        super().__init__("a run is already in progress")
        self.run_id = run_id


class EngineCapabilityError(Exception):
    """Message is safe."""


class EmptyListingError(Exception):
    """Message is safe."""


class PolicyError(Exception):
    """Engine rejected the policy; message is safe (rule ids/names only)."""


def safe_error(exc: BaseException) -> str:
    """Message safe to store/show: IntegrationError messages are sanitized by contract; others are not."""
    if isinstance(exc, IntegrationError):
        return str(exc)[:500] or type(exc).__name__
    if isinstance(exc, UrlError):
        return str(exc)
    if isinstance(exc, PolicyError | EngineCapabilityError | EmptyListingError):
        return str(exc)
    if isinstance(exc, NotImplementedError):
        return "not available yet (component not implemented)"
    return f"unexpected error ({type(exc).__name__})"


_OUTAGE_CODES = frozenset({c.ReasonCode.INSTANCE_UNAVAILABLE, c.ReasonCode.MEDIA_SERVER_UNAVAILABLE})
_OUTAGE_CODE_VALUES = frozenset(x.value for x in _OUTAGE_CODES)


def _absent_parents(db: Session, snapshot: c.ScanSnapshot) -> tuple[c.PersistedParent, ...]:
    """SPEC 5.6 X6: stored parents no longer in any client read this run, with their children that are still present.

    Parents in a client that failed to read are not passed (the run is partial and freezes anyway)."""
    failed = {f.source_id for f in snapshot.failures if f.source_kind == "client"}
    present = {(t.client_id, t.hash) for cs in snapshot.clients for t in cs.torrents}
    groups: dict[TorrentKey, list[models.CrossSeedLink]] = {}
    for link in db.scalars(select(models.CrossSeedLink)):
        key = (link.parent_client_id, link.parent_hash)
        child_here = (link.child_client_id, link.child_hash) in present
        if key not in present and link.parent_client_id not in failed and child_here:
            groups.setdefault(key, []).append(link)
    out = []
    for (cid, h), links in sorted(groups.items()):
        last = max(links, key=lambda x: x.parent_last_seen_at)
        out.append(
            c.PersistedParent(
                client_id=cid,
                hash=h,
                name=last.parent_name,
                size_bytes=last.parent_size,
                files=tuple(last.parent_files),
                file_sizes=tuple(last.parent_file_sizes),
                instance_ids=tuple(last.parent_instance_ids),
                media=tuple(c.MediaRef(i, c.MediaType(t), m) for i, t, m in last.parent_media),
                superseded=last.parent_superseded,
                superseded_at=last.parent_superseded_at,
                children=tuple(sorted((x.child_client_id, x.child_hash) for x in links)),
            )
        )
    return tuple(out)


def _sync_cross_seed_links(
    db: Session, snapshot: c.ScanSnapshot, by_key: Mapping[TorrentKey, TorrentAssessment], now: datetime
) -> None:
    """SPEC 5.6 X6: replace each present child's links with this run's parents. Links to absent parents stay
    while the child exists; links of children that are gone (in a client read this run) or done are removed."""
    torrents = {(t.client_id, t.hash): t for cs in snapshot.clients for t in cs.torrents}
    read = {cs.client_id for cs in snapshot.clients}
    done = {
        (x.client_id, x.hash)
        for x in db.scalars(select(models.Candidate).where(models.Candidate.status == CandidateStatus.DONE.value))
    }
    existing: dict[tuple[TorrentKey, TorrentKey], models.CrossSeedLink] = {
        ((x.child_client_id, x.child_hash), (x.parent_client_id, x.parent_hash)): x
        for x in db.scalars(select(models.CrossSeedLink))
    }
    wanted: set[tuple[TorrentKey, TorrentKey]] = set()
    for child, a in by_key.items():
        for p in getattr(a, "cross_seed_parents", ()) or ():
            wanted.add((child, p.key))
            parent_t, parent_a = torrents.get(p.key), by_key.get(p.key)
            row = existing.get((child, p.key))
            if parent_t is None or parent_a is None:  # absent parent: keep what was stored, refresh the verdict
                if row is not None:
                    row.parent_superseded, row.parent_superseded_at = p.superseded, p.superseded_at
                continue
            if parent_t.files is None or parent_t.file_sizes is None or parent_t.file_list_problem:
                continue  # X4: no proof without file lists; nothing to store yet
            if row is None:
                row = models.CrossSeedLink(
                    child_client_id=child[0], child_hash=child[1], parent_client_id=p.key[0], parent_hash=p.key[1]
                )
                db.add(row)
            row.parent_name, row.parent_size = parent_t.name, parent_t.size_bytes
            row.parent_files, row.parent_file_sizes = list(parent_t.files), list(parent_t.file_sizes)
            row.parent_instance_ids = list(parent_a.instance_ids)
            row.parent_media = sorted(
                [m.media.instance_id, m.media.media_type.value, m.media.media_id] for m in parent_a.media
            )
            row.parent_superseded, row.parent_superseded_at = p.superseded, p.superseded_at
            row.parent_last_seen_at = now
    for (child, parent), row in existing.items():
        if child in done or (child[0] in read and child not in torrents):
            db.delete(row)  # the child is gone or was removed by ArrJanitor
        elif child in torrents and (child, parent) not in wanted and parent in torrents:
            db.delete(row)  # a present parent no longer matches this child


def _parents_json(a: TorrentAssessment | None) -> list[dict[str, Any]]:
    return [
        {"client_id": p.key[0], "hash": p.key[1], "name": p.name, "present": p.present, "superseded": p.superseded}
        for p in (getattr(a, "cross_seed_parents", ()) or ())
    ]


def _reason_dicts(reasons: Any) -> list[dict[str, str]]:
    return [{"code": str(r.code), "message": r.message} for r in reasons]


def _check_dict(chk: Any) -> dict[str, Any]:
    return {
        "server_id": chk.server_id,
        "server_name": chk.server_name,
        "listed": chk.listed,
        "matches": [
            {
                "item_key": m.item_key,
                "item_title": m.item_title,
                "library": m.library,
                "server_path": m.server_path,
                "match": m.match,
            }
            for m in chk.matches
        ],
    }


def _close(obj: Any) -> None:
    try:
        obj.close()
    except Exception:  # noqa: BLE001
        log.debug("close failed", exc_info=True)


class RunManager:
    def __init__(
        self,
        factory: sessionmaker[Session],
        integrations: Integrations,
        engine: ModuleType | Any,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.factory, self.integrations, self.engine, self.clock = factory, integrations, engine, clock
        self.sleep: Callable[[float], None] = time.sleep  # pause between file-list batches (tests replace it)
        self._lock = threading.Lock()
        self._running_id: int | None = None
        self._thread: threading.Thread | None = None
        self._pending_apply = False

    # ------------------------------------------------------------------------------------- control
    @property
    def running_run_id(self) -> int | None:
        return self._running_id

    def recover(self) -> None:
        """Mark runs left 'running' by a crash/restart as failed."""
        with self.factory() as db:
            db.execute(
                update(models.Run)
                .where(models.Run.status == RunStatus.RUNNING.value)
                .values(status=RunStatus.FAILED.value, error="interrupted by restart", finished_at=self.clock())
            )
            db.commit()

    def start(self, trigger: RunTrigger, *, dry_run: bool = False, background: bool = True) -> int:
        with self._lock:
            if self._running_id is not None:
                raise RunInProgressError(self._running_id)
            with self.factory() as db:
                run = models.Run(
                    trigger=trigger.value,
                    mode=get_settings(db)["mode"],
                    dry_run=dry_run,
                    status=RunStatus.RUNNING.value,
                    started_at=self.clock(),
                    stats=RunStats().model_dump(),
                    failures=[],
                )
                db.add(run)
                db.commit()
                run_id = run.id
            self._running_id = run_id
            if trigger is RunTrigger.APPLY:
                self._pending_apply = False
        if background:
            self._thread = threading.Thread(target=self._run_guarded, args=(run_id,), name=f"run-{run_id}", daemon=True)
            self._thread.start()
        else:
            self._run_guarded(run_id)
        return run_id

    def request_apply(self, *, background: bool = True) -> int | None:
        """Start an apply run now, or right after the current run finishes. Returns the run id if started."""
        try:
            return self.start(RunTrigger.APPLY, background=background)
        except RunInProgressError:
            self._pending_apply = True
            return None

    def wait(self, timeout: float | None = 30) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    def _run_guarded(self, run_id: int) -> None:
        try:
            self._run(run_id)
        except Exception as exc:  # noqa: BLE001 - last line of defence; recorded on the run
            log.exception("run %s failed", run_id)
            with self.factory() as db:
                run = db.get(models.Run, run_id)
                if run is not None:
                    run.status, run.error, run.finished_at = RunStatus.FAILED.value, safe_error(exc), self.clock()
                    audit(
                        db,
                        actor="system",
                        event="run_finished",
                        result="failed",
                        run_id=run_id,
                        message=f"run {run_id} failed: {safe_error(exc)}",
                        commit=False,
                    )
                self._finish(db, run_id)
        finally:
            with self._lock:
                if self._running_id == run_id:  # never clear a run started after this one finished
                    self._running_id = None
                pending = self._pending_apply
            if pending:
                self.request_apply()

    # ----------------------------------------------------------------------------------- the run
    def _read_sources(self, db: Session) -> tuple[c.ScanSnapshot, dict[int, DownloadClientAdapter], dict[int, str]]:
        integ = self.integrations
        failures: list[c.SourceFailure] = []
        arr_snaps: list[c.ArrSnapshot] = []
        client_snaps: list[c.ClientSnapshot] = []
        adapters: dict[int, DownloadClientAdapter] = {}
        names: dict[int, str] = {}

        def fail(kind: str, row: Any, exc: Exception) -> None:
            msg = safe_error(exc)
            if not isinstance(exc, IntegrationError | UrlError | EngineCapabilityError | EmptyListingError):
                log.exception("%s %s read failed", kind, row.id)
            row.last_error = msg
            failures.append(c.SourceFailure(kind, row.id, row.name, msg))

        for row in db.scalars(select(models.ArrInstance).where(models.ArrInstance.enabled.is_(True))):
            client: ArrClient | None = None
            try:
                integ.check_target(row.url)
                client = self._make_arr(configs.arr_config(row), db)
                arr_snaps.append(client.snapshot())
                row.last_sync_at, row.last_error = self.clock(), None
            except Exception as exc:  # noqa: BLE001
                fail("arr", row, exc)
            finally:
                if client is not None:
                    _close(client)
        for row in db.scalars(select(models.DownloadClient).where(models.DownloadClient.enabled.is_(True))):
            names[row.id] = row.name
            try:
                integ.check_target(row.url)
                adapter = integ.make_download_client(configs.client_config(row))
                adapters[row.id] = adapter
                torrents = adapter.list_torrents()
                client_snaps.append(
                    c.ClientSnapshot(row.id, c.ClientKind(row.kind), row.name, self.clock(), tuple(torrents))
                )
                row.last_sync_at, row.last_error = self.clock(), None
            except Exception as exc:  # noqa: BLE001
                fail("client", row, exc)
        media_snaps: list[c.MediaServerSnapshot] = []
        for row in db.scalars(select(models.MediaServer).where(models.MediaServer.enabled.is_(True))):
            ms: MediaServerClient | None = None
            try:
                if MEDIA_SERVER_CHECK not in getattr(self.engine, "CAPABILITIES", frozenset()):
                    raise EngineCapabilityError(
                        "the engine does not implement the media-server check yet; no actions are possible "
                        "while a media server is enabled"
                    )
                integ.check_target(row.url)
                cfg = configs.media_server_config(row)
                ms = integ.media_server_factory()(cfg)
                files = ms.list_files()
                if not files:  # a wrong token scope or an unmounted library must never look like "nothing listed"
                    raise EmptyListingError("media server listed no library files; treated as unavailable")
                media_snaps.append(
                    c.MediaServerSnapshot(
                        row.id, c.MediaServerKind(row.kind), row.name, self.clock(), cfg.path_mappings, tuple(files)
                    )
                )
                row.last_sync_at, row.last_error, row.last_file_count = self.clock(), None, len(files)
            except Exception as exc:  # noqa: BLE001
                fail("media_server", row, exc)
            finally:
                if ms is not None:
                    _close(ms)
        db.commit()
        snapshot = c.ScanSnapshot(tuple(arr_snaps), tuple(client_snaps), tuple(failures), tuple(media_snaps))
        return snapshot, adapters, names

    def _make_arr(self, cfg: c.ArrInstanceConfig, db: Session) -> ArrClient:
        fn = self.integrations.make_arr_client
        if _accepts_kwarg(fn, "history_store"):
            return fn(cfg, history_store=DbHistoryStore(db))  # type: ignore[call-arg]
        return fn(cfg)

    def _attach_files(
        self,
        db: Session,
        snapshot: c.ScanSnapshot,
        adapters: dict[int, DownloadClientAdapter],
        now: datetime,
        settings: dict[str, Any],
    ) -> tuple[c.ScanSnapshot, dict[int, tuple[int, int]]]:
        """Phase 2 of the client read (SPEC 4.4): warm the per-torrent file-list cache within a budget.

        Cached lists (valid while name, size, content_path and save_path are unchanged) are applied, then every
        torrent still without a list is fetched, phase-1-superseded torrents first, in sequential batches of
        ``file_fetch_batch_size`` with a pause between batches and at most ``file_fetch_max_batches`` batches per
        client per run. A missing list can only *remove* protection (sharers), so clients that are not fully
        indexed are returned in ``incomplete`` ({client_id: (indexed, total)}) and the caller blocks every
        data-deleting action they affect. A failed fetch, or a hash missing from the answer that the client still
        lists, is a client failure (run partial).
        """
        cache = {
            (r.client_id, r.hash): r
            for r in db.scalars(select(models.Torrent).where(models.Torrent.files_for_name.is_not(None)))
        }
        clients = [_with_cached_files(cs, cache) for cs in snapshot.clients]
        snapshot = dataclasses.replace(snapshot, clients=tuple(clients))
        problems = {
            (cid, h)
            for cid, h in db.execute(
                select(models.Torrent.client_id, models.Torrent.hash).where(
                    models.Torrent.file_list_problem.is_not(None)
                )
            )
        } | {k for k, r in cache.items() if _has_unknown_size(r)}
        if all(t.files is not None for cs in clients for t in cs.torrents):
            return snapshot, {}
        first = {a.key for a in self.engine.detect(snapshot, now) if a.superseded}
        batch = max(1, min(int(settings["file_fetch_batch_size"]), FILE_FETCH_BATCH_MAX))
        budget = batch * max(1, int(settings["file_fetch_max_batches"]))
        pause = max(0, int(settings["file_fetch_pause_ms"])) / 1000
        failures = list(snapshot.failures)
        incomplete: dict[int, tuple[int, int]] = {}
        out: list[c.ClientSnapshot] = []
        for cs in clients:
            # torrents whose list was unusable or had an unknown size last time first (never served from the cache,
            # so they stay indexed every run and pick up a size the client reports later),
            # then phase-1-superseded ones
            missing = sorted(
                (t.hash for t in cs.torrents if t.files is None),
                key=lambda h: ((cs.client_id, h) not in problems, (cs.client_id, h) not in first, h),
            )
            fetch = getattr(adapters.get(cs.client_id), "fetch_files", None)
            if not missing or fetch is None:  # fetch None: adapter predating SPEC 4.4 (lists files itself)
                out.append(cs)
                continue
            try:
                got, gone = self._fetch_files(adapters[cs.client_id], missing[:budget], batch, pause)
            except _FetchError as exc:
                self._client_failed(db, failures, cs, str(exc))
                out.append(cs)
                continue
            cs = _apply_files(cs, got, gone)
            known = sum(1 for t in cs.torrents if t.files is not None)
            if known < len(cs.torrents):
                incomplete[cs.client_id] = (known, len(cs.torrents))
            log.info("client %s: file lists for %d of %d torrents", cs.client_id, known, len(cs.torrents))
            out.append(cs)
        db.commit()
        return dataclasses.replace(snapshot, clients=tuple(out), failures=tuple(failures)), incomplete

    def _fetch_files(
        self, adapter: DownloadClientAdapter, hashes: list[str], batch: int, pause: float
    ) -> tuple[dict[str, c.TorrentFiles], set[str]]:
        """Fetch in sequential batches. Returns (lists, hashes confirmed gone from a fresh listing)."""
        got: dict[str, c.TorrentFiles] = {}
        try:
            for i in range(0, len(hashes), batch):
                if i and pause:
                    self.sleep(pause)
                part = hashes[i : i + batch]
                for h, tf in adapter.fetch_files(part).items():
                    got[h.lower()] = tf
            absent = {h for h in hashes if h not in got}
            if not absent:
                return got, set()
            listed = {t.hash for t in adapter.list_torrents()}
        except Exception as exc:  # noqa: BLE001
            if not isinstance(exc, IntegrationError):
                log.exception("file list fetch failed")
            raise _FetchError(f"file list fetch failed: {safe_error(exc)}") from exc
        still = absent & listed
        if still:
            raise _FetchError(
                f"file list fetch failed: no file list for {len(still)} torrent(s) the client still lists"
            )
        return got, absent

    def _client_failed(self, db: Session, failures: list[c.SourceFailure], cs: c.ClientSnapshot, msg: str) -> None:
        row = db.get(models.DownloadClient, cs.client_id)
        if row is not None:
            row.last_error = msg
        failures.append(c.SourceFailure("client", cs.client_id, cs.name, msg))

    def _verify_before_acting(
        self,
        db: Session,
        snapshot: c.ScanSnapshot,
        adapters: dict[int, DownloadClientAdapter],
        plan: ActionPlan,
        decisions: list[CandidateDecision],
        settings: dict[str, Any],
    ) -> c.ScanSnapshot:
        """Hole 3 (SPEC 4.4): fresh file lists for every planned torrent and its known sharers, never the cache.

        Returns the snapshot with those lists replaced (the caller re-runs detect/evaluate/plan on it); a failure
        is recorded as a client failure in the returned snapshot, which stops execution.
        """
        by_key = {d.assessment.key: d for d in decisions}
        keys: set[TorrentKey] = set()
        for a in plan.actions:
            keys.add(a.key)
            d = by_key.get(a.key)
            if d is not None:
                keys.update((a.key[0], h) for h in d.shares_data_with)
                keys.update(tuple(k) for k in d.shares_data_with_other_clients)
                keys.update(tuple(k) for k in getattr(d, "data_group", ()))
        batch = max(1, min(int(settings["file_fetch_batch_size"]), FILE_FETCH_BATCH_MAX))
        pause = max(0, int(settings["file_fetch_pause_ms"])) / 1000
        failures = list(snapshot.failures)
        out = []
        for cs in snapshot.clients:
            hashes = sorted(h for cid, h in keys if cid == cs.client_id)
            adapter = adapters.get(cs.client_id)
            if not hashes or getattr(adapter, "fetch_files", None) is None:
                out.append(cs)
                continue
            try:
                got, gone = self._fetch_files(adapter, hashes, batch, pause)  # type: ignore[arg-type]
            except _FetchError as exc:
                self._client_failed(db, failures, cs, f"before acting: {exc}")
                out.append(cs)
                continue
            out.append(_apply_files(cs, got, gone))
        db.commit()
        return dataclasses.replace(snapshot, clients=tuple(out), failures=tuple(failures))

    def _run(self, run_id: int) -> None:
        eng = self.engine
        with self.factory() as db:
            run = db.get(models.Run, run_id)
            assert run is not None
            settings = get_settings(db)
            mode = c.Mode(run.mode)
            audit(
                db,
                actor="system",
                event="run_started",
                result="ok",
                run_id=run_id,
                message=f"{run.trigger} run started (mode {mode.value}{', dry run' if run.dry_run else ''})",
            )

            adapters: dict[int, DownloadClientAdapter] = {}
            try:
                snapshot, adapters, client_names = self._read_sources(db)
                now = self.clock()
                snapshot, incomplete = self._attach_files(db, snapshot, adapters, now, settings)
                pol = configs.policy(db, settings)
                snapshot = dataclasses.replace(snapshot, unread_clients=_unread_clients(db, snapshot, now))
                if pol.clean_cross_seeds:  # SPEC 5.6; off = snapshot.cross_seeds stays None (rc.1 behaviour)
                    snapshot = dataclasses.replace(
                        snapshot,
                        cross_seeds=c.CrossSeedInput(
                            file_lists_complete=not incomplete, absent_parents=_absent_parents(db, snapshot)
                        ),
                    )
                existing: dict[TorrentKey, CandidateStatus] = {}
                approved_as: dict[TorrentKey, tuple[str | None, bool]] = {}  # action/delete_data the owner approved
                for x in db.scalars(select(models.Candidate)):
                    existing[(x.client_id, x.hash)] = CandidateStatus(x.status)
                    if x.status == CandidateStatus.APPROVED.value:
                        approved_as[(x.client_id, x.hash)] = (x.planned_action, bool(x.delete_data))
                revoked: dict[TorrentKey, str | None] = {}  # key -> approved action that no longer covers it
                plan_mode = c.Mode.AUTO if run.dry_run else mode
                blocked = _blocked_deletes(snapshot, incomplete)

                def evaluate_all(snap: c.ScanSnapshot):  # noqa: ANN202
                    ok = {s.client_id for s in snap.clients if not _failed_client(snap, s.client_id)}
                    assessed = list(eng.detect(snap, now))
                    try:
                        decided = list(eng.evaluate([a for a in assessed if a.superseded], snap, pol, now))
                    except ValueError as exc:  # Engine: invalid policy (SPEC 6.5 / deviation 7) -> run fails
                        raise PolicyError(f"invalid rules: {str(exc)[:300]}") from exc
                    approved = {k for k, st in existing.items() if st is CandidateStatus.APPROVED and k[0] in ok}
                    # an approval covers the action the owner saw, or a less destructive one (SPEC 6.6)
                    revoked.clear()
                    for d in decided:
                        k = d.assessment.key
                        if k in approved and not lifecycle.approval_covers(
                            *approved_as[k], d.action.value if d.action else None, d.delete_data
                        ):
                            revoked[k] = approved_as[k][0]
                    approved -= revoked.keys()
                    # skipped / excluded / done / gone are never planned again (until the user resets them)
                    plannable = [d for d in decided if existing.get(d.assessment.key) not in lifecycle.STICKY]
                    planned = eng.plan(
                        plannable, mode=plan_mode, approved=approved, max_actions=pol.max_actions_per_run
                    )
                    return ok, assessed, decided, _defer_blocked(planned, blocked, decided)

                ok_clients, assessments, decisions, plan = evaluate_all(snapshot)
                results: list[ActionResult] = []
                if plan.actions and not run.dry_run and not snapshot.failures:
                    # never act on a cached file list: refetch the planned torrents and their sharers, re-decide
                    snapshot = self._verify_before_acting(db, snapshot, adapters, plan, decisions, settings)
                    ok_clients, assessments, decisions, plan = evaluate_all(snapshot)
                failures = snapshot.failures
                if plan.actions and (run.dry_run or not failures):
                    live = {k: a for k, a in adapters.items() if k in ok_clients}
                    results = list(eng.execute(plan, live, dry_run=run.dry_run, clock=self.clock))
            finally:
                for adapter in adapters.values():
                    _close(adapter)

            stats = self._persist(
                db,
                run,
                mode,
                snapshot,
                assessments,
                decisions,
                results,
                {d.key: d.reason for d in plan.deferred},
                ok_clients,
                client_names,
                partial=bool(failures),
                revoked=revoked,
            )
            stats.actions_planned = len(plan.actions)
            run.stats = stats.model_dump()
            run.failures = [
                {"source_kind": f.source_kind, "source_id": f.source_id, "name": f.name, "error": f.error}
                for f in failures
            ]
            run.status = (RunStatus.PARTIAL if failures else RunStatus.SUCCEEDED).value
            run.finished_at = self.clock()
            msg = (
                f"run {run_id} {run.status}: {stats.superseded} superseded, {stats.eligible} eligible, "
                f"{stats.actions_ok} actions ok, {stats.actions_failed} failed"
            )
            if stats.actions_aborted:
                msg += f", {stats.actions_aborted} not attempted"
            if failures:
                msg = (
                    f"run {run_id} partial: not evaluated ({len(failures)} source(s) failed: "
                    f"{', '.join(f.name for f in failures)}); no actions executed, candidates unchanged"
                )
            else:
                if stats.kept_by_media_server:
                    msg += f", {stats.kept_by_media_server} kept by media server"
                if stats.waiting_for_indexing:
                    msg += f", {stats.waiting_for_indexing} waiting for file-list indexing"
            audit(
                db,
                actor="system",
                event="run_finished",
                result="partial" if failures else "ok",
                run_id=run_id,
                message=msg,
                details={"stats": run.stats},
                commit=False,
            )
            self._finish(db, run_id)

    def _finish(self, db: Session, run_id: int) -> None:
        """Commit the finished run and free the slot together: once GET /runs/{id} reads it finished, POST /runs is
        accepted (no 409 window)."""
        with self._lock:
            db.commit()
            if self._running_id == run_id:
                self._running_id = None

    # ------------------------------------------------------------------------------------ persist
    def _persist(
        self,
        db: Session,
        run: models.Run,
        mode: c.Mode,
        snapshot: c.ScanSnapshot,
        assessments: list[TorrentAssessment],
        decisions: list[CandidateDecision],
        results: list[ActionResult],
        deferred: dict[TorrentKey, Any],
        ok_clients: set[int],
        client_names: dict[int, str],
        *,
        partial: bool,
        revoked: Mapping[TorrentKey, str | None] | None = None,
    ) -> RunStats:
        now = self.clock()
        stats = RunStats()
        revoked = revoked or {}
        by_key = {a.key: a for a in assessments}
        dec_by_key = {d.assessment.key: d for d in decisions}
        res_by_key = {r.planned.key: r for r in results}
        present = {(t.client_id, t.hash) for s in snapshot.clients for t in s.torrents}

        # --- torrent snapshot (only clients read successfully)
        kept_rows = 0
        for cs in snapshot.clients:
            existing = {
                t.hash: t for t in db.scalars(select(models.Torrent).where(models.Torrent.client_id == cs.client_id))
            }
            seen: set[str] = set()
            for t in cs.torrents:
                seen.add(t.hash)
                a = by_key.get((t.client_id, t.hash))
                row = existing.get(t.hash)
                if row is None:
                    row = models.Torrent(client_id=t.client_id, hash=t.hash, first_seen_at=now)
                    db.add(row)
                cache_key = (t.name, t.size_bytes, t.content_path, t.save_path)
                if t.files is None and (row.files_for_name, row.files_for_size, row.content_path, row.save_path) != (
                    cache_key
                ):  # torrent changed and its list was not refetched: the cached list is void
                    row.files = row.file_sizes = row.files_for_name = row.files_for_size = None
                row.name, row.size_bytes, row.state, row.progress = t.name, t.size_bytes, t.state.value, t.progress
                row.save_path, row.content_path = t.save_path, t.content_path
                row.added_at, row.completed_at = t.added_at, t.completed_at
                row.seeding_time_s = int(t.seeding_time.total_seconds()) if t.seeding_time is not None else None
                row.ratio, row.category, row.tags = t.ratio, t.category, list(t.tags)
                row.tracker_hosts = list(c.tracker_hosts(t.trackers))
                if t.file_list_problem:  # SPEC 4.4: shown on the torrent, never cached (refetched next run)
                    row.file_list_problem = t.file_list_problem
                    row.files = row.file_sizes = row.files_for_name = row.files_for_size = None
                elif t.files is not None:
                    row.file_list_problem = None
                if (
                    not t.file_list_problem
                    and t.files is not None
                    and t.file_sizes is not None
                    and len(t.files) == len(t.file_sizes)
                ):
                    files, sizes = list(t.files), list(t.file_sizes)
                    if (row.files, row.file_sizes, row.files_for_name, row.files_for_size) != (
                        files,
                        sizes,
                        t.name,
                        t.size_bytes,
                    ):
                        row.files, row.file_sizes = files, sizes
                        row.files_for_name, row.files_for_size, row.files_fetched_at = t.name, t.size_bytes, now
                # A partial run is not evaluated: torrents already known keep the verdict of the last evaluated
                # run (e.g. "kept by media server" during a Plex outage); only new torrents take this run's view.
                if partial and row.headline_reason:
                    outage = [r for r in (a.reasons if a else ()) if r.code in _OUTAGE_CODES]
                    kept = [r for r in row.reasons or () if r.get("code") not in _OUTAGE_CODE_VALUES]
                    row.reasons = kept + _reason_dicts(outage)  # last verdict plus why this run did not evaluate
                else:
                    row.arr_instance_ids = list(a.instance_ids) if a else []
                    row.superseded = bool(a and a.superseded)
                    row.superseded_at = a.superseded_at if a else None
                    row.reasons = _reason_dicts(a.reasons) if a else []
                    row.headline_reason = (
                        str(a.reasons[0].code) if a and a.reasons else c.ReasonCode.NOT_GRABBED_BY_ARR.value
                    )
                    row.cross_seed_parents = _parents_json(a)
                kept_rows += row.headline_reason == c.ReasonCode.STILL_IN_MEDIA_SERVER.value
                row.last_seen_at, row.last_run_id = now, run.id
            for h, row in existing.items():
                if h not in seen:
                    db.delete(row)
            stats.torrents_seen += len(cs.torrents)
        if not partial and snapshot.cross_seeds is not None:
            _sync_cross_seed_links(db, snapshot, by_key, now)
        # by the grab check, not the headline: a cross-seed has a headline of its own and its parents' instance ids
        stats.arr_grabbed = sum(1 for a in assessments if a.instance_ids and not a.cross_seed_parents)
        stats.cross_seeds = sum(1 for a in assessments if a.cross_seed_parents)

        def log_status(
            key: TorrentKey,
            name: str,
            prev: str | None,
            new: str,
            reasons: list,
            size: int,
            rule_id: int | None = None,
            rule_name: str | None = None,
            note: str = "",
        ) -> None:
            audit(
                db,
                actor="system",
                event="candidate_status",
                result="ok",
                run_id=run.id,
                client_id=key[0],
                client_name=client_names.get(key[0]),
                hash=key[1],
                torrent_name=name,
                rule_id=rule_id,
                rule_name=rule_name,
                size_bytes=size,
                reasons=reasons,
                message=f"{name}: {prev or 'new'} -> {new}{note}",
                details={"from": prev, "to": new},
                commit=False,
            )

        # --- partial run (SPEC 7, decided 2026-12-27): candidate lifecycle is frozen. No new candidates, no status
        # changes, no revoked approvals, no not_superseded flips; only stats and the run record. Nothing executes.
        stats.kept_by_media_server = sum(
            1 for a in assessments if a.reasons and a.reasons[0].code is c.ReasonCode.STILL_IN_MEDIA_SERVER
        )
        stats.waiting_for_indexing = sum(
            1 for r in deferred.values() if getattr(r, "code", None) is c.ReasonCode.FILE_LISTS_INCOMPLETE
        )
        if partial:
            stats.evaluated = False
            stats.kept_by_media_server = kept_rows  # last evaluated verdicts, kept in the snapshot above
            for d in decisions:
                stats.superseded += 1
                stats.bytes_reclaimable += d.reclaimable_bytes
                stats.waiting += d.status is c.DecisionStatus.WAITING
                stats.eligible += d.status is c.DecisionStatus.ELIGIBLE
            stats.actions_dry_run = sum(1 for r in results if r.status is c.ActionStatus.DRY_RUN)
            return stats

        # --- candidates for superseded torrents
        replacing_titles = _replacing_titles(snapshot, [m for d in dec_by_key.values() for m in d.assessment.media])
        cands = {(x.client_id, x.hash): x for x in db.scalars(select(models.Candidate))}
        action_audits: dict[TorrentKey, dict[str, Any]] = {}  # written below in execution order
        unread = {
            (t.client_id, t.hash): {
                "client_id": u.client_id,
                "client_name": u.name,
                "hash": t.hash,
                "name": t.name,
                "reason": u.reason,
                "last_seen_at": u.last_seen_at.isoformat() if u.last_seen_at else None,
            }
            for u in snapshot.unread_clients
            for t in u.torrents
        }
        for key, d in dec_by_key.items():
            a = d.assessment
            stats.superseded += 1
            stats.bytes_reclaimable += d.reclaimable_bytes
            stats.waiting += d.status is c.DecisionStatus.WAITING
            stats.eligible += d.status is c.DecisionStatus.ELIGIBLE
            res = res_by_key.get(key)
            real = res if res is not None and res.status is not c.ActionStatus.DRY_RUN else None
            cand = cands.get(key)
            prev = CandidateStatus(cand.status) if cand else None
            new = lifecycle.next_status(prev, d.status, mode, real.status if real else None)
            escalated = key in revoked and prev is CandidateStatus.APPROVED and new is CandidateStatus.APPROVED
            if escalated:  # approval no longer covers the action: ask again
                new = CandidateStatus.PENDING_APPROVAL
            if cand is None:
                cand = models.Candidate(client_id=key[0], hash=key[1], first_seen_run_id=run.id, status=new.value)
                db.add(cand)
                cands[key] = cand
            reasons = _reason_dicts(d.reasons)
            if key in deferred and new not in lifecycle.STICKY:
                reasons.append({"code": str(deferred[key].code), "message": deferred[key].message})
            cand.name, cand.size_bytes, cand.reclaimable_bytes = a.name, a.size_bytes, d.reclaimable_bytes
            cand.decision = d.status.value
            cand.superseded_at = a.superseded_at or now
            cand.eligible_at = d.eligible_at
            cand.rule_id, cand.rule_name, cand.tracker_host = d.rule_id, d.rule_name, d.tracker_host
            cand.planned_action = d.action.value if d.action else None
            cand.delete_data = d.delete_data
            cand.action_tag = getattr(d, "action_tag", None)
            cand.media_server_checks = [_check_dict(x) for x in getattr(a, "media_server_checks", ())]
            cand.shares_data_with_other_clients = [list(k) for k in getattr(d, "shares_data_with_other_clients", ())]
            cand.shares_data_with = list(d.shares_data_with)
            cand.cross_seed_parents = _parents_json(a)
            cand.data_group = [list(k) for k in getattr(d, "data_group", ())]
            cand.group_waiting_for = [list(k) for k in getattr(d, "group_waiting_for", ())]
            cand.shares_data_with_unread = [
                unread[tuple(k)] for k in getattr(d, "shares_data_with_unread", ()) if tuple(k) in unread
            ]
            cand.possible_linked_copies = list(getattr(d, "possible_linked_copies", ()))
            cand.reclaimable_uncertain = bool(getattr(d, "reclaimable_uncertain", False)) and d.delete_data
            cand.instance_ids = list(a.instance_ids)
            cand.media = [
                MediaOut(
                    instance_id=m.media.instance_id,
                    media_type=m.media.media_type,
                    media_id=m.media.media_id,
                    title=m.title,
                    status=m.status,
                    imported_at=m.imported_at,
                    replaced_at=m.replaced_at,
                    replaced_by_download_id=m.replaced_by_download_id,
                    replaced_by_title=replacing_titles.get(m),
                ).model_dump(mode="json")
                for m in a.media
            ]
            cand.reasons = reasons
            cand.last_run_id = run.id
            if res is not None:
                field_name = {
                    c.ActionStatus.OK: "actions_ok",
                    c.ActionStatus.DRY_RUN: "actions_dry_run",
                    c.ActionStatus.FAILED: "actions_failed",
                    c.ActionStatus.ABORTED: "actions_aborted",
                }.get(res.status)
                if field_name:
                    setattr(stats, field_name, getattr(stats, field_name) + 1)
                freed = res.bytes_freed if res.status is c.ActionStatus.OK else 0
                stats.bytes_freed += freed
                if real is not None:
                    cand.executed_at = res.executed_at or now
                    cand.result_message = res.error or res.status.value
                p = res.planned
                verb = {c.ActionStatus.DRY_RUN: "would", c.ActionStatus.OK: "did"}.get(
                    res.status, f"{res.status.value}:"
                )
                action_audits[key] = dict(
                    actor="system",
                    event="action",
                    result=res.status.value,
                    dry_run=res.status is c.ActionStatus.DRY_RUN,
                    run_id=run.id,
                    client_id=key[0],
                    client_name=client_names.get(key[0]),
                    hash=key[1],
                    torrent_name=a.name,
                    rule_id=p.rule_id,
                    rule_name=d.rule_name,
                    action=p.action.value,
                    size_bytes=p.size_bytes,
                    bytes_freed=freed,
                    reasons=reasons,
                    message=f"{verb} {p.action.value.replace('_', ' ')}: {a.name}"
                    + (f" ({res.error})" if res.error else ""),
                    details={"delete_data": p.delete_data, "tag": p.tag, "group": p.group},
                    group=p.group,
                    commit=False,
                )
            if prev is not new:
                cand.status = new.value
                note = ""
                if prev is CandidateStatus.APPROVED and new in (CandidateStatus.WAITING, CandidateStatus.KEPT):
                    note = " (approval revoked: no longer eligible)"
                elif escalated:
                    action = d.action.value.replace("_", " ") if d.action else "none"
                    note = f" (approval revoked: the action is now {action}, more destructive than approved)"
                    cand.decided_by = cand.decided_at = None
                    cand.approval_revoked = {
                        "at": now.isoformat(),
                        "from_action": revoked.get(key),
                        "to_action": d.action.value if d.action else None,
                    }
                log_status(
                    key,
                    a.name,
                    prev.value if prev else None,
                    new.value,
                    reasons,
                    a.size_bytes,
                    d.rule_id,
                    d.rule_name,
                    note,
                )

        for r in results:  # action entries in execution order (a group across clients reads in the order it ran)
            entry = action_audits.pop(r.planned.key, None)
            if entry is not None:
                audit(db, **entry)
                db.flush()  # ids follow execution order
        _record_groups(db, run.id, results, client_names, stats)

        # --- existing candidates that are no longer superseded or are gone (clients read OK only)
        for key, cand in cands.items():
            if key in dec_by_key or key[0] not in ok_clients:
                continue
            cand.data_group = cand.group_waiting_for = cand.shares_data_with_unread = []
            prev = CandidateStatus(cand.status)
            new = lifecycle.status_when_not_superseded(prev, key in present)
            if new is not prev:
                cand.status = new.value
                cand.last_run_id = run.id
                if key in by_key:
                    cand.reasons = _reason_dicts(by_key[key].reasons)
                    cand.media_server_checks = [_check_dict(x) for x in by_key[key].media_server_checks]
                log_status(key, cand.name, prev.value, new.value, cand.reasons, cand.size_bytes)
        return stats
