"""Unregistered torrents, the stateful part (SPEC 5.7 U3, U4): marks, streaks and the owner's data choice.

Classification, the outage guard and the data rules are the engine's.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import TorrentKey, TrackerHealth, TrackerHold, TrackerObservation
from arrjanitor.contracts.prowlarr import ListingCheck
from arrjanitor.contracts.tracker_messages import tracker_message_key
from arrjanitor.db import models

from .audit import audit


@dataclass(frozen=True)
class Watch:
    """One ``unregistered_watch`` row as a value: runs compute new ones and store them only when evaluated."""

    since: datetime | None = None
    scans: int = 0
    baseline: bool = False
    guard_released: bool = False
    paused: bool = False
    known_before: bool = False
    message_key: str | None = None
    message_since: datetime | None = None
    message_scans: int = 0
    message_baseline: bool = False


_FIELDS = tuple(f.name for f in dataclasses.fields(Watch))


def load(db: Session) -> dict[TorrentKey, Watch]:
    return {
        (r.client_id, r.hash): Watch(**{f: getattr(r, f) for f in _FIELDS})
        for r in db.scalars(select(models.UnregisteredWatch))
    }


def marks(db: Session) -> tuple[c.MessageMark, ...]:
    return tuple(
        c.MessageMark(m.message_key, m.tracker_host or None, c.MessageMeaning(m.meaning))
        for m in db.scalars(select(models.TrackerMessageMark).order_by(models.TrackerMessageMark.id))
    )


def _shown(o: TrackerObservation) -> str | None:
    """What the trackers say now, as one comparable text; None when they say nothing."""
    keys = [
        f"{s.host or ''}|{tracker_message_key(s.message)}"
        for s, cls in o.statuses
        if s.message and cls is not c.TrackerClass.OK
    ]
    return "\n".join(keys) or None


def step(
    old: Watch | None,
    o: TrackerObservation,
    now: datetime,
    *,
    read_before: bool,
    sick: bool = False,
    settled: bool = False,
    again: bool = False,
) -> Watch | None:
    """U4 for one torrent. ``read_before``: its trackers had said something in an earlier run. ``sick``: one of its
    trackers has problems (U5b), so what it says does not count: the streak stands still and starts again afterwards.
    ``settled``: the streak was long enough before the problems began; it stays old news (baseline), so it does not
    count against the tracker. ``again``: it was held and its tracker recovered (U5), so the streak starts again, as
    old news: the ones that start together now are no burst."""
    if o.overall is c.TrackerClass.NOT_OBSERVED:
        return old
    if o.overall is c.TrackerClass.OK:
        return None
    old = old or Watch()
    text = _shown(o)
    unregistered = o.overall is c.TrackerClass.UNREGISTERED
    # the first scan after the problems, or after a hold that ended because the others came back: count from here
    restart = not sick and (old.paused or (again and not old.guard_released))
    fresh_baseline = not read_before or old.known_before
    if text is None:
        said = {"message_key": None, "message_since": None, "message_scans": 0, "message_baseline": False}
    elif text == old.message_key:
        said = {
            "message_key": text,
            "message_since": now if restart else old.message_since,
            "message_scans": 1 if restart else old.message_scans + (not sick),
            "message_baseline": old.message_baseline,
        }
    else:
        said = {"message_key": text, "message_since": now, "message_scans": 1, "message_baseline": fresh_baseline}
    if not unregistered:
        if text is None and not old.known_before:
            return None
        return Watch(known_before=old.known_before, paused=sick, **said)
    if old.scans > 0:  # the streak goes on, whatever the wording
        return Watch(
            since=now if restart else old.since,
            scans=1 if restart else old.scans + (not sick),
            baseline=old.baseline or (sick and settled) or (restart and again),
            guard_released=old.guard_released and not (sick or restart),
            paused=sick,
            known_before=True,
            **said,
        )
    # a new streak, or a message shown for some time that the owner has marked since: then it counts from its start
    return Watch(
        since=said["message_since"] or now,
        scans=max(1, said["message_scans"]),
        baseline=bool(said["message_baseline"]),
        paused=sick,
        known_before=True,
        **said,
    )


def advance(
    old: Mapping[TorrentKey, Watch],
    observations: Iterable[TrackerObservation],
    read_before: AbstractSet[TorrentKey],
    now: datetime,
    sick: AbstractSet[TorrentKey] = frozenset(),
    again: AbstractSet[TorrentKey] = frozenset(),
    *,
    min_scans: int = 0,
    min_age: timedelta = timedelta(0),
) -> dict[TorrentKey, Watch]:
    def settled(w: Watch | None) -> bool:
        return (
            w is not None and not w.paused and w.since is not None and w.scans >= min_scans and now - w.since >= min_age
        )

    out: dict[TorrentKey, Watch] = {}
    for o in observations:
        w = step(
            old.get(o.key),
            o,
            now,
            read_before=o.key in read_before,
            sick=o.key in sick,
            settled=settled(old.get(o.key)),
            again=o.key in again,
        )
        if w is not None:
            out[o.key] = w
    return out


def let_go(watches: Mapping[TorrentKey, Watch], keys: AbstractSet[TorrentKey]) -> dict[TorrentKey, Watch]:
    """U5: what time let go counts as released, so that it is not held again when the owner changes the setting."""
    return {k: dataclasses.replace(w, guard_released=True) if k in keys else w for k, w in watches.items()}


def load_holds(db: Session) -> dict[str, c.OutageHold]:
    """U5: the holds of the last scan by tracker host. Torrents of a client that was deleted do not count."""
    clients = set(db.scalars(select(models.DownloadClient.id)))
    out = {}
    for r in db.scalars(select(models.TrackerHostState)):
        x = r.hold_state
        if not x:
            continue
        held = frozenset((cid, h) for cid, h in x["held"] if cid in clients)
        if held:
            trouble = {(cid, h): datetime.fromisoformat(at) if at else None for cid, h, at in x["trouble"]}
            out[r.tracker_host] = c.OutageHold(trouble, x["size"], held)
    return out


def _hold_json(x: c.OutageHold) -> dict[str, Any]:
    return {
        "size": x.size,
        "held": sorted([cid, h] for cid, h in x.held),
        "trouble": [[*k, at.isoformat() if at else None] for k, at in sorted(x.trouble.items(), key=lambda e: e[0])],
    }


def hosts_of(t: c.TorrentInfo) -> set[str]:
    return set(c.tracker_hosts(t.trackers)) | {s.host for s in t.tracker_status or () if s.host}


def on_hosts(snapshot: c.ScanSnapshot, hosts: AbstractSet[str]) -> set[TorrentKey]:
    return {(t.client_id, t.hash) for cs in snapshot.clients for t in cs.torrents if hosts_of(t) & hosts}


def store_hosts(
    db: Session,
    health: Iterable[TrackerHealth],
    holds: Iterable[TrackerHold],
    states: Mapping[str, c.OutageHold],
    now: datetime,
    run_id: int,
) -> None:
    """U5b: what the owner sees per tracker, and one audit entry when a hold starts, ends or changes its kind."""
    rows = {r.tracker_host: r for r in db.scalars(select(models.TrackerHostState))}
    held = {h.host: h for h in holds}
    seen: set[str] = set()

    def note(event: str, row: models.TrackerHostState, kind: str, n: int) -> None:
        counts = {k: getattr(row, k) for k in ("working", "problems", "unregistered", "silent")}
        what = {
            "unhealthy": "the tracker has problems",
            "share": "most of its torrents are reported as deleted",
            "burst": "many of its torrents were reported as deleted at once",
        }.get(kind, kind)
        text = f"{n} torrent(s) held back, {what}" if event == "tracker_hold_started" else f"hold ended ({what})"
        audit(
            db,
            actor="system",
            event=event,
            result="ok",
            run_id=run_id,
            message=f"{row.tracker_host}: {text}",
            details={
                "tracker_host": row.tracker_host,
                "kind": kind,
                "held": n,
                "torrents": sum(counts.values()),
                **counts,
            },
            commit=False,
        )

    for h in health:
        seen.add(h.host)
        row = rows.get(h.host)
        if row is None:
            row = models.TrackerHostState(tracker_host=h.host, held=0)
            db.add(row)
        row.working, row.problems, row.unregistered, row.silent = h.working, h.problems, h.unregistered, h.silent
        row.healthy = h.healthy
        row.hold_state = _hold_json(states[h.host]) if h.host in states else None
        hold = held.get(h.host)
        kind = hold.kind if hold is not None and hold.keys else None
        n = len(hold.keys) if hold is not None else 0
        if kind != row.hold:
            if row.hold is not None:
                note("tracker_hold_ended", row, row.hold, row.held)
            if kind is not None:
                note("tracker_hold_started", row, kind, n)
            row.hold, row.hold_since = kind, now if kind is not None else None
        row.held, row.hold_until = n, hold.until if hold is not None and kind is not None else None
    for host, row in rows.items():
        if host not in seen:  # no torrent of this tracker is left
            if row.hold is not None:
                note("tracker_hold_ended", row, row.hold, row.held)
            if host not in states:
                db.delete(row)
                continue
            # its held torrents are on a client that is switched off: the hold goes on when it is read again
            row.working = row.problems = row.unregistered = row.silent = row.held = 0
            row.healthy = row.hold = row.hold_since = row.hold_until = None
            row.hold_state = _hold_json(states[host])


def store(db: Session, new: Mapping[TorrentKey, Watch], read_clients: set[int]) -> None:
    """Replace the rows of the clients read in this run. A release made while the run was going on is kept."""
    rows = {(r.client_id, r.hash): r for r in db.scalars(select(models.UnregisteredWatch))}
    for key, row in rows.items():
        if key[0] in read_clients and key not in new:
            db.delete(row)
    for key, w in new.items():
        row = rows.get(key)
        if row is None:
            row = models.UnregisteredWatch(client_id=key[0], hash=key[1])
            db.add(row)
        for f in _FIELDS:
            if f == "guard_released" and row.guard_released and w.since is not None and w.since == row.since:
                continue
            setattr(row, f, getattr(w, f))


def engine_input(
    watches: Mapping[TorrentKey, Watch],
    marks_: tuple[c.MessageMark, ...],
    settings: dict[str, Any],
    choices: Mapping[TorrentKey, bool],
    listings: Mapping[TorrentKey, tuple[ListingCheck, ...]] | None = None,
    holds: Mapping[str, c.OutageHold] | None = None,
) -> c.UnregisteredInput:
    return c.UnregisteredInput(
        min_scans=int(settings["unregistered_min_scans"]),
        min_age=timedelta(hours=int(settings["unregistered_min_hours"])),
        marks=marks_,
        watches={
            k: c.TrackerWatch(w.since, w.scans, w.baseline, w.guard_released, w.paused)
            for k, w in watches.items()
            if w.scans > 0 and w.since is not None
        },
        delete_choices=dict(choices),
        holds=dict(holds or {}),
        hold_days=int(settings["outage_hold_days"]) if settings.get("outage_hold_expires") is True else None,
        # only what was found in the current streak (SPEC 5.9 P5)
        listings={
            k: now_valid
            for k, checks in (listings or {}).items()
            if (w := watches.get(k)) is not None
            and w.since is not None
            and (now_valid := tuple(x for x in checks if x.checked_at >= w.since))
        },
        auto_show=settings.get("unregistered_auto", "off") != "off",
    )


def informative(o: TrackerObservation, status: tuple[c.TrackerStatus, ...] | None) -> bool:
    """The reading says something, so that a later "unregistered" is news. ``()``: the client says that no tracker
    reports an error (qBittorrent); a blank entry only says that there was no announce yet."""
    if status == ():
        return True
    return o.overall not in (c.TrackerClass.BLANK, c.TrackerClass.NOT_OBSERVED)


def status_json(o: TrackerObservation) -> list[dict[str, Any]]:
    return [
        {"host": s.host, "state": s.state.value, "message": s.message, "tracker_class": cls.value}
        for s, cls in o.statuses
    ]


def clear(db: Session) -> None:
    """The setting was turned off: keep nothing about trackers except the owner's marks. The caller commits."""
    db.execute(delete(models.UnregisteredWatch))
    db.execute(delete(models.TrackerHostState))
    db.execute(update(models.Torrent).values(tracker_status=[], tracker_count=None, trackers_read_at=None))


def apply_choice(cand: models.Candidate, choice: bool | None) -> None:
    """U7: the action an unregistered candidate shows, from its data rule and the owner's choice (None = default)."""
    rule = c.DataChoice((cand.unregistered or {}).get("data_choice") or c.DataChoice.KEEP_REQUIRED.value)
    delete_data = rule is c.DataChoice.DELETE if choice is None else choice
    if rule is c.DataChoice.KEEP_REQUIRED:
        delete_data = False
    cand.owner_delete_data = choice
    cand.delete_data = delete_data
    cand.planned_action = (c.RuleAction.REMOVE_WITH_DATA if delete_data else c.RuleAction.REMOVE_KEEP_DATA).value
    cand.reclaimable_bytes = cand.size_bytes if delete_data else 0
