"""Log events (SPEC 11.1): built from audit entries and by the runner, written to the local log and handed to the remote
sink, never before the transaction they belong to is committed.

``audit`` queues an event on its session. The listeners at the end of this module send the queue after the commit and
forget it after a rollback.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event as sa_event
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from arrjanitor.contracts.events import (
    PRIVATE_FIELDS,
    PUBLIC_FIELDS,
    EventName,
    LogEvent,
    LogLevel,
    LogSink,
    LogTargetConfig,
)
from arrjanitor.db import models

LOGGER = "arrjanitor.events"
_log = logging.getLogger(LOGGER)
_QUEUE = "log_events"
DROPPED_AGAIN_S = 600.0
_STDLIB = {
    LogLevel.DEBUG: logging.DEBUG,
    LogLevel.INFO: logging.INFO,
    LogLevel.WARNING: logging.WARNING,
    LogLevel.ERROR: logging.ERROR,
}
# keys of audit ``details`` that are fields under the same name, or under another one
_DETAILS = {k: k for k in ("cause", "verb", "kind", "mode", "force_id", "in_advance", "attempt", "held", "entity")} | {
    "from": "status_from",
    "to": "status_to",
    "delete_data": "delete_data",
    "tracker_host": "tracker_host",
    "indexer": "indexer_name",
    "fields": "setting_names",
    "removed": "removed",
    "withdrawn": "withdrawn",
    "known": "known",
    "listed": "listed",
    "missing": "missing",
    "reason": "cause",
    "outcome": "outcome",
}
_WARN = frozenset({"tracker_hold_started", "client_list_held", "approval_withdrawn", "group_aborted"})
_NO_NAMES = frozenset({"action", "candidate_status", "user_decision", "approval_withdrawn", "removal_confirmed"})


class Dispatcher:
    """The remote side: at most one sink, replaced when the settings change."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.sink: LogSink | None = None
        self.config: LogTargetConfig | None = None
        self._reported = 0  # dropped events already told
        self._reported_at: float | None = None

    def use(self, sink: LogSink | None, config: LogTargetConfig | None) -> None:
        with self._lock:
            old, self.sink, self.config = self.sink, sink, config
            self._reported, self._reported_at = 0, None
        if old is not None:
            old.close()

    def note_dropped(self, clock: Callable[[], float] = time.monotonic) -> None:
        """``log_dropped``, in the local log only and at most every ten minutes. Called by the scheduler loop."""
        with self._lock:
            sink = self.sink
            dropped = sink.status().dropped if sink is not None else 0
            n, now = dropped - self._reported, clock()
            if n <= 0 or (self._reported_at is not None and now - self._reported_at < DROPPED_AGAIN_S):
                return
            self._reported, self._reported_at = dropped, now
        text = f"{n} log event(s) could not be sent and were dropped; Activity is complete"
        emit(EventName.LOG_DROPPED, LogLevel.WARNING, text, local=True, count=n)

    def send(self, e: LogEvent) -> None:
        with self._lock:
            sink, config = self.sink, self.config
        if sink is None or config is None or _STDLIB[e.level] < _STDLIB[config.min_level]:
            return
        if not config.include_names:
            e = LogEvent(e.ts, e.level, e.event, e.message, {k: v for k, v in e.fields.items() if k in PUBLIC_FIELDS})
        try:
            sink.submit(e)
        except Exception:  # noqa: BLE001 - a log target must never be noticed by a run
            _log.debug("a log event could not be queued", exc_info=True)


remote = Dispatcher()


class LogLineHandler(logging.Handler):
    """Ordinary log lines of level warning or above become the event ``log``."""

    def emit(self, record: logging.LogRecord) -> None:
        if remote.sink is None or record.name == LOGGER or getattr(record, "no_redact", False):
            return
        if record.name.startswith("arrjanitor.integrations.logs"):
            return
        try:
            from arrjanitor.logging_setup import redact

            kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] is not None else None
            level = LogLevel.ERROR if record.levelno >= logging.ERROR else LogLevel.WARNING
            what = f"{level.value} in {record.name}" + (f": {kind}" if kind else "")
            fields = {"logger": record.name, "error_kind": kind, "detail": redact(record.getMessage())}
            remote.send(LogEvent(datetime.now(UTC), level, EventName.LOG, what, _clean(fields)))
        except Exception:  # noqa: BLE001 - logging must never break the caller
            return


def _clean(fields: Mapping[str, Any]) -> dict[str, Any]:
    unknown = fields.keys() - PUBLIC_FIELDS - PRIVATE_FIELDS
    if unknown:
        raise ValueError(f"unknown log fields {sorted(unknown)}")
    return {k: v for k, v in fields.items() if v is not None and v != [] and v != {}}


