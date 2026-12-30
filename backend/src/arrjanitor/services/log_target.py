"""The remote log target (SPEC 11.1): stored row -> sink."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from arrjanitor.contracts.events import EventName, LogEvent, LogLevel, LogProtocol, LogTargetConfig
from arrjanitor.db import models

from . import events
from .runner import Integrations, safe_error

log = logging.getLogger(__name__)
startup_error: str | None = None


def get(db: Session) -> models.LogTarget | None:
    return db.get(models.LogTarget, 1)


def config(r: models.LogTarget) -> LogTargetConfig:
    return LogTargetConfig(
        protocol=LogProtocol(r.protocol),
        host=r.host,
        port=r.port,
        tls=r.tls,
        verify_tls=r.verify_tls,
        min_level=LogLevel(r.min_level),
        include_names=r.include_names,
    )


def apply(db: Session, integrations: Integrations) -> None:
    """Start, replace or stop sending. A target that cannot be used is reported, never raised."""
    global startup_error
    startup_error = None
    row = get(db)
    if row is None or not row.enabled:
        events.remote.use(None, None)
        return
    cfg = config(row)
    try:
        check(integrations, cfg)
        assert integrations.make_log_sink is not None
        events.remote.use(integrations.make_log_sink(cfg), cfg)
    except Exception as exc:  # noqa: BLE001 - the app works without it
        events.remote.use(None, None)
        startup_error = safe_error(exc)
        log.warning("log events are not sent: %s", startup_error)


def check(integrations: Integrations, cfg: LogTargetConfig) -> None:
    """No metadata or link-local address (8.4)."""
    host = f"[{cfg.host}]" if ":" in cfg.host else cfg.host
    integrations.check_target(f"http://{host}:{cfg.port}")


def problem() -> str | None:
    """Why events do not arrive, for the dashboard."""
    if startup_error is not None:
        return startup_error
    sink = events.remote.sink
    return sink.status().last_error if sink is not None else None


def test_event(code: str) -> LogEvent:
    text = f"ArrJanitor test message {code}"
    return LogEvent(datetime.now(UTC), LogLevel.INFO, EventName.LOG_TEST, text, {"test_code": code})
