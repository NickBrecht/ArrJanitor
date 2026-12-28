"""Unregistered torrents, the stateful part (SPEC 5.7 U3, U4): marks, streaks and the owner's data choice.

Classification, the outage guard and the data rules are the engine's.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import TorrentKey, TrackerObservation
from arrjanitor.contracts.tracker_messages import tracker_message_key
from arrjanitor.db import models


@dataclass(frozen=True)
class Watch:
    """One ``unregistered_watch`` row as a value: runs compute new ones and store them only when evaluated."""

    since: datetime | None = None
    scans: int = 0
    baseline: bool = False
    guard_released: bool = False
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


def step(old: Watch | None, o: TrackerObservation, now: datetime, *, read_before: bool) -> Watch | None:
    """U4 for one torrent. ``read_before``: its trackers had said something in an earlier run."""
    if o.overall is c.TrackerClass.NOT_OBSERVED:
        return old
    if o.overall is c.TrackerClass.OK:
        return None
    old = old or Watch()
    text = _shown(o)
    unregistered = o.overall is c.TrackerClass.UNREGISTERED
    fresh_baseline = not read_before or old.known_before
    if text is None:
        said = {"message_key": None, "message_since": None, "message_scans": 0, "message_baseline": False}
    elif text == old.message_key:
        said = {
            "message_key": text,
            "message_since": old.message_since,
            "message_scans": old.message_scans + 1,
            "message_baseline": old.message_baseline,
        }
    else:
        said = {
            "message_key": text,
            "message_since": now,
            "message_scans": 1,
            "message_baseline": fresh_baseline,
        }
    if not unregistered:
        if text is None and not old.known_before:
            return None
        return Watch(known_before=old.known_before, **said)
    if old.scans > 0:  # the streak goes on, whatever the wording
        return Watch(old.since, old.scans + 1, old.baseline, old.guard_released, True, **said)
    # a new streak, or a message shown for some time that the owner has marked since: then it counts from its start
    return Watch(
        said["message_since"] or now, max(1, said["message_scans"]), bool(said["message_baseline"]), False, True, **said
    )


def advance(
    old: Mapping[TorrentKey, Watch],
    observations: Iterable[TrackerObservation],
    read_before: set[TorrentKey],
    now: datetime,
) -> dict[TorrentKey, Watch]:
    out: dict[TorrentKey, Watch] = {}
    for o in observations:
        w = step(old.get(o.key), o, now, read_before=o.key in read_before)
        if w is not None:
            out[o.key] = w
    return out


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
) -> c.UnregisteredInput:
    return c.UnregisteredInput(
        min_scans=int(settings["unregistered_min_scans"]),
        min_age=timedelta(hours=int(settings["unregistered_min_hours"])),
        marks=marks_,
        watches={
            k: c.TrackerWatch(w.since, w.scans, w.baseline, w.guard_released)
            for k, w in watches.items()
            if w.scans > 0 and w.since is not None
        },
        delete_choices=dict(choices),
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
