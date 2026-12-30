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

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from arrjanitor.api.schemas import (
    ApprovalCause,
    CandidateStatus,
    ClientListHoldReason,
    ForceItemIn,
    ForceStatus,
    MediaOut,
    RunGroupMemberOut,
    RunGroupOut,
    RunStats,
    RunStatus,
    RunTrigger,
    TrackerHoldOut,
)
from arrjanitor.contracts import models as c
from arrjanitor.contracts.arr import ArrClient
from arrjanitor.contracts.download_client import FILE_FETCH_MAX_HASHES, DownloadClientAdapter
from arrjanitor.contracts.engine import (
    FORCED_REMOVAL,
    LISTING_CHECK,
    MEDIA_SERVER_CHECK,
    RARE_CHECK,
    UNREGISTERED_CHECK,
    ActionPlan,
    ActionResult,
    CandidateDecision,
    DeferredAction,
    Reason,
    TorrentAssessment,
    TorrentKey,
    TrackerObservation,
    UnmetRule,
    UnmetUnit,
)
from arrjanitor.contracts.errors import IntegrationError, ProtocolError
from arrjanitor.contracts.events import EventName, LogLevel, LogSink, LogTargetConfig
from arrjanitor.contracts.media_server import MediaServerClient
from arrjanitor.contracts.prowlarr import ListingCheck, ProwlarrClient, ProwlarrConfig
from arrjanitor.db import models

from . import (
    advance,
    client_lists,
    configs,
    daily,
    events,
    force,
    lifecycle,
    listings,
    summary,
    unregistered,
    would_remove,
)
from .audit import audit
from .bootstrap import get_settings
from .client_lists import ListNotTrustedError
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
    make_prowlarr_client: Callable[[ProwlarrConfig], ProwlarrClient] | None = None
    make_log_sink: Callable[[LogTargetConfig], LogSink] | None = None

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
            make_prowlarr_client=factory.make_prowlarr_client,
            make_log_sink=factory.make_log_sink,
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


def _quiet(o: TrackerObservation) -> bool:
    """No tracker says that it lists the torrent: no answer (client restarted), or errors that mean nothing."""
    if o.overall is c.TrackerClass.NOT_OBSERVED:
        return True
    return bool(o.statuses) and all(k is not c.TrackerClass.OK for _, k in o.statuses)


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


def retire_client_torrents(db: Session, client: models.DownloadClient, now: datetime | None = None) -> int:
    """SPEC 6.4b: copy a client's last-seen torrents to ``retired_torrent`` before the client row (and with it its
    snapshot) is deleted. Returns the number kept. The caller commits."""
    now = now or utcnow()
    db.query(models.RetiredTorrent).filter(models.RetiredTorrent.former_client_id == client.id).delete()
    n = 0
    for t in db.scalars(select(models.Torrent).where(models.Torrent.client_id == client.id)):
        files, sizes = client_lists.valid_files(t)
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


def last_seen_info(cid: int, row: models.Torrent | models.RetiredTorrent) -> c.TorrentInfo:
    """A last-seen torrent of an unread client as TorrentInfo (SPEC 6.4b); retired rows carry no state/stats."""
    files, sizes = client_lists.valid_files(row) if isinstance(row, models.Torrent) else (row.files, row.file_sizes)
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
        torrents = [last_seen_info(client.id, t) for t in sorted(rows, key=lambda r: r.hash)]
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
        torrents = [last_seen_info(cid, r) for r in rows]
        out.append(
            c.UnreadClient(cid, rows[0].client_name, "removed", max(r.last_seen_at for r in rows), tuple(torrents))
        )
    return tuple(sorted(out, key=lambda u: u.client_id))


def _failed_client(snapshot: c.ScanSnapshot, client_id: int) -> bool:
    return any(f.source_kind == "client" and f.source_id == client_id for f in snapshot.failures)


def _with_cache(cs: c.ClientSnapshot, cache: dict[TorrentKey, models.Torrent]) -> c.ClientSnapshot:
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
    if isinstance(exc, PolicyError | EngineCapabilityError | EmptyListingError | ListNotTrustedError):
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


def _unregistered_json(d: CandidateDecision, inp: c.UnregisteredInput | None) -> dict[str, Any] | None:
    u = d.assessment.unregistered
    if u is None or inp is None:
        return None
    return {
        "tracker_host": u.host,
        "message": u.message,
        "since": u.since.isoformat(),
        "scans": u.scans,
        "required_scans": inp.min_scans,
        "confirmed_from": (u.since + inp.min_age).isoformat(),
        "data_choice": d.data_choice.value if d.data_choice is not None else None,
    }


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


# a change of one of these while a run waits makes its plan out of date
_DECIDING_SETTINGS = (
    "mode",
    "max_actions_per_run",
    "cross_seed_policy",
    "cross_seeds_use_hardlinks",
    "clean_cross_seeds",
    "clean_unregistered",
)

_ASKS_PROWLARR = (RunTrigger.SCHEDULED.value, RunTrigger.MANUAL.value, RunTrigger.DAILY_CHECK.value) + (
    RunTrigger.RECHECK.value,
)
_KEEPS_ADVANCE = (CandidateStatus.WAITING, CandidateStatus.APPROVED)
_TRACKER_HOLD_CODES = frozenset({c.ReasonCode.UNREGISTERED_TRACKER_HOLD, c.ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY})
STILL_LISTED = "the client accepted the removal but still lists the torrent"
_REMOVALS = (c.RuleAction.REMOVE_WITH_DATA, c.RuleAction.REMOVE_KEEP_DATA)


class _ConfirmingAdapter:
    """SPEC 7 step 6: inside a data group every removal is confirmed before the next member runs, so data is never
    deleted under a torrent whose removal did not work. Everything else goes straight to the adapter."""

    def __init__(self, inner: DownloadClientAdapter, group_hashes: set[str], confirm: Callable[[str], bool | None]):
        self._inner, self._hashes, self._confirm = inner, group_hashes, confirm

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def remove(self, torrent_hash: str, *, delete_data: bool) -> None:
        self._inner.remove(torrent_hash, delete_data=delete_data)
        if torrent_hash not in self._hashes:
            return
        ok = self._confirm(torrent_hash)
        if ok is False:
            raise ProtocolError(STILL_LISTED)
        if ok is None:
            raise ProtocolError("the client could not be read again to confirm the removal")


def _carry_over(cs: c.ClientSnapshot, old: c.ClientSnapshot) -> c.ClientSnapshot:
    """A fresh list with the file lists and tracker states the scan already fetched, for unchanged torrents."""
    before = {t.hash: t for t in old.torrents}

    def one(t: c.TorrentInfo) -> c.TorrentInfo:
        o = before.get(t.hash)
        if o is None:
            return t
        if t.tracker_status is None and o.tracker_status is not None:
            t = dataclasses.replace(t, tracker_status=o.tracker_status, tracker_count=o.tracker_count)
        same = (t.name, t.size_bytes, t.content_path, t.save_path) == (
            o.name,
            o.size_bytes,
            o.content_path,
            o.save_path,
        )
        if t.files is None and same:
            t = dataclasses.replace(t, files=o.files, file_sizes=o.file_sizes, file_list_problem=o.file_list_problem)
        return t

    return dataclasses.replace(cs, torrents=tuple(one(t) for t in cs.torrents))


def _close(obj: Any) -> None:
    try:
        obj.close()
    except Exception:  # noqa: BLE001
        log.debug("close failed", exc_info=True)


LIBRARY_VALID = timedelta(hours=48)


@dataclass(frozen=True)
class Library:
    """What the arrs and Plex said in the last full scan. The events are in memory anyway (history cache)."""

    arr: tuple[c.ArrSnapshot, ...]
    media_servers: tuple[c.MediaServerSnapshot, ...]
    read_at: datetime
    sources: str  # changes with every change of the connections

    def usable(self, now: datetime, sources: str) -> bool:
        return self.sources == sources and now - self.read_at <= LIBRARY_VALID


def _sources_key(db: Session) -> str:
    rows = [
        (kind, r.id, r.url, getattr(r, "path_mappings", None))
        for kind, model in (("arr", models.ArrInstance), ("media", models.MediaServer))
        for r in db.scalars(select(model).where(model.enabled.is_(True)).order_by(model.id))
    ]
    return repr(rows)