def emit(name: EventName, level: LogLevel, message: str, *, local: bool = False, **fields: Any) -> None:
    """``local``: not for the remote target. ``message`` holds no names (SPEC 11.1); what does
    goes into the private fields."""
    e = LogEvent(datetime.now(UTC), level, name, message, _clean(fields))
    _log.log(
        _STDLIB[level],
        "%s",
        e.fields.get("detail") or message,
        extra={"fields": {"event": name.value, **e.fields}},
    )
    if not local:
        remote.send(e)


# --------------------------------------------------------------------------------------- from the Activity log


def _message(e: models.AuditEntry, fields: Mapping[str, Any]) -> str:
    """One sentence without names."""
    event = e.event
    if event not in _NO_NAMES:
        if event == "auth":
            return f"login or account: {e.result}"
        if event in ("run_started", "run_finished", "daily_check"):
            return e.message  # counts and names of the owner's own connections only
        if event.startswith("tracker_hold"):
            return e.message
        return event.replace("_", " ") + (f": {e.result}" if e.result not in (None, "ok") else "")
    who = f"candidate {fields['candidate_id']}" if fields.get("candidate_id") else "a torrent"
    if event == "action":
        act = str(e.action or "action").replace("_", " ")
        return f"{act}, {who}: {e.result}"
    if event == "candidate_status":
        return f"{who}: {fields.get('status_from') or 'new'} -> {fields.get('status_to')}"
    if event == "user_decision":
        return f"{who}: {fields.get('verb')} by {e.actor}"
    return f"{who}: {event.replace('_', ' ')}"


def _level(e: models.AuditEntry) -> LogLevel:
    failed = e.result in ("failed", "aborted", "partial")
    # a "would_remove" that failed: the torrent works again, so the automatic path was wrong about it
    if e.event in ("action", "run_finished", "removal_confirmed") and e.result in ("failed", "aborted"):
        return LogLevel.ERROR
    return LogLevel.WARNING if failed or e.event in _WARN else LogLevel.INFO


def from_audit(entry: models.AuditEntry, extra: Mapping[str, Any]) -> LogEvent | None:
    try:
        name = EventName(entry.event)
    except ValueError:
        return None
    details = entry.details or {}
    fields: dict[str, Any] = {
        "run_id": entry.run_id,
        "actor": entry.actor,
        "result": entry.result,
        "dry_run": entry.dry_run or None,
        "client_id": entry.client_id,
        "client_name": entry.client_name,
        "rule_name": entry.rule_name,
        "action": str(entry.action) if entry.action else None,
        "size_bytes": entry.size_bytes,
        "bytes_freed": entry.bytes_freed,
        "group": entry.group,
        "reason_codes": [str(r["code"]) for r in entry.reasons or () if r.get("code")],
        "torrent_name": entry.torrent_name,
        "torrent_hash": entry.hash,
        "detail": entry.message,
    }
    for k, field in _DETAILS.items():
        if k in details and fields.get(field) is None and isinstance(details[k], str | int | float | bool | list):
            fields[field] = details[k]
    if isinstance(details.get("stats"), dict):
        fields["counts"] = {k: v for k, v in details["stats"].items() if isinstance(v, int) and not isinstance(v, bool)}
    fields.update(extra)
    if name is EventName.AUTH:
        fields.pop("detail")  # may hold a user name typed by a stranger
    fields = _clean(fields)
    return LogEvent(entry.ts or datetime.now(UTC), _level(entry), name, _message(entry, fields), fields)


def queue_audit(db: Session, entry: models.AuditEntry, extra: Mapping[str, Any]) -> None:
    db.info.setdefault(_QUEUE, []).append((entry, dict(extra)))


def _after_commit(session: Session) -> None:
    for entry, extra in session.info.pop(_QUEUE, ()):
        try:
            cand = extra.pop("candidate", None)  # its id is known only now
            e = from_audit(entry, {**extra, "activity_id": _id(entry), "candidate_id": _id(cand)})
        except Exception:  # noqa: BLE001 - the Activity entry is written; its copy in the log must not break anything
            _log.debug("a log event could not be built", exc_info=True)
            continue
        if e is None:
            continue
        _log.log(
            _STDLIB[e.level],
            "%s",
            e.fields.get("detail") or e.message,
            extra={"fields": {"event": e.event.value, **e.fields}},
        )
        remote.send(e)


def _id(row: Any) -> int | None:
    key = inspect(row).identity if row is not None else None
    return key[0] if key else None


def _after_rollback(session: Session) -> None:
    session.info.pop(_QUEUE, None)


sa_event.listen(Session, "after_commit", _after_commit)
sa_event.listen(Session, "after_rollback", _after_rollback)
