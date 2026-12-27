"""Interval scheduler (SPEC section 7): one asyncio task; starts a 'scheduled' run when due.

next_run_at = max(app start + FIRST_RUN_DELAY, latest run start + interval); none until setup is done and an
enabled instance and client exist. Settings are re-read every
poll, so changes apply without restart. At most one run at a time (RunManager enforces it).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .api.schemas import RunTrigger
from .db import models
from .services.bootstrap import get_settings
from .services.runner import RunInProgressError, RunManager

log = logging.getLogger(__name__)
FIRST_RUN_DELAY = timedelta(seconds=60)


def scheduler_ready(db: Session) -> bool:
    """Scheduled scans need a finished first-run setup and at least one enabled instance and client."""
    has = lambda model: db.scalar(select(model.id).where(model.enabled.is_(True)).limit(1)) is not None  # noqa: E731
    admin = db.scalar(select(models.AdminUser.id).limit(1)) is not None
    return admin and has(models.ArrInstance) and has(models.DownloadClient)


def compute_next_run(db: Session, app_started_at: datetime) -> datetime | None:
    """None when scheduled scans are off or cannot start yet (no admin, no enabled instance or client)."""
    settings = get_settings(db)
    if not settings["scheduler_enabled"] or not scheduler_ready(db):
        return None
    first = app_started_at + FIRST_RUN_DELAY
    last_start = db.scalar(select(models.Run.started_at).order_by(models.Run.started_at.desc()).limit(1))
    if last_start is None:
        return first
    return max(first, last_start + timedelta(minutes=int(settings["scan_interval_minutes"])))


async def scheduler_loop(manager: RunManager, app_started_at: datetime, poll_s: float = 15.0) -> None:
    while True:
        try:
            with manager.factory() as db:
                due = compute_next_run(db, app_started_at)
            if due is not None and manager.clock() >= due and manager.running_run_id is None:
                try:
                    manager.start(RunTrigger.SCHEDULED)
                except RunInProgressError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep the loop alive
            log.exception("scheduler tick failed")
        await asyncio.sleep(poll_s)