def _known_only(db: Session, snapshot: c.ScanSnapshot) -> tuple[c.ScanSnapshot, dict[int, tuple[int, int]]]:
    """Recheck: the torrents the last full scan knew, with the file lists it knew. Nothing is fetched."""
    rows = {(r.client_id, r.hash): r for r in db.scalars(select(models.Torrent))}
    incomplete: dict[int, tuple[int, int]] = {}
    clients = []
    for cs in snapshot.clients:
        torrents = []
        for t in cs.torrents:
            row = rows.get((t.client_id, t.hash))
            if row is None:
                continue
            if row.file_list_problem:
                t = dataclasses.replace(t, files=(), file_sizes=(), file_list_problem=row.file_list_problem)
            elif t.files is None:
                files, sizes = client_lists.valid_files(row)
                same = row.name == t.name and row.size_bytes == t.size_bytes and row.save_path == t.save_path
                if files is not None and sizes is not None and same and row.content_path == t.content_path:
                    t = dataclasses.replace(t, files=tuple(files), file_sizes=_sizes(sizes))
            torrents.append(t)
        have = sum(t.files is not None for t in torrents)
        if have < len(torrents):
            incomplete[cs.client_id] = (have, len(torrents))
        clients.append(dataclasses.replace(cs, torrents=tuple(torrents)))
    return dataclasses.replace(snapshot, clients=tuple(clients)), incomplete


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
        self._mode_now = c.Mode.REPORT  # of the current run
        # held during a search the owner starts (pair test). A run waits for it before it reads anything, so that no
        # search ever falls between reading the sources and acting
        self.searching = threading.Lock()
        self._library: Library | None = None  # what the last full scan read, for rechecks (SPEC 7.1 S1)
        self._pending_force: list[int] = []  # confirmed force requests that wait for the current run

    # ------------------------------------------------------------------------------------- control
    @property
    def running_run_id(self) -> int | None:
        return self._running_id

    def recover(self) -> None:
        """Mark runs left 'running' by a crash/restart as failed."""
        with self.factory() as db:
            db.execute(  # stopped while Prowlarr was asked, after everything else was done and stored
                update(models.Run)
                .where(models.Run.status == RunStatus.RUNNING.value, models.Run.finished_at.is_not(None))
                .values(status=RunStatus.SUCCEEDED.value)
            )
            db.execute(
                update(models.Run)
                .where(models.Run.status == RunStatus.RUNNING.value)
                .values(status=RunStatus.FAILED.value, error="interrupted by restart", finished_at=self.clock())
            )
            force.recover(db)
            daily.job(db, self.clock())  # SPEC 6.7 V3: the first start of rc.6 counts everything before it as handled
            db.commit()

    def start(
        self,
        trigger: RunTrigger,
        *,
        dry_run: bool = False,
        background: bool = True,
        link: Callable[[Session, int], None] | None = None,
    ) -> int:
        """``link(db, run_id)`` records what the run is for, in the transaction that creates it."""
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
                db.flush()
                run_id = run.id
                if link is not None:
                    link(db, run_id)
                db.commit()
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

    def start_daily(self, due_at: datetime, *, background: bool = True) -> int:
        """SPEC 6.7 V3. Raises RunInProgressError; the scheduler tries again."""
        return self.start(
            RunTrigger.DAILY_CHECK,
            background=background,
            link=lambda db, run_id: daily.started(db, due_at, run_id, self.clock()),
        )

    def request_force(self, request_id: int, *, background: bool = True) -> int | None:
        """SPEC 6.8 W6: start the confirmed request now, or right after the current run. The run id if started."""

        def link(db: Session, run_id: int) -> None:
            req = db.get(models.ForceRequest, request_id)
            assert req is not None
            req.run_id, req.status = run_id, ForceStatus.RUNNING.value

        while True:
            try:
                return self.start(RunTrigger.FORCE, background=background, link=link)
            except RunInProgressError:
                with self._lock:
                    if self._running_id is not None:  # else that run ended just now and would never look at the queue
                        self._pending_force.append(request_id)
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
                    self._after_failure(db, run, safe_error(exc))
                self._finish(db, run_id)
        finally:
            with self._lock:
                if self._running_id == run_id:  # never clear a run started after this one finished
                    self._running_id = None
                pending = self._pending_apply
                forced = self._pending_force.pop(0) if self._pending_force else None
            if forced is not None:
                self.request_force(forced)
            elif pending:
                self.request_apply()

    def _after_failure(self, db: Session, run: models.Run, error: str) -> None:
        """What a failed run leaves behind for the daily check and for a forced removal. The caller commits."""
        if run.trigger == RunTrigger.DAILY_CHECK.value:
            daily.finished(db, False, f"The check failed: {error}", self.clock())
        if run.trigger == RunTrigger.FORCE.value:
            req = db.scalar(select(models.ForceRequest).where(models.ForceRequest.run_id == run.id))
            if req is not None:
                req.status = ForceStatus.FAILED.value
                req.message = f"The run failed ({error}). Look at Activity to see whether anything was removed."

    # ----------------------------------------------------------------------------------- the run
    def _read_sources(
        self, db: Session, run_id: int, trackers: bool, *, clients_only: bool = False
    ) -> tuple[c.ScanSnapshot, dict[int, DownloadClientAdapter], dict[int, str], set[int]]:
        """Reads everything, or the clients only (recheck). Last value: clients whose new
        torrent count the owner accepted (SPEC 4.6 L3)."""
        integ = self.integrations
        failures: list[c.SourceFailure] = []
        arr_snaps: list[c.ArrSnapshot] = []
        client_snaps: list[c.ClientSnapshot] = []
        adapters: dict[int, DownloadClientAdapter] = {}
        names: dict[int, str] = {}
        accepted: set[int] = set()

        def fail(kind: str, row: Any, exc: Exception) -> None:
            msg = safe_error(exc)
            code = None
            if isinstance(exc, ListNotTrustedError):
                code = exc.reason.value
                client_lists.hold(db, row, exc, self.clock(), run_id)
            elif not isinstance(exc, IntegrationError | UrlError | EngineCapabilityError | EmptyListingError):
                log.exception("%s %s read failed", kind, row.id)
            row.last_error = msg
            failures.append(c.SourceFailure(kind, row.id, row.name, msg, code))

        def read(kind: str, row: Any, count: int, began: float) -> None:
            events.emit(
                EventName.SOURCE_READ,
                LogLevel.DEBUG,
                f"{row.name}: read, {count} entries",
                run_id=run_id,
                source_kind=kind,
                source_id=row.id,
                source_name=row.name,
                count=count,
                duration_ms=round((time.monotonic() - began) * 1000),
            )

        arrs = select(models.ArrInstance).where(models.ArrInstance.enabled.is_(True))
        for row in () if clients_only else db.scalars(arrs).all():
            client: ArrClient | None = None
            began = time.monotonic()
            try:
                integ.check_target(row.url)
                client = self._make_arr(configs.arr_config(row), db)
                arr_snaps.append(client.snapshot())
                row.last_sync_at, row.last_error = self.clock(), None
                read("arr", row, len(arr_snaps[-1].events), began)
            except Exception as exc:  # noqa: BLE001
                fail("arr", row, exc)
            finally:
                if client is not None:
                    _close(client)
            db.commit()  # nothing stays open while the next source is read: the owner can use the app
        for row in db.scalars(select(models.DownloadClient).where(models.DownloadClient.enabled.is_(True))).all():
            names[row.id] = row.name
            began = time.monotonic()
            try:
                integ.check_target(row.url)
                adapter = integ.make_download_client(configs.client_config(row))
                adapters[row.id] = adapter
                torrents = self._list(adapter, trackers)
                now = self.clock()
                known, listed = client_lists.known_hashes(db, row.id, now), {t.hash for t in torrents}
                identity = self._identity(adapter)
                client_lists.check_identity(row, identity, len(listed), len(known), now)
                if client_lists.judge(known, listed, client_lists.accepted_count(row, now)).accepted:
                    accepted.add(row.id)
                    log.warning(
                        "client %s: %d torrents accepted by the owner (%d known)", row.id, len(listed), len(known)
                    )
                client_lists.trust(row, identity)
                client_snaps.append(
                    c.ClientSnapshot(row.id, c.ClientKind(row.kind), row.name, self.clock(), tuple(torrents))
                )
                row.last_sync_at, row.last_error = self.clock(), None
                read("client", row, len(torrents), began)
            except Exception as exc:  # noqa: BLE001
                fail("client", row, exc)
            db.commit()
        media_snaps: list[c.MediaServerSnapshot] = []
        media = select(models.MediaServer).where(models.MediaServer.enabled.is_(True))
        for row in () if clients_only else db.scalars(media).all():
            ms: MediaServerClient | None = None
            began = time.monotonic()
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
                read("media_server", row, len(files), began)
            except Exception as exc:  # noqa: BLE001
                fail("media_server", row, exc)
            finally:
                if ms is not None:
                    _close(ms)
            db.commit()
        db.commit()
        snapshot = c.ScanSnapshot(tuple(arr_snaps), tuple(client_snaps), tuple(failures), tuple(media_snaps))
        return snapshot, adapters, names, accepted

    @staticmethod
    def _list(adapter: DownloadClientAdapter, trackers: bool) -> list[c.TorrentInfo]:
        torrents = adapter.list_torrents()
        if trackers:
            return torrents
        # SPEC 5.7: while the setting is off nothing about trackers goes any further
        return [
            t
            if t.tracker_status is None and t.tracker_count is None
            else dataclasses.replace(t, tracker_status=None, tracker_count=None)
            for t in torrents
        ]

    @staticmethod
    def _identity(adapter: DownloadClientAdapter) -> str | None:
        fn = getattr(adapter, "daemon_identity", None)  # contracts.download_client.DaemonIdentifier
        return fn() if fn is not None else None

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
        clients = [_with_cache(cs, cache) for cs in snapshot.clients]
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

    def _client_failed(
        self, db: Session, failures: list[c.SourceFailure], cs: c.ClientSnapshot, msg: str, code: str | None = None
    ) -> None:
        row = db.get(models.DownloadClient, cs.client_id)
        if row is not None:
            row.last_error = msg
        failures.append(c.SourceFailure("client", cs.client_id, cs.name, msg, code))

    def _read_trackers(
        self,
        db: Session,
        snapshot: c.ScanSnapshot,
        adapters: dict[int, DownloadClientAdapter],
        settings: dict[str, Any],
        first: set[TorrentKey],
        only: set[TorrentKey] | None = None,
    ) -> c.ScanSnapshot:
        """SPEC 5.7 U1: ``fetch_trackers`` for torrents whose listing had no tracker state. ``first``: read before the
        others; ``only``: read these again (before acting), whatever is known, within the same budget."""
        batch = max(1, min(int(settings["file_fetch_batch_size"]), FILE_FETCH_BATCH_MAX))
        budget = batch * max(1, int(settings["file_fetch_max_batches"]))
        pause = max(0, int(settings["file_fetch_pause_ms"])) / 1000
        failures, out = list(snapshot.failures), []
        last_read = {
            (cid, h): at
            for cid, h, at in db.execute(
                select(models.Torrent.client_id, models.Torrent.hash, models.Torrent.trackers_read_at)
            )
            if at is not None
        }
        never = datetime.min.replace(tzinfo=UTC)
        for cs in snapshot.clients:
            fetch = getattr(adapters.get(cs.client_id), "fetch_trackers", None)
            if only is not None:
                hashes = sorted(
                    (h for cid, h in only if cid == cs.client_id), key=lambda h: ((cs.client_id, h) not in first, h)
                )[: max(budget, sum(1 for cid, _ in first if cid == cs.client_id))]
            else:
                hashes = sorted(
                    (t.hash for t in cs.torrents if t.tracker_status is None),
                    key=lambda h: ((cs.client_id, h) not in first, last_read.get((cs.client_id, h), never), h),
                )[:budget]
            if not hashes or fetch is None:
                out.append(cs)
                continue
            got: dict[str, c.TrackerReport] = {}
            try:
                for i in range(0, len(hashes), batch):
                    if i and pause:
                        self.sleep(pause)
                    got.update(fetch(hashes[i : i + batch]))
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, IntegrationError):
                    log.exception("tracker state fetch failed")
                self._client_failed(db, failures, cs, f"tracker state fetch failed: {safe_error(exc)}")
                out.append(cs)
                continue
            out.append(
                dataclasses.replace(
                    cs,
                    torrents=tuple(
                        dataclasses.replace(t, tracker_status=got[t.hash].status, tracker_count=got[t.hash].count)
                        if t.hash in got
                        else t
                        for t in cs.torrents
                    ),
                )
            )
        db.commit()
        return dataclasses.replace(snapshot, clients=tuple(out), failures=tuple(failures))

    def _relist(
        self,
        db: Session,
        run_id: int,
        snapshot: c.ScanSnapshot,
        adapters: dict[int, DownloadClientAdapter],
        accepted: set[int],
        trackers: bool,
    ) -> tuple[c.ScanSnapshot, set[TorrentKey]]:
        """SPEC 4.6 L4: list every client again until two consecutive lists hold the same hashes. Second value: the
        torrents whose tracker state is still the scan's, because the listing does not carry it."""
        carried: set[TorrentKey] = set()
        db.commit()  # no open transaction while waiting: the owner can still use the app
        failures = list(snapshot.failures)
        current = {cs.client_id: cs for cs in snapshot.clients}
        settled: dict[int, c.ClientSnapshot] = {}
        known = {
            cid: frozenset({t.hash for t in cs.torrents})
            if cid in accepted
            else client_lists.known_hashes(db, cid, self.clock())
            for cid, cs in current.items()
        }
        failed: set[int] = set()

        def give_up(cs: c.ClientSnapshot, exc: Exception) -> None:
            failed.add(cs.client_id)
            code = None
            if isinstance(exc, ListNotTrustedError):
                code = exc.reason.value
                row = db.get(models.DownloadClient, cs.client_id)
                if row is not None:
                    client_lists.hold(db, row, exc, self.clock(), run_id)
            elif not isinstance(exc, IntegrationError):
                log.exception("client %s: listing before acting failed", cs.client_id)
            self._client_failed(db, failures, cs, f"before acting: {safe_error(exc)}", code)

        def hashes(cs: c.ClientSnapshot) -> frozenset[str]:
            return frozenset(t.hash for t in cs.torrents)

        for _ in range(client_lists.SETTLE_LISTS - 1):
            pending = [cs for cid, cs in current.items() if cid not in settled and cid not in failed]
            if not pending:
                break
            wait = 0.0
            for cs in pending:
                need = client_lists.SETTLE_MISSING_S if known[cs.client_id] - hashes(cs) else client_lists.SETTLE_S
                wait = max(wait, need - max(0.0, (self.clock() - cs.fetched_at).total_seconds()))
            if wait > 0:
                db.commit()
                self.sleep(wait)
            for cs in pending:
                try:
                    torrents = self._list(adapters[cs.client_id], trackers)
                    client_lists.judge(known[cs.client_id], {t.hash for t in torrents})
                except Exception as exc:  # noqa: BLE001
                    give_up(cs, exc)
                    continue
                fresh = _carry_over(dataclasses.replace(cs, fetched_at=self.clock(), torrents=tuple(torrents)), cs)
                current[cs.client_id] = fresh
                carried |= {(t.client_id, t.hash) for t in torrents if t.tracker_status is None}
                if hashes(fresh) == hashes(cs):
                    settled[cs.client_id] = fresh
        for cid, cs in current.items():
            if cid not in settled and cid not in failed:
                n, k = len(cs.torrents), known[cid]
                give_up(
                    cs,
                    ListNotTrustedError(
                        ClientListHoldReason.UNSTABLE,
                        "the client's torrent list kept changing (is it still starting?); nothing is done until it "
                        "stays the same",
                        known=len(k),
                        listed=n,
                        missing=len(k - hashes(cs)),
                    ),
                )
        db.commit()
        snapshot = dataclasses.replace(
            snapshot, clients=tuple(current[cs.client_id] for cs in snapshot.clients), failures=tuple(failures)
        )
        return snapshot, carried

    def _ask_prowlarr(
        self,
        db: Session,
        run_id: int,
        snapshot: c.ScanSnapshot,
        decisions: list[CandidateDecision],
        observations: list[TrackerObservation],
        now: datetime,
    ) -> listings.Outcome:
        """SPEC 5.9 P1, P3: after the removals. Whatever happens here, the run is done and stays as it is."""
        eng, work, out = self.engine, listings.Work(), listings.Outcome()
        try:
            sick = {h.host for h in eng.tracker_health(observations, snapshot) if h.healthy is not True}
            held = unregistered.on_hosts(snapshot, sick) if sick else set()
            # share and burst holds do not stop the search: "still listed" is what tells an outage from a deletion
            sticky = [x.value for x in lifecycle.STICKY]
            rows = select(models.Candidate.client_id, models.Candidate.hash).where(models.Candidate.status.in_(sticky))
            skip = {(cid, h) for cid, h in db.execute(rows)}  # with what this run removed
            work = listings.prepare(db, eng, snapshot, decisions, observations, held, skip, now)
            if not work:
                return out
            row = listings.get(db)
            assert row is not None
            cfg = listings.config(row)
            db.commit()  # nothing stays open while Prowlarr is asked
            if work.due:
                self.integrations.check_target(cfg.url)
                if self.integrations.make_prowlarr_client is None:
                    raise NotImplementedError("Prowlarr client")
                client = self.integrations.make_prowlarr_client(cfg)
                try:
                    out = listings.ask(client, eng, work, now)
                finally:
                    _close(client)
            else:
                out = listings.Outcome(rows=list(work.rows))
        except Exception as exc:  # noqa: BLE001 - never a reason to stop the run
            db.rollback()
            if not isinstance(exc, IntegrationError | UrlError):
                log.exception("asking Prowlarr failed")
            out = listings.Outcome(error=safe_error(exc))
        lost = listings.store(db, work, out, run_id, now)
        db.commit()
        for host, indexer, why in lost:
            events.emit(
                EventName.TRACKER_NOT_CHECKABLE,
                LogLevel.WARNING,
                f"{host}: {why}",
                run_id=run_id,
                tracker_host=host,
                indexer_name=indexer,
                cause="control_failed",
            )
        for r in out.rows:
            if not r.control:
                events.emit(
                    EventName.LISTING_CHECK,
                    LogLevel.DEBUG,
                    f"Prowlarr check: {r.verdict}" + (f" ({r.cause})" if r.cause else ""),
                    run_id=run_id,
                    verdict=r.verdict,
                    cause=r.cause,
                    indexer_name=r.indexer_name or None,
                    client_id=r.client_id,
                    torrent_hash=r.hash,
                )
        if out.error is not None:
            events.emit(
                EventName.PROWLARR_FAILED,
                LogLevel.WARNING,
                "Prowlarr could not be asked; unregistered torrents are handled without it",
                run_id=run_id,
                detail=f"Prowlarr could not be asked: {out.error}",
            )
        return out

    @staticmethod
    def _note_listing(
        db: Session,
        cand: models.Candidate,
        d: CandidateDecision,
        run_id: int,
        client_names: Mapping[int, str],
        checks: tuple[ListingCheck, ...],
        now: datetime,
        early: bool,
    ) -> int:
        """SPEC 5.9 P6, 5.10 A2: what the owner sees and one Activity entry per change. Before ``cand.reasons`` is
        replaced. Returns 1 when automatic mode would remove it."""
        code = c.ReasonCode.UNREGISTERED_STILL_LISTED
        was = any(r.get("code") == code.value for r in cand.reasons or ())
        now_listed = any(r.code is code for r in d.reasons)
        common = {
            "actor": "system",
            "result": "ok",
            "run_id": run_id,
            "client_id": cand.client_id,
            "client_name": client_names.get(cand.client_id),
            "hash": cand.hash,
            "torrent_name": d.assessment.name,
            "commit": False,
        }
        if was != now_listed:
            text = (
                "the tracker says it is gone, but its site still lists it" if now_listed else "no longer contradicted"
            )
            audit(
                db,
                event="listing_contradiction",
                message=f"{d.assessment.name}: {text}",
                details={"tracker_host": d.assessment.unregistered.host if d.assessment.unregistered else None}
                | {"listed": now_listed},
                log_fields={"candidate": cand},
                **common,
            )
        auto = d.auto_removal
        if auto is None:
            cand.auto_removal = None
            return 0
        if early and auto.ready:  # it is not even offered before the next full scan
            why = Reason(c.ReasonCode.AWAITS_FULL_SCAN, "The next full scan decides")
            auto = dataclasses.replace(auto, ready=False, reasons=(why,))
        before = cand.auto_removal or {}
        since = before.get("since") if auto.ready and before.get("ready") else None
        if auto.ready and since is None:
            since = now.isoformat()
            would_remove.record(db, d, checks, client_names.get(cand.client_id, ""), now)
            audit(
                db,
                event="would_remove",
                message=f"{d.assessment.name}: automatic mode would remove it and keep its files (show only)",
                details={"confirmed_at": [x.isoformat() for x in auto.confirmed_at]},
                log_fields={"candidate": cand},
                **common,
            )
        cand.auto_removal = {
            "ready": auto.ready,
            "reasons": _reason_dicts(auto.reasons),
            "confirmed_at": [x.isoformat() for x in auto.confirmed_at],
            "since": since,
        }
        return int(auto.ready)

    def _plan_forced(
        self,
        req: models.ForceRequest,
        decided: list[CandidateDecision],
        existing: Mapping[TorrentKey, CandidateStatus],
        blocked: dict[int, str],
        ordinary: ActionPlan,
        objections: list[tuple[str, str]],
    ) -> ActionPlan:
        """SPEC 6.8 W6. Returns the forced plan, or an empty one with the reasons in ``objections``. ``deferred`` stays
        the ordinary one: it only explains the other candidates."""
        objections.clear()
        names = {force.Facts.from_json(o["facts"]).key: o["facts"]["name"] for o in req.orders}
        objections += [
            (names[k], "you skipped or excluded it in the meantime")
            for k in names
            if existing.get(k) in (CandidateStatus.SKIPPED, CandidateStatus.EXCLUDED)
        ]
        if self._mode_now is c.Mode.REPORT:
            objections.append(("", force.REPORT_MODE.rstrip(".")))
        objections += force.changed(req, decided)
        known = {n for n, _ in objections}
        out = self.engine.plan_forced(decided, force.orders(req))
        objections += [
            (names.get(r.key, r.key[1]), r.reasons[0].message.rstrip("."))
            for r in out.refused
            if names.get(r.key) not in known
        ]
        objections += [(a.name, blocked[a.key[0]]) for a in out.plan.actions if a.delete_data and a.key[0] in blocked]
        return ActionPlan(() if objections else out.plan.actions, ordinary.deferred)

    def _finish_force(
        self,
        db: Session,
        run: models.Run,
        req: models.ForceRequest,
        results: list[ActionResult],
        objections: list[tuple[str, str]],
        failures: tuple[c.SourceFailure, ...],
        stats: RunStats,
    ) -> None:
        """SPEC 6.8 W6, W8: outcome, new preview after a refusal, audit entry. The caller commits."""
        now = self.clock()
        by_key = {(o["facts"]["client_id"], o["facts"]["hash"]): o for o in req.orders}
        if results:
            req.status = ForceStatus.DONE.value
            req.results = [
                {
                    "candidate_id": by_key[r.planned.key]["candidate_id"],
                    "name": r.planned.name,
                    "result": r.status.value,
                    "error": r.error,
                    "bytes_freed": r.bytes_freed,
                }
                for r in results
            ]
            ok = sum(r.status is c.ActionStatus.OK for r in results)
            stats.forced = ok
            req.message = f"{ok} of {len(req.orders)} torrent(s) removed."
            bad = sum(r.status is c.ActionStatus.FAILED for r in results)
            if bad:
                req.message += f" {bad} failed; see the results."
        else:
            req.status = ForceStatus.REFUSED.value
            if failures:
                names = ", ".join(f.name for f in failures)
                req.message = f"Nothing was removed: {names} could not be read, so nothing is certain. Try again later."
            else:
                torrent, why = objections[0] if objections else ("", "there is nothing left to remove")
                more = f" ({len(objections) - 1} more)" if len(objections) > 1 else ""
                what = f"{torrent}: {why}" if torrent else why
                req.message = f"Nothing was removed. {what}{more}."
                db.flush()
                items = [ForceItemIn(**i) for i in req.items]
                mode = c.Mode(get_settings(db)["mode"])
                req.next_id = force.store(db, force.build(db, items, mode), items, now).id
        audit(
            db,
            actor=req.requested_by or "system",
            event="force",
            result="ok" if results else "failed",
            run_id=run.id,
            message=f"forced removal of {len(req.orders)} torrent(s): {req.message}",
            details={
                "force_id": req.id,
                "items": [
                    {
                        "hash": o["facts"]["hash"],
                        "name": o["facts"]["name"],
                        "overridden": [u[0] for u in o["facts"]["unmet"]],
                        "numbers": [
                            summary.unmet(UnmetRule(c.ReasonCode(u[0]), UnmetUnit(u[1]) if u[1] else None, u[2], u[3]))
                            for u in o["facts"]["unmet"]
                        ],
                    }
                    for o in req.orders
                ],
            },
            commit=False,
        )

    def _finish_daily(
        self,
        db: Session,
        run: models.Run,
        results: list[ActionResult],
        stats: RunStats,
        failures: tuple[c.SourceFailure, ...],
        approved: int,
    ) -> None:
        """SPEC 6.7 V3: the outcome of the check, for the owner and for the next attempt. The caller commits."""
        now = self.clock()
        job = daily.job(db, now)
        due_at, attempt = job.pending_due_at, job.attempts
        if failures:
            names = ", ".join(f.name for f in failures)
            again = "tries again in 30 minutes" if attempt < daily.MAX_ATTEMPTS else "tries again the next day"
            text = f"Nothing was removed: {names} could not be read. ArrJanitor {again}."
        else:
            left = daily.outstanding(db)
            text = f"{stats.removed_in_advance} removed, {left} approved in advance are left."
            if stats.approvals_withdrawn:
                text = f"{text[:-1]}, {stats.approvals_withdrawn} approval(s) withdrawn."
            bad = sum(r.status is c.ActionStatus.FAILED for r in results)
            if bad:
                text += f" {bad} failed; see Activity."
        daily.finished(db, not failures, text, now)
        if not approved and not failures:
            return  # an ordinary full scan: run_finished says the rest
        audit(
            db,
            actor="system",
            event="daily_check",
            result="failed" if failures else "ok",
            run_id=run.id,
            message=f"daily check: {text}",
            details={
                "due_at": due_at.isoformat() if due_at else None,
                "attempt": attempt,
                "approved": approved,
                "removed": stats.removed_in_advance,
                "withdrawn": stats.approvals_withdrawn,
            },
            commit=False,
        )

    @staticmethod
    def _still_wanted(
        db: Session,
        plan: ActionPlan,
        seen: Mapping[TorrentKey, CandidateStatus],
        settings: dict[str, Any],
        advanced: set[TorrentKey],
    ) -> ActionPlan:
        """The owner may have decided while the run waited for the clients. Drop every action whose candidate changed
        since the run read it (skipped, excluded, approval taken back), with its data group; drop all of them when a
        setting that decides about removals changed. The next run plans again."""
        db.commit()
        db.expire_all()
        now = get_settings(db)
        if any(now.get(k) != settings.get(k) for k in _DECIDING_SETTINGS):
            changed = {a.key for a in plan.actions}
        else:
            rows = {(x.client_id, x.hash): x for x in db.scalars(select(models.Candidate))}
            status = {k: x.status for k, x in rows.items()}
            taken_back = {k for k in advanced if k in rows and rows[k].advance_approval is None}
            if not now["daily_check_enabled"]:
                taken_back = set(advanced)
            changed = {
                a.key
                for a in plan.actions
                if (a.key in seen and status.get(a.key) != seen[a.key].value) or a.key in taken_back
            }
        if not changed:
            return plan
        groups = {a.group for a in plan.actions if a.key in changed and a.group is not None}
        keep = tuple(a for a in plan.actions if a.key not in changed and (a.group is None or a.group not in groups))
        log.info(
            "%d planned action(s) dropped: decided or configured differently during the run",
            len(plan.actions) - len(keep),
        )
        return ActionPlan(keep, plan.deferred)

    def _confirm(
        self, adapter: DownloadClientAdapter, before: frozenset[str], removed: set[str]
    ) -> dict[str, bool | None]:
        """SPEC 7 step 6: True = no longer listed, False = still listed, None = the client cannot tell now."""
        listed: set[str] | None = None
        for i in range(client_lists.CONFIRM_TRIES):
            if i and client_lists.CONFIRM_PAUSE_S:
                self.sleep(client_lists.CONFIRM_PAUSE_S)
            try:
                listed = {t.hash for t in adapter.list_torrents()}
                client_lists.judge(before - removed, listed)  # an empty or broken list confirms nothing
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, IntegrationError | ListNotTrustedError):
                    log.exception("listing after a removal failed")
                listed = None
                continue
            if not removed & listed:
                break
        return {h: None if listed is None else h not in listed for h in removed}

    def _execute(
        self, plan: ActionPlan, snapshot: c.ScanSnapshot, adapters: dict[int, DownloadClientAdapter]
    ) -> tuple[list[ActionResult], dict[TorrentKey, bool | None]]:
        """Real execution with confirmed removals. Returns the results and, per removal, whether it was confirmed."""
        before = {cs.client_id: frozenset(t.hash for t in cs.torrents) for cs in snapshot.clients}
        gone: dict[int, set[str]] = {cid: set() for cid in adapters}
        confirmed: dict[TorrentKey, bool | None] = {}

        def confirmer(cid: int) -> Callable[[str], bool | None]:
            def confirm(h: str) -> bool | None:
                gone[cid].add(h)
                ok = self._confirm(adapters[cid], before.get(cid, frozenset()), gone[cid])[h]
                confirmed[(cid, h)] = ok
                return ok

            return confirm

        live = {}
        for cid, adapter in adapters.items():
            grouped = {a.key[1] for a in plan.actions if a.key[0] == cid and a.group is not None}
            live[cid] = _ConfirmingAdapter(adapter, grouped, confirmer(cid)) if grouped else adapter
        results = list(self.engine.execute(plan, live, dry_run=False, clock=self.clock))
        todo: dict[int, set[str]] = {}
        for r in results:
            if r.status is c.ActionStatus.OK and r.planned.action in _REMOVALS and r.planned.key not in confirmed:
                todo.setdefault(r.planned.key[0], set()).add(r.planned.key[1])
        for cid, removed in todo.items():
            checked = self._confirm(adapters[cid], before.get(cid, frozenset()), removed | gone[cid])
            confirmed.update({(cid, h): checked[h] for h in removed})
        out = []
        for r in results:
            ok = confirmed.get(r.planned.key, True)
            if r.status is c.ActionStatus.OK and ok is False:
                r = dataclasses.replace(r, status=c.ActionStatus.FAILED, bytes_freed=0, error=STILL_LISTED)
            elif r.status is c.ActionStatus.OK and ok is None:
                r = dataclasses.replace(r, bytes_freed=0, error="removed; not confirmed yet, the client did not answer")
            out.append(r)
        return out, confirmed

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
        with self.searching:  # a pair test that started before this run: at most a minute
            pass
        with self.factory() as db:
            run = db.get(models.Run, run_id)
            assert run is not None
            settings = get_settings(db)
            mode = self._mode_now = c.Mode(run.mode)
            track = settings.get("clean_unregistered") is True  # SPEC 5.7
            daily_run = run.trigger == RunTrigger.DAILY_CHECK.value  # SPEC 6.7, 7.1 S3
            is_daily = daily_run and settings["daily_check_enabled"] is True  # carries out approvals in advance
            recheck = run.trigger == RunTrigger.RECHECK.value  # SPEC 7.1: looks, never acts
            observe = False  # a recheck without what a full scan read: candidates keep their state
            req = None  # SPEC 6.8
            if run.trigger == RunTrigger.FORCE.value:
                req = db.scalar(select(models.ForceRequest).where(models.ForceRequest.run_id == run_id))
                assert req is not None
                if FORCED_REMOVAL not in getattr(eng, "CAPABILITIES", frozenset()):
                    raise EngineCapabilityError("the engine does not implement forced removals")
            if track and UNREGISTERED_CHECK not in getattr(eng, "CAPABILITIES", frozenset()):
                raise EngineCapabilityError("the engine does not implement the unregistered-torrent check yet")
            rare_on = settings.get("protect_rare") or db.scalar(
                select(func.count()).where(models.Rule.enabled.is_(True), models.Rule.rare_max_seeders > 0)
            )
            if rare_on and RARE_CHECK not in getattr(eng, "CAPABILITIES", frozenset()):
                raise EngineCapabilityError("the engine does not implement the protection of rare torrents")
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
                snapshot, adapters, client_names, accepted = self._read_sources(db, run_id, track, clients_only=recheck)
                now = self.clock()
                listed = {(t.client_id, t.hash) for cs in snapshot.clients for t in cs.torrents}
                if recheck:
                    snapshot, incomplete = _known_only(db, snapshot)
                    library = self._library
                    if library is not None and library.usable(now, _sources_key(db)):
                        snapshot = dataclasses.replace(snapshot, arr=library.arr, media_servers=library.media_servers)
                    else:
                        observe = True
                else:
                    snapshot, incomplete = self._attach_files(db, snapshot, adapters, now, settings)
                read = Library(snapshot.arr, snapshot.media_servers, now, _sources_key(db))
                pol = configs.policy(db, settings)
                snapshot = dataclasses.replace(snapshot, unread_clients=_unread_clients(db, snapshot, now))
                if pol.clean_cross_seeds:  # SPEC 5.6; off = snapshot.cross_seeds stays None (rc.1 behaviour)
                    snapshot = dataclasses.replace(
                        snapshot,
                        cross_seeds=c.CrossSeedInput(
                            file_lists_complete=not incomplete, absent_parents=_absent_parents(db, snapshot)
                        ),
                    )
                snapshot = dataclasses.replace(snapshot, vanished=client_lists.vanished(db, snapshot, accepted, now))
                present = {(t.client_id, t.hash) for cs in snapshot.clients for t in cs.torrents}
                existing: dict[TorrentKey, CandidateStatus] = {}
                approved_as: dict[TorrentKey, tuple[str | None, bool, str]] = {}  # what the owner approved
                shown_rare: set[TorrentKey] = set()  # of them the ones that were shown as rare (6.9 R4)
                choices: dict[TorrentKey, bool] = {}
                done_as: dict[TorrentKey, str | None] = {}  # action a finished candidate ended with
                reappeared: dict[TorrentKey, datetime] = {}
                revived: set[TorrentKey] = set()  # SPEC 6.6: listed again after gone / a confirmed removal
                advanced: dict[TorrentKey, tuple[dict[str, Any], str]] = {}  # approved in advance: (approval, kind)
                for x in db.scalars(select(models.Candidate)):
                    key = (x.client_id, x.hash)
                    status = CandidateStatus(x.status)
                    if key in present and lifecycle.reappears(status, x.planned_action, x.absent_since is not None):
                        revived.add(key)
                        reappeared[key] = now
                        continue  # evaluated like a torrent never seen before: no status, no approval
                    if x.reappeared_at is not None:
                        reappeared[key] = x.reappeared_at
                    existing[key] = status
                    if status is CandidateStatus.DONE:
                        done_as[key] = x.planned_action
                    if x.advance_approval is not None and status in (CandidateStatus.WAITING, CandidateStatus.APPROVED):
                        advanced[key] = (x.advance_approval, x.kind)
                        if x.owner_delete_data is not None:
                            choices[key] = x.owner_delete_data
                    elif status is CandidateStatus.APPROVED:
                        approved_as[key] = (x.planned_action, bool(x.delete_data), x.kind)
                        if x.rare:
                            shown_rare.add(key)
                        if x.owner_delete_data is not None:
                            choices[key] = x.owner_delete_data
                snapshot = dataclasses.replace(snapshot, reappeared=reappeared)
                if req is not None:
                    choices |= force.choices(req)
                watches: dict[TorrentKey, unregistered.Watch] = {}
                observations: list[TrackerObservation] = []
                marks = unregistered.marks(db) if track else ()
                prowlarr = listings.get(db) if track else None
                use_prowlarr = (
                    prowlarr is not None
                    and prowlarr.enabled
                    and LISTING_CHECK in getattr(eng, "CAPABILITIES", frozenset())
                )
                checks: dict[TorrentKey, tuple[ListingCheck, ...]] = {}

                def tracker_input(w: dict[TorrentKey, unregistered.Watch]) -> c.UnregisteredInput:
                    return unregistered.engine_input(w, marks, settings, choices, checks)

                def next_watches(snap: c.ScanSnapshot, seen: list[TrackerObservation]) -> dict:
                    """SPEC 5.7 U4. The trackers are judged with the streaks as they were before this scan: they tell
                    old news from new."""
                    snap = dataclasses.replace(snap, unregistered=tracker_input(old))
                    sick = {h.host for h in eng.tracker_health(seen, snap) if h.healthy is False}
                    again = unregistered.came_back(
                        old,
                        eng.tracker_holds(snap, now),
                        snap.unregistered.hold_days if snap.unregistered else None,
                        now,
                    )
                    return unregistered.advance(
                        old,
                        seen,
                        read_before,
                        now,
                        unregistered.on_hosts(snap, sick) if sick else frozenset(),
                        again,
                        min_scans=int(settings["unregistered_min_scans"]),
                        min_age=timedelta(hours=int(settings["unregistered_min_hours"])),
                    )

                if track:
                    old = unregistered.load(db)
                    snapshot = self._read_trackers(
                        db, snapshot, adapters, settings, {k for k, w in old.items() if w.scans}
                    )
                    observations = list(eng.classify_trackers(snapshot, marks))
                    read_before = {
                        (cid, h)
                        for cid, h in db.execute(
                            select(models.Torrent.client_id, models.Torrent.hash).where(
                                models.Torrent.trackers_read_at.is_not(None)
                            )
                        )
                    }
                    watches = next_watches(snapshot, observations)
                    if use_prowlarr:
                        checks = listings.evidence(db, {k: w.since for k, w in watches.items() if w.since is not None})
                    snapshot = dataclasses.replace(snapshot, unregistered=tracker_input(watches))
                became_rare: set[TorrentKey] = set()  # approvals that end because of 6.9 R4
                revoked: dict[TorrentKey, str | None] = {}  # key -> approved action that no longer covers it
                ended: set[TorrentKey] = set()  # approvals in advance that end in this run (6.7 V4)
                indexing: dict[int, str] = {}  # clients whose data deletes wait for file lists (4.4)
                objections: list[tuple[str, str]] = []  # why a forced removal is refused: (torrent, reason)
                plan_mode = c.Mode.AUTO if run.dry_run else mode

                def evaluate_all(snap: c.ScanSnapshot, incomplete: dict[int, tuple[int, int]]):  # noqa: ANN202
                    blocked = _blocked_deletes(snap, incomplete)
                    indexing.clear()
                    indexing.update(blocked)
                    ok = {s.client_id for s in snap.clients if not _failed_client(snap, s.client_id)}
                    assessed = list(eng.detect(snap, now))
                    try:
                        decided = list(
                            eng.evaluate(
                                [a for a in assessed if a.superseded or a.unregistered is not None], snap, pol, now
                            )
                        )
                    except ValueError as exc:  # Engine: invalid policy (SPEC 6.5 / deviation 7) -> run fails
                        raise PolicyError(f"invalid rules: {str(exc)[:300]}") from exc
                    approved = {k for k in approved_as if k[0] in ok}
                    # an approval covers the action the owner saw, or a less destructive one (SPEC 6.6)
                    revoked.clear()
                    became_rare.clear()
                    for d in decided:
                        k = d.assessment.key
                        if k not in approved:
                            continue
                        action, delete_data, kind = approved_as[k]
                        # an approval never carries over to the other kind (SPEC 6.6)
                        if kind != d.kind.value or not lifecycle.approval_covers(
                            action, delete_data, d.action.value if d.action else None, d.delete_data
                        ):
                            revoked[k] = action
                        elif d.rare and k not in shown_rare:
                            revoked[k] = action
                            became_rare.add(k)
                    approved -= revoked.keys()
                    ended.clear()
                    for d in decided:
                        k = d.assessment.key
                        if k in advanced and advance.end_cause(*advanced[k], d) is not None:
                            ended.add(k)
                    if is_daily:  # nowhere else (6.7 V2)
                        approved |= {k for k in advanced if k[0] in ok and k not in ended}
                    # skipped / excluded / done / gone are never planned again (until the user resets them)
                    plannable = [
                        d
                        for d in decided
                        if existing.get(d.assessment.key) not in lifecycle.STICKY
                        or lifecycle.reopens(existing[d.assessment.key], done_as.get(d.assessment.key), d.kind)
                    ]
                    planned = eng.plan(
                        plannable, mode=plan_mode, approved=approved, max_actions=pol.max_actions_per_run
                    )
                    planned = _defer_blocked(planned, blocked, decided)
                    if req is not None:  # SPEC 6.8 W6: the confirmed torrents and nothing else, or nothing at all
                        planned = self._plan_forced(req, decided, existing, blocked, planned, objections)
                    return ok, assessed, decided, planned

                ok_clients, assessments, decisions, plan = evaluate_all(snapshot, incomplete)
                if recheck:
                    plan = ActionPlan((), plan.deferred)
                results: list[ActionResult] = []
                confirmed: dict[TorrentKey, bool | None] = {}
                if plan.actions and not run.dry_run and not snapshot.failures:
                    # SPEC 7 "before acting": stable fresh lists, fresh file lists, fresh tracker states; decide again
                    snapshot, carried = self._relist(db, run_id, snapshot, adapters, accepted, track)
                    snapshot, incomplete = self._attach_files(db, snapshot, adapters, now, settings)
                    snapshot = dataclasses.replace(
                        snapshot, vanished=client_lists.vanished(db, snapshot, accepted, now)
                    )
                    if snapshot.cross_seeds is not None:
                        snapshot = dataclasses.replace(
                            snapshot,
                            cross_seeds=c.CrossSeedInput(
                                file_lists_complete=not incomplete, absent_parents=_absent_parents(db, snapshot)
                            ),
                        )
                    ok_clients, assessments, decisions, plan = evaluate_all(snapshot, incomplete)
                    verified: set[TorrentKey] = set()
                    reread: set[TorrentKey] = set()  # tracker states read again
                    while (new := {a.key for a in plan.actions} - verified) and not snapshot.failures:
                        # a torrent that moves into the plan (another one dropped out of the cap) is verified as well
                        verified |= new
                        snapshot = self._verify_before_acting(db, snapshot, adapters, plan, decisions, settings)
                        again = {
                            d.assessment.key
                            for d in decisions
                            if d.kind is c.CandidateKind.UNREGISTERED and d.assessment.key in verified
                        }
                        if again:
                            # a removal needs the health of its trackers as it is now, not as the scan saw it
                            hosts = {
                                x
                                for cs in snapshot.clients
                                for t in cs.torrents
                                if (t.client_id, t.hash) in again
                                for x in unregistered.hosts_of(t)
                            }
                            wanted = (again | (carried & unregistered.on_hosts(snapshot, hosts))) - reread
                            reread |= wanted
                            snapshot = self._read_trackers(db, snapshot, adapters, settings, again, only=wanted)
                        ok_clients, assessments, decisions, plan = evaluate_all(snapshot, incomplete)
                failures = snapshot.failures
                live = {k: a for k, a in adapters.items() if k in ok_clients}
                if plan.actions and run.dry_run:
                    results = list(eng.execute(plan, live, dry_run=True, clock=self.clock))
                elif plan.actions and not failures:
                    before = plan
                    plan = self._still_wanted(db, plan, existing, settings, set(advanced))
                    if req is not None and plan is not before:
                        plan = ActionPlan((), plan.deferred)
                        objections.append(("", "you changed a candidate or a setting while the scan was running"))
                    db.commit()  # as above: removals are confirmed with pauses
                    results, confirmed = self._execute(plan, snapshot, live)
                holds, health = [], []
                if track and not failures:  # what is stored and shown is the last word of this run
                    observations = list(eng.classify_trackers(snapshot, marks))
                    health = list(eng.tracker_health(observations, snapshot))
                    watches = next_watches(snapshot, observations)
                    snapshot = dataclasses.replace(snapshot, unregistered=tracker_input(watches))
                    holds = list(eng.tracker_holds(snapshot, now))
                    given = snapshot.unregistered
                    watches = unregistered.mark_held(watches, holds, given.hold_days if given else None, now)
            finally:
                for adapter in adapters.values():
                    _close(adapter)

            db.commit()
            db.expire_all()  # the owner may have decided meanwhile: never write back what was read before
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
                partial=bool(failures) or observe,
                recheck=recheck,
                listed=listed,
                revoked=revoked,
                became_rare=became_rare,
                is_daily=is_daily,
                forced=req,
                indexing=indexing,
                quiet={o.key for o in observations if _quiet(o)},
                revived=revived,
                accepted=accepted,
                confirmed=confirmed,
                now=now,
            )
            stats.tracker_holds = [
                TrackerHoldOut(
                    tracker_host=h.host,
                    kind=h.kind,
                    unregistered=h.unregistered,
                    total=h.total,
                    held=len(h.keys),
                    since=h.since,
                    until=h.until,
                    can_release=h.kind != "unhealthy",
                )
                for h in holds
            ]
            if track and not failures:
                unregistered.store_hosts(db, health, holds, now, run_id)
            self._persist_trackers(
                db,
                snapshot,
                observations,
                watches,
                {cs.client_id for cs in snapshot.clients},
                now,
                track,
                bool(failures),
            )
            stats.actions_planned = len(plan.actions)
            if not failures and not recheck and not run.dry_run:
                self._library = read
            if not failures:
                would_remove.follow(
                    db,
                    run_id,
                    ok_clients,
                    listed if recheck else {(t.client_id, t.hash) for cs in snapshot.clients for t in cs.torrents},
                    {o.key: o for o in observations},
                    {
                        d.assessment.key
                        for d in decisions
                        if any(r.code is c.ReasonCode.UNREGISTERED_STILL_LISTED for r in d.reasons)
                    },
                    now,
                )
            if req is not None:
                self._finish_force(db, run, req, results, objections, failures, stats)
            if daily_run:
                self._finish_daily(db, run, results, stats, failures, len(advanced))
            run.stats = stats.model_dump(mode="json")
            run.failures = [
                {
                    "source_kind": f.source_kind,
                    "source_id": f.source_id,
                    "name": f.name,
                    "error": f.error,
                    "code": f.code,
                }
                for f in failures
            ]
            for f in failures:  # also those that failed right before a removal
                events.emit(
                    EventName.SOURCE_FAILED,
                    LogLevel.WARNING,
                    f"{f.name} could not be read, so nothing is removed in this run",
                    run_id=run_id,
                    source_kind=f.source_kind,
                    source_id=f.source_id,
                    source_name=f.name,
                    cause=f.code,
                    detail=f"{f.name}: {f.error}",
                )
            final = (RunStatus.PARTIAL if failures else RunStatus.SUCCEEDED).value
            run.finished_at = self.clock()
            msg = (
                f"run {run_id} {final}: {stats.superseded} superseded, {stats.eligible} eligible, "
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
                if stats.unregistered:
                    msg += f", {stats.unregistered} unregistered"
                if stats.removals_unconfirmed:
                    msg += f", {stats.removals_unconfirmed} removal(s) not confirmed yet"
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
            may_ask = use_prowlarr and run.trigger in _ASKS_PROWLARR and not run.dry_run and not failures
            if may_ask and snapshot.unregistered is not None:
                # SPEC 5.9 P3: last of all. A search takes minutes; before the removals it would make what was read from
                # the arrs and Plex that much older. What is found counts from the next run on.
                db.commit()  # everything above is final, also if the app stops now (recover() knows by finished_at)
                asked = self._ask_prowlarr(db, run_id, snapshot, decisions, observations, now)
                done = [r for r in asked.rows if not r.control]
                run.stats = {
                    **run.stats,
                    "listing_checks": sum(r.searches > 0 for r in done),
                    "listing_no_answer": sum(r.verdict == "no_answer" for r in done),
                    "prowlarr_error": asked.error,
                }
            run.status = final
            self._finish(db, run_id)

    def _finish(self, db: Session, run_id: int) -> None:
        """Commit the finished run and free the slot together: once GET /runs/{id} reads it finished, POST /runs is
        accepted (no 409 window)."""
        with self._lock:
            db.commit()
            if self._running_id == run_id:
                self._running_id = None

    # ------------------------------------------------------------------------------------ persist
    @staticmethod
    def _persist_trackers(
        db: Session,
        snapshot: c.ScanSnapshot,
        observations: list[TrackerObservation],
        watches: dict[TorrentKey, unregistered.Watch],
        read_clients: set[int],
        now: datetime,
        track: bool,
        partial: bool,
    ) -> None:
        """SPEC 5.7: streaks and shown states, only from evaluated runs; nothing at all while the setting is off."""
        if not track:
            unregistered.clear(db)
            return
        if partial:
            return
        unregistered.store(db, watches, read_clients)
        read = {(t.client_id, t.hash): t.tracker_status for cs in snapshot.clients for t in cs.torrents}
        for o in observations:
            row = db.get(models.Torrent, o.key)
            if row is None or o.overall is c.TrackerClass.NOT_OBSERVED:
                continue
            row.tracker_status = unregistered.status_json(o)
            if unregistered.informative(o, read.get(o.key)):
                row.trackers_read_at = now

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
        recheck: bool,
        listed: set[TorrentKey],
        revoked: Mapping[TorrentKey, str | None],
        became_rare: set[TorrentKey],
        is_daily: bool,
        forced: models.ForceRequest | None,
        indexing: Mapping[int, str],
        quiet: set[TorrentKey],
        revived: set[TorrentKey],
        accepted: set[int],
        confirmed: Mapping[TorrentKey, bool | None],
        now: datetime,
    ) -> RunStats:
        stats = RunStats()
        by_key = {a.key: a for a in assessments}
        dec_by_key = {d.assessment.key: d for d in decisions}
        res_by_key = {r.planned.key: r for r in results}
        removed = {k for k, ok in confirmed.items() if ok} | {
            r.planned.key for r in results if r.status is c.ActionStatus.GONE
        }
        known = {(t.client_id, t.hash) for s in snapshot.clients for t in s.torrents}
        present = (listed if recheck else known) - removed

        # --- torrent snapshot (only clients read successfully)
        kept_rows = 0
        for cs in snapshot.clients:
            existing = {
                t.hash: t for t in db.scalars(select(models.Torrent).where(models.Torrent.client_id == cs.client_id))
            }
            seen: set[str] = set()
            expected = client_lists.known_hashes(db, cs.client_id, now)
            for t in cs.torrents:
                if (t.client_id, t.hash) in removed:
                    continue  # confirmed gone: no row, so it is not missed in the next list either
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
                row.tracker_count = t.tracker_count
                row.seeders = t.seeders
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
                if recheck:
                    pass  # why it is kept or not is for a full scan to say
                elif partial and row.headline_reason:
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
                if h in seen:
                    continue
                if (cs.client_id, h) not in removed and h in expected and cs.client_id not in accepted:
                    client_lists.store_vanished(db, row, now)
                db.delete(row)
            client_lists.prune_vanished(db, cs.client_id, seen, now, cs.client_id in accepted)
            stats.torrents_seen += len(cs.torrents)
        if not partial and not recheck and snapshot.cross_seeds is not None:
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
                log_fields={"candidate": cands.get(key)},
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
            if recheck:  # it leaves the candidates as they are, so its numbers are those of the list
                active = [x.value for x in lifecycle.ACTIVE]
                for x in db.scalars(select(models.Candidate).where(models.Candidate.status.in_(active))):
                    stats.superseded += x.kind != c.CandidateKind.UNREGISTERED.value
                    stats.unregistered += x.kind == c.CandidateKind.UNREGISTERED.value
                    stats.bytes_reclaimable += x.reclaimable_bytes
                    stats.waiting += x.status == CandidateStatus.WAITING.value
                    stats.eligible += x.status != CandidateStatus.WAITING.value
                return stats
            for d in decisions:
                stats.superseded += d.kind is c.CandidateKind.SUPERSEDED
                stats.unregistered += d.kind is c.CandidateKind.UNREGISTERED
                stats.bytes_reclaimable += d.reclaimable_bytes
                stats.waiting += d.status is c.DecisionStatus.WAITING
                stats.eligible += d.status is c.DecisionStatus.ELIGIBLE
            stats.actions_dry_run = sum(1 for r in results if r.status is c.ActionStatus.DRY_RUN)
            return stats

        # --- candidates for superseded torrents
        replacing_titles = _replacing_titles(snapshot, [m for d in dec_by_key.values() for m in d.assessment.media])
        cands = {(x.client_id, x.hash): x for x in db.scalars(select(models.Candidate))}
        action_audits: dict[TorrentKey, dict[str, Any]] = {}  # written below in execution order

        def withdraw(cand: models.Candidate, approval: dict[str, Any], cause: ApprovalCause, to: str | None) -> None:
            """SPEC 6.7 V4: an approval in advance ends by itself, visibly."""
            cand.approval_revoked = advance.withdrawn(cause, now, approval.get("action"), to)
            cand.advance_approval = cand.owner_delete_data = cand.decided_by = cand.decided_at = None
            stats.approvals_withdrawn += 1
            audit(
                db,
                actor="system",
                event="approval_withdrawn",
                result="ok",
                run_id=run.id,
                client_id=cand.client_id,
                client_name=client_names.get(cand.client_id),
                hash=cand.hash,
                torrent_name=cand.name,
                size_bytes=cand.size_bytes,
                message=f"{cand.name}: {cand.approval_revoked['message']}",
                details={"cause": cause.value, "approved_by": approval.get("by"), "approved_at": approval.get("at")},
                log_fields={"candidate": cand},
                commit=False,
            )

        self._settle_removals(db, run, cands, present, ok_clients, client_names, now)
        came_back: dict[TorrentKey, str] = {}  # key -> status before it disappeared
        for key in revived:
            cand = cands.get(key)
            if cand is not None:
                came_back[key] = cand.status
                approval = cand.advance_approval
                lifecycle.revive(cand, now)
                if approval is not None:
                    withdraw(cand, approval, ApprovalCause.RETURNED, None)
        approved_action: dict[TorrentKey, str | None] = {}  # what the candidate showed before this run
        gone_torrents = {(v.torrent.client_id, v.torrent.hash): v for v in snapshot.vanished}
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
            unreg = d.kind is c.CandidateKind.UNREGISTERED
            since = a.superseded_at if not unreg else (a.unregistered.since if a.unregistered else None)
            res = res_by_key.get(key)
            real = res if res is not None and res.status is not c.ActionStatus.DRY_RUN else None
            cand = cands.get(key)
            if recheck and cand is None:
                continue  # a streak may begin here, a candidate only in a full scan
            stats.superseded += not unreg
            stats.unregistered += unreg
            stats.bytes_reclaimable += d.reclaimable_bytes
            prev = CandidateStatus(cand.status) if cand and key not in came_back else None
            if real is not None and prev in lifecycle.STICKY:
                prev = None  # decided while the action was already running: what happened counts
            approval = cand.advance_approval if cand is not None and key not in came_back else None  # SPEC 6.7
            if approval is not None and real is None:
                cause = advance.end_cause(approval, cand.kind, d)
                if cause is not None:
                    withdraw(cand, approval, cause, d.action.value if d.action else None)
                    approval = None
                    prev = CandidateStatus.PENDING_APPROVAL if prev is CandidateStatus.APPROVED else prev
            ordinary = prev is CandidateStatus.APPROVED and approval is None  # an approval for now, as before rc.6
            if cand is not None and lifecycle.reopens(prev, cand.planned_action, d.kind):
                came_back[key] = cand.status
                cand.decided_by = cand.decided_at = cand.executed_at = cand.result_message = None
                prev = None
            new = lifecycle.next_status(
                CandidateStatus.APPROVED if approval is not None else prev,
                d.status,
                mode,
                real.status if real else None,
                needs_approval=d.requires_approval,
            )
            # SPEC 7.1 S2: only a full scan offers an unregistered torrent
            early = (
                recheck
                and unreg
                and d.status is c.DecisionStatus.ELIGIBLE
                and prev in (CandidateStatus.WAITING, CandidateStatus.NOT_SUPERSEDED, CandidateStatus.KEPT)
            )
            if early:
                new = CandidateStatus.WAITING
            stats.waiting += early or d.status is c.DecisionStatus.WAITING
            stats.eligible += d.status is c.DecisionStatus.ELIGIBLE and not early
            escalated = key in revoked and ordinary and new is CandidateStatus.APPROVED
            if escalated:  # approval no longer covers the action: ask again
                new = CandidateStatus.PENDING_APPROVAL
            if cand is None:
                cand = models.Candidate(client_id=key[0], hash=key[1], first_seen_run_id=run.id, status=new.value)
                db.add(cand)
                cands[key] = cand
            reasons = _reason_dicts(d.reasons)
            if early:
                text = "The waiting time is over; the next full scan decides whether it can be removed"
                reasons = [r for r in reasons if r["code"] != c.ReasonCode.ELIGIBLE.value]
                reasons.insert(0, {"code": c.ReasonCode.AWAITS_FULL_SCAN.value, "message": text})
            elif key in deferred and new not in lifecycle.STICKY:
                why = deferred[key]
                if approval is not None and why.code is c.ReasonCode.NOT_APPROVED:
                    text = "Approved in advance and ready: the daily check removes it"
                    why = Reason(c.ReasonCode.AWAITS_DAILY_CHECK, text)
                elif approval is not None and is_daily and why.code is c.ReasonCode.CAP_REACHED:
                    text = "The limit per run was reached; the daily check takes it on one of the next days"
                    why = Reason(c.ReasonCode.CAP_REACHED, text)
                reasons.append({"code": str(why.code), "message": why.message})
            elif approval is not None and new is CandidateStatus.APPROVED:  # a dry run plans without approvals
                text = "Approved in advance and ready: the daily check removes it"
                reasons.append({"code": c.ReasonCode.AWAITS_DAILY_CHECK.value, "message": text})
            if approval is not None and (real is not None or new not in _KEEPS_ADVANCE):
                stats.removed_in_advance += is_daily and real is not None and real.status is c.ActionStatus.OK
                cand.advance_approval = None  # carried out, or automatic mode needs no approval for it any more
            cand.name, cand.size_bytes, cand.reclaimable_bytes = a.name, a.size_bytes, d.reclaimable_bytes
            cand.decision = (c.DecisionStatus.WAITING if early else d.status).value
            cand.superseded_at = since or now
            other_kind = cand.kind is not None and cand.kind != d.kind.value
            if other_kind and prev not in lifecycle.STICKY:
                cand.owner_delete_data = None
            cand.kind = d.kind.value
            cand.requires_approval = d.requires_approval
            cand.unaccounted_files = a.unaccounted_files
            cand.unmet = [
                {
                    "code": u.code.value,
                    "unit": u.unit.value if u.unit else None,
                    "have": u.have,
                    "need": u.need,
                    "until": u.until.isoformat() if u.until else None,
                }
                for u in d.unmet
            ]
            cand.force_blockers = _reason_dicts(d.force_blockers)
            cand.hit_and_run = d.hit_and_run
            cand.seeders, cand.rare = d.seeders, d.rare
            found = snapshot.unregistered.listings.get(key, ()) if snapshot.unregistered is not None else ()
            stats.would_remove += self._note_listing(db, cand, d, run.id, client_names, found, now, early)
            if key[0] in indexing:  # stops only a removal with data, so force.build looks at that
                why = Reason(c.ReasonCode.FILE_LISTS_INCOMPLETE, indexing[key[0]])
                cand.force_blockers = [*cand.force_blockers, *_reason_dicts((why,))]
            cand.unregistered = _unregistered_json(d, snapshot.unregistered)
            cand.shares_data_with_vanished = [
                {
                    "client_id": k[0],
                    "hash": k[1],
                    "name": gone_torrents[k].torrent.name,
                    "last_seen_at": gone_torrents[k].last_seen_at.isoformat(),
                    "hold_until": gone_torrents[k].hold_until.isoformat(),
                }
                for k in map(tuple, d.shares_data_with_vanished)
                if k in gone_torrents
            ]
            cand.eligible_at = d.eligible_at
            cand.rule_id, cand.rule_name, cand.tracker_host = d.rule_id, d.rule_name, d.tracker_host
            approved_action[key] = cand.planned_action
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
            withdrawn = None  # why an approval ends without a more destructive action
            if d.status is c.DecisionStatus.WAITING:
                if cand.shares_data_with_vanished:
                    withdrawn = "vanished_sharer"
                elif unreg and any(r.code is c.ReasonCode.UNREGISTERED_STILL_LISTED for r in d.reasons):
                    withdrawn = ApprovalCause.STILL_LISTED.value
                elif unreg and {r.code for r in d.reasons} & _TRACKER_HOLD_CODES:
                    withdrawn = "tracker_hold"
            if withdrawn and ordinary:
                cand.approval_revoked = {
                    "at": now.isoformat(),
                    "from_action": approved_action.get(key),
                    "to_action": None,
                    "cause": withdrawn,
                }
            revoked_now = cand.approval_revoked or {}
            if withdrawn and revoked_now.get("cause") == withdrawn and not revoked_now.get("in_advance"):
                for r in reasons:
                    if r["code"] == c.ReasonCode.VANISHED_SHARER.value or r["code"] in _TRACKER_HOLD_CODES:
                        r["message"] = (
                            r["message"].rstrip(".") + ". Your approval was withdrawn; approve again after that."
                        )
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
                    cand.removal_confirmed = confirmed.get(key)
                    cand.absent_since = now if key in removed else None
                    if real.status is c.ActionStatus.OK and key in confirmed and confirmed[key] is None:
                        cand.removal_confirmed = False
                        stats.removals_unconfirmed += 1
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
                    details={
                        "delete_data": p.delete_data,
                        "tag": p.tag,
                        "group": p.group,
                        "kind": d.kind.value,
                        **(
                            {
                                "forced": {
                                    "force_id": forced.id,
                                    "by": forced.requested_by,
                                    "overridden": [u.code.value for u in d.unmet],
                                    "numbers": [summary.unmet(u) for u in d.unmet],
                                }
                            }
                            if forced is not None
                            else {}
                        ),
                        **({"approved_in_advance": approval} if approval is not None else {}),
                        # counted when a later scan confirms the removal (event removal_confirmed)
                        **(
                            {"unconfirmed_bytes": p.reclaimable_bytes}
                            if key in confirmed and confirmed[key] is None
                            else {}
                        ),
                    },
                    group=p.group,
                    log_fields={"candidate": cand},
                    commit=False,
                )
            before = came_back.get(key) or (prev.value if prev else None)
            if prev is not new:
                cand.status = new.value
                note = " (evaluated afresh)" if key in came_back else ""
                if ordinary and new in (CandidateStatus.WAITING, CandidateStatus.KEPT):
                    note = " (approval revoked: no longer eligible)"
                    cand.decided_by = cand.decided_at = None
                elif escalated:
                    action = d.action.value.replace("_", " ") if d.action else "none"
                    note = f" (approval revoked: the action is now {action}, more destructive than approved)"
                    if other_kind:
                        note = " (approval revoked: it was given for another reason)"
                    elif key in became_rare:
                        note = " (approval revoked: it has few seeders now, or their number is unknown)"
                    cand.owner_delete_data = None
                    cand.decided_by = cand.decided_at = None
                    cand.approval_revoked = {
                        "at": now.isoformat(),
                        "from_action": revoked.get(key),
                        "to_action": d.action.value if d.action else None,
                        "cause": "other_kind"
                        if other_kind
                        else (ApprovalCause.BECAME_RARE.value if key in became_rare else "more_destructive"),
                    }
                log_status(
                    key,
                    a.name,
                    before,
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
            if recheck and key in present and (cand.kind != c.CandidateKind.UNREGISTERED.value or key not in known):
                continue  # what the library uses, and torrents added since, are for a full scan
            cand.data_group = cand.group_waiting_for = cand.shares_data_with_unread = []
            cand.shares_data_with_vanished = []
            prev = CandidateStatus(cand.status)
            new = lifecycle.status_when_not_superseded(prev, key in present)
            if key not in present and cand.absent_since is None and new in (CandidateStatus.DONE, CandidateStatus.GONE):
                cand.absent_since = now
            waits_on = cand.advance_approval is not None and cand.kind == c.CandidateKind.UNREGISTERED.value
            if waits_on and new is CandidateStatus.NOT_SUPERSEDED and key in quiet:
                # 6.7 V4: the streak starts again, which only moves the date. It stays visible and can be cancelled
                text = "The client shows no answer from the tracker right now; the waiting time starts again"
                cand.reasons = [{"code": c.ReasonCode.UNREGISTERED_NOT_CONFIRMED.value, "message": text}]
                cand.unmet, cand.force_blockers, cand.eligible_at = [], cand.reasons, None
                cand.status, cand.last_run_id = CandidateStatus.WAITING.value, run.id
                continue
            if cand.advance_approval is not None and new is CandidateStatus.NOT_SUPERSEDED:
                withdraw(cand, cand.advance_approval, ApprovalCause.NO_LONGER_CANDIDATE, None)
            cand.unmet = cand.force_blockers = []
            cand.hit_and_run = cand.rare = False
            cand.auto_removal = None
            if new is not prev or key in came_back:
                cand.status = new.value
                cand.last_run_id = run.id
                if key in by_key:
                    cand.reasons = _reason_dicts(by_key[key].reasons)
                    cand.media_server_checks = [_check_dict(x) for x in by_key[key].media_server_checks]
                log_status(key, cand.name, came_back.get(key, prev.value), new.value, cand.reasons, cand.size_bytes)
        return stats

    @staticmethod
    def _settle_removals(
        db: Session,
        run: models.Run,
        cands: dict[TorrentKey, models.Candidate],
        present: set[TorrentKey],
        ok_clients: set[int],
        client_names: dict[int, str],
        now: datetime,
    ) -> None:
        """SPEC 7 step 6: removals an earlier run could not confirm are settled by this run's list."""
        for key, cand in cands.items():
            unsettled = cand.status == CandidateStatus.DONE.value and cand.removal_confirmed is False
            if not unsettled or key[0] not in ok_clients:
                continue
            entry = dict(
                actor="system",
                run_id=run.id,
                client_id=key[0],
                client_name=client_names.get(key[0]),
                hash=key[1],
                torrent_name=cand.name,
                action=cand.planned_action,
                size_bytes=cand.size_bytes,
                commit=False,
            )
            if key in present:
                cand.status = CandidateStatus.FAILED.value
                cand.removal_confirmed, cand.result_message = None, STILL_LISTED
                audit(db, event="removal_confirmed", result="failed", message=f"{cand.name}: {STILL_LISTED}", **entry)
                continue
            sent = db.scalar(
                select(models.AuditEntry)
                .where(
                    models.AuditEntry.event == "action",
                    models.AuditEntry.client_id == key[0],
                    models.AuditEntry.hash == key[1],
                    models.AuditEntry.dry_run.is_(False),
                )
                .order_by(models.AuditEntry.id.desc())
                .limit(1)
            )
            freed = int((sent.details or {}).get("unconfirmed_bytes") or 0) if sent is not None else 0
            cand.removal_confirmed, cand.absent_since, cand.result_message = True, now, "ok"
            audit(
                db,
                event="removal_confirmed",
                result="ok",
                bytes_freed=freed,
                message=f"{cand.name}: removal confirmed",
                **entry,
            )
