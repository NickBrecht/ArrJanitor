"""Interval scheduler (SPEC section 7): one asyncio task; starts a 'scheduled' run when due.

Full scans come once a day with the daily check or by interval, rechecks by their own interval (SPEC 7.1); none until
setup is done and an enabled instance and client exist. Settings are re-read every
poll, so changes apply without restart. At most one run at a time (RunManager enforces it).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.schemas import RunTrigger
from .db import models
from .services import daily, events
from .services.bootstrap import get_settings
from .services.runner import RunInProgressError, RunManager

log = logging.getLogger(__name__)
FIRST_RUN_DELAY = timedelta(seconds=60)


def scheduler_ready(db: Session) -> bool:
    """Scheduled scans need a finished first-run setup and at least one enabled instance and client."""
    has = lambda model: db.scalar(select(model.id).where(model.enabled.is_(True)).limit(1)) is not None  # noqa: E731
    admin = db.scalar(select(models.AdminUser.id).limit(1)) is not None
    return admin and has(models.ArrInstance) and has(models.DownloadClient)


def _last_start(db: Session, *without: RunTrigger) -> datetime | None:
    names = [t.value for t in without]
    starts = select(models.Run.started_at).where(models.Run.trigger.not_in(names))
    return db.scalar(starts.order_by(models.Run.started_at.desc()).limit(1))


def compute_next_run(db: Session, app_started_at: datetime, now: datetime | None = None) -> datetime | None:
    """The next scheduled full scan. None when they are off or cannot start yet (no admin, no enabled instance or
    client)."""
    settings = get_settings(db)
    if not settings["scheduler_enabled"] or not scheduler_ready(db):
        return None
    first = app_started_at + FIRST_RUN_DELAY
    # a forced removal looks only at its own torrents, a recheck does not ask the arrs: neither replaces a full scan
    last_start = _last_start(db, RunTrigger.FORCE, RunTrigger.RECHECK)
    if last_start is None:
        return first  # never at night only: a new installation wants to see something
    if settings["full_scan_daily"]:
        now = now or datetime.now(UTC)
        row = db.get(models.JobState, daily.JOB)
        at, tz = settings["daily_check_time"], daily.zone()
        if row is not None and daily.latest_due(now, at, tz) > row.last_due_at:  # missed, or to be tried again
            return max(first, row.next_attempt_at or now)
        return daily.next_due(now, at, tz)
    return max(first, last_start + timedelta(minutes=int(settings["scan_interval_minutes"])))


def compute_next_recheck(db: Session, app_started_at: datetime) -> datetime | None:
    """SPEC 7.1 S4: after every run that looked at the clients, so a full scan counts as well."""
    settings = get_settings(db)
    if not settings["recheck_enabled"] or not scheduler_ready(db):
        return None
    last = _last_start(db, RunTrigger.FORCE)
    if last is None:
        return None  # nothing is known yet: the first full scan comes first
    return max(app_started_at + FIRST_RUN_DELAY, last + timedelta(minutes=int(settings["recheck_interval_minutes"])))


def daily_tick(manager: RunManager, app_started_at: datetime) -> None:
    """SPEC 6.7 V3, 7.1 S3: start the daily run when it is due. A due time without anything to do only moves the
    clock."""
    now = manager.clock()
    with manager.factory() as db:
        ready = scheduler_ready(db) and now >= app_started_at + FIRST_RUN_DELAY
        due = daily.due(db, get_settings(db), now) if ready else None
        db.commit()
    if due is not None and manager.running_run_id is None:
        try:
            manager.start_daily(due)
        except RunInProgressError:
            pass  # right after that run: the next tick


def interval_tick(manager: RunManager, app_started_at: datetime) -> None:
    """Full scans by interval (also the very first one), then the recheck, which waits for them."""
    now = manager.clock()
    with manager.factory() as db:
        by_day = get_settings(db)["full_scan_daily"] and _last_start(db, RunTrigger.FORCE, RunTrigger.RECHECK)
        scan = None if by_day else compute_next_run(db, app_started_at, now)
        recheck = compute_next_recheck(db, app_started_at)
    for trigger, at in ((RunTrigger.SCHEDULED, scan), (RunTrigger.RECHECK, recheck)):
        if at is not None and now >= at and manager.running_run_id is None:
            try:
                manager.start(trigger)
            except RunInProgressError:
                pass
            return


async def scheduler_loop(manager: RunManager, app_started_at: datetime, poll_s: float = 15.0) -> None:
    while True:
        try:
            events.remote.note_dropped()
            daily_tick(manager, app_started_at)
            interval_tick(manager, app_started_at)
        except Exception:  # noqa: BLE001 - keep the loop alive
            log.exception("scheduler tick failed")
        await asyncio.sleep(poll_s)
