"""The record of "Show only" (SPEC 5.10 A2): what automatic mode would have removed, and what became of it."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from arrjanitor.api.schemas import CandidateStatus
from arrjanitor.api.schemas import WouldRemoveOutcome as O  # noqa: N814
from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import CandidateDecision, TorrentKey, TrackerObservation
from arrjanitor.contracts.prowlarr import ListingCheck, ListingVerdict
from arrjanitor.db import models

from .audit import audit

KEEP = timedelta(days=180)  # after the last change


def record(
    db: Session, d: CandidateDecision, checks: Collection[ListingCheck], client_name: str, now: datetime
) -> None:
    """The first time a torrent becomes ready. A torrent has one record, whatever happens later."""
    a = d.assessment
    known = db.scalar(
        select(models.WouldRemove.id).where(
            models.WouldRemove.client_id == a.key[0], models.WouldRemove.hash == a.key[1]
        )
    )
    if known is not None:
        return
    ua = a.unregistered
    db.add(
        models.WouldRemove(
            client_id=a.key[0],
            client_name=client_name,
            hash=a.key[1],
            name=a.name,
            size_bytes=a.size_bytes,
            tracker_host=ua.host if ua else None,
            tracker_message=ua.message if ua else "",
            first_at=now,
            reported_since=ua.since if ua else None,
            evidence=[
                {
                    "at": x.checked_at.isoformat(),
                    "indexer": x.indexer_name,
                    "results": x.result.results,
                    "same_title": x.result.same_title,
                }
                for x in checks
                if x.result.verdict is ListingVerdict.ABSENT
            ],
            outcome=O.STILL_DELETED.value,
            outcome_at=now,
            last_seen_at=now,
        )
    )
    db.flush()


def _next(old: O, seen: TrackerObservation | None, present: bool, done: bool, listed: bool) -> O:
    if old is O.WORKING_AGAIN:
        return old  # it proved the removal wrong; nothing later changes that
    if not present:
        return O.REMOVED if done else (O.LEFT_CLIENT if old is not O.REMOVED else old)
    if seen is not None and seen.overall is c.TrackerClass.OK:
        return O.WORKING_AGAIN
    if listed or old is O.LISTED_AGAIN:
        return O.LISTED_AGAIN
    if seen is not None and seen.overall is c.TrackerClass.UNREGISTERED:
        return O.STILL_DELETED
    # no answer, or an error that means nothing: as before, unless it had left and is back
    return O.STILL_DELETED if old in (O.REMOVED, O.LEFT_CLIENT) else old


def follow(
    db: Session,
    run_id: int,
    clients: Collection[int],
    present: Collection[TorrentKey],
    observations: Mapping[TorrentKey, TrackerObservation],
    listed: Collection[TorrentKey],
    now: datetime,
) -> None:
    """After an evaluated run. ``clients``: the ones read in it. The caller commits."""
    rows = list(db.scalars(select(models.WouldRemove).where(models.WouldRemove.client_id.in_(clients))))
    if rows:
        done = {
            (x.client_id, x.hash)
            for x in db.scalars(select(models.Candidate).where(models.Candidate.status == CandidateStatus.DONE.value))
        }
    for r in rows:
        key = (r.client_id, r.hash)
        here = key in present
        new = _next(O(r.outcome), observations.get(key), here, key in done, key in listed)
        if here:
            r.last_seen_at = now
        if new.value == r.outcome:
            continue
        r.outcome, r.outcome_at = new.value, now
        if new is O.WORKING_AGAIN:
            audit(
                db,
                actor="system",
                event="would_remove",
                result="failed",
                run_id=run_id,
                client_id=r.client_id,
                client_name=r.client_name,
                hash=r.hash,
                torrent_name=r.name,
                message=f"{r.name}: works again; removing it automatically would have been wrong",
                details={"outcome": new.value, "tracker_host": r.tracker_host},
                commit=False,
            )
    db.execute(delete(models.WouldRemove).where(models.WouldRemove.outcome_at < now - KEEP))


_TEXT = {
    O.STILL_DELETED: "The tracker still says it is gone.",
    O.REMOVED: "It was removed since.",
    O.WORKING_AGAIN: "It works again. Removing it would have been wrong.",
    O.LISTED_AGAIN: "The tracker's site lists it again. Removing it may have been wrong.",
    O.LEFT_CLIENT: "It left the client without ArrJanitor.",
}


def message(outcome: O) -> str:
    return _TEXT[outcome]
