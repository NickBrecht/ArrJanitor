"""The daily check (SPEC 6.7 V3): when it is due. Starting and executing it is the scheduler's and the runner's part.

Pure date arithmetic plus the one ``job_state`` row that makes a due time run once, across restarts and time changes.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from arrjanitor.db import models

log = logging.getLogger(__name__)
JOB = "daily_check"
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=30)


def timezone_name() -> str:
    """The container's time zone (TZ), "UTC" when it is unset or unknown."""
    name = (os.environ.get("TZ") or "").strip().lstrip(":")
    if name:
        try:
            ZoneInfo(name)
            return name
        except (ZoneInfoNotFoundError, ValueError, OSError):
            log.debug("unknown TZ %r, using UTC", name)
    return "UTC"


def zone() -> tzinfo:
    return ZoneInfo(timezone_name())


def due_on(day: date, at: str, tz: tzinfo) -> datetime:
    """The due time of one local date, in UTC. ``fold=0``: the first of two times when the clock is set back; a time
    that is skipped when it is set forward moves by the length of the gap (zoneinfo counts it with the old offset)."""
    hour, minute = (int(x) for x in at.split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=tz).astimezone(UTC)


def next_due(now: datetime, at: str, tz: tzinfo) -> datetime:
    """First due time after ``now``."""
    day = now.astimezone(tz).date() - timedelta(days=1)
    while (due := due_on(day, at, tz)) <= now:
        day += timedelta(days=1)
    return due


def latest_due(now: datetime, at: str, tz: tzinfo) -> datetime:
    """Last due time at or before ``now``."""
    day = now.astimezone(tz).date() + timedelta(days=1)
    while (due := due_on(day, at, tz)) > now:
        day -= timedelta(days=1)
    return due


def outstanding(db: Session) -> int:
    """Candidates approved in advance that could still be removed."""
    return (
        db.scalar(
            select(func.count()).where(
                models.Candidate.advance_approval.is_not(None), models.Candidate.status.in_(("waiting", "approved"))
            )
        )
        or 0
    )


def job(db: Session, now: datetime) -> models.JobState:
    """The state row; the first time everything up to ``now`` counts as handled, so an upgrade runs nothing."""
    row = db.get(models.JobState, JOB)
    if row is None:
        row = models.JobState(name=JOB, last_due_at=now, attempts=0)
        db.add(row)
        db.flush()
    return row


def reset(db: Session, now: datetime) -> None:
    """The time or the switch was changed: only due times from now on count."""
    row = job(db, now)
    row.last_due_at, row.pending_due_at, row.attempts, row.next_attempt_at = now, None, 0, None


def full_scan(settings: dict) -> bool:
    """The daily run is the full scan as well, so it runs whether or not something is approved (SPEC 7.1 S3)."""
    return bool(settings["scheduler_enabled"] and settings["full_scan_daily"])


def due(db: Session, settings: dict, now: datetime) -> datetime | None:
    """The due time to handle now, or None. Marks due times without anything to do as handled. The caller commits."""
    row = job(db, now)
    if not settings["daily_check_enabled"] and not full_scan(settings):
        return None
    latest = latest_due(now, settings["daily_check_time"], zone())
    if row.pending_due_at is not None and latest <= row.pending_due_at:  # tried before and not finished
        if row.attempts >= MAX_ATTEMPTS:
            row.last_due_at, row.pending_due_at, row.attempts, row.next_attempt_at = row.pending_due_at, None, 0, None
            return None
        waiting = row.next_attempt_at is not None and now < row.next_attempt_at
        return None if waiting else row.pending_due_at
    if latest <= row.last_due_at:
        return None
    if not full_scan(settings) and not outstanding(db):
        row.last_due_at, row.pending_due_at, row.attempts, row.next_attempt_at = latest, None, 0, None
        return None
    return latest


def started(db: Session, due_at: datetime, run_id: int, now: datetime) -> int:
    """Records an attempt; returns its number."""
    row = job(db, now)
    row.attempts = row.attempts + 1 if row.pending_due_at == due_at else 1
    row.pending_due_at, row.next_attempt_at = due_at, now + RETRY_AFTER
    row.last_run_id, row.last_at = run_id, now
    return row.attempts


def finished(db: Session, ok: bool, result: str, now: datetime) -> None:
    row = job(db, now)
    row.last_result = result
    if row.pending_due_at is not None and (ok or row.attempts >= MAX_ATTEMPTS):
        row.last_due_at, row.pending_due_at, row.attempts, row.next_attempt_at = row.pending_due_at, None, 0, None
