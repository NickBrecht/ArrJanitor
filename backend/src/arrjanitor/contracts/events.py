"""Structured log events (SPEC 11.1): names, fields, and what may leave the machine. Stable: a name or a field is never
renamed or given another meaning within 2.x; new ones may be added.

``services.events`` builds ``LogEvent`` objects. ``arrjanitor.integrations.logs`` (Integrations) sends them:
``arrjanitor.integrations.factory.make_log_sink(config: LogTargetConfig) -> LogSink``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class LogLevel(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class EventName(StrEnum):
    APP_STARTED = "app_started"
    APP_STOPPED = "app_stopped"
    RUN_STARTED = "run_started"
    RUN_FINISHED = "run_finished"
    SOURCE_READ = "source_read"  # one instance, client or media server; debug
    SOURCE_FAILED = "source_failed"
    CANDIDATE_STATUS = "candidate_status"
    USER_DECISION = "user_decision"
    APPROVAL_WITHDRAWN = "approval_withdrawn"
    ACTION = "action"  # a removal, pause or label, executed or dry run
    GROUP_ABORTED = "group_aborted"
    REMOVAL_CONFIRMED = "removal_confirmed"
    DAILY_CHECK = "daily_check"
    FORCE = "force"
    TRACKER_HOLD_STARTED = "tracker_hold_started"
    TRACKER_HOLD_ENDED = "tracker_hold_ended"
    CLIENT_LIST_HELD = "client_list_held"
    CLIENT_LIST_ACCEPTED = "client_list_accepted"
    LISTING_CHECK = "listing_check"  # one Prowlarr search for one torrent
    LISTING_CONTRADICTION = "listing_contradiction"  # tracker and site disagree, or agree again
    TRACKER_NOT_CHECKABLE = "tracker_not_checkable"  # its control search failed on three days in a row (SPEC 5.9)
    WOULD_REMOVE = "would_remove"  # "Show only" (SPEC 5.10)
    PROWLARR_FAILED = "prowlarr_failed"
    CONFIG_CHANGED = "config_changed"
    AUTH = "auth"
    LOG_DROPPED = "log_dropped"  # events that could not be sent, counted; local only
    LOG_TEST = "log_test"
    LOG = "log"  # an ordinary log line of level warning or above


# Fields that name what the owner has. Sent to a remote target only with ``LogTargetConfig.include_names``.
PRIVATE_FIELDS = frozenset(
    {"torrent_name", "torrent_hash", "media_title", "replaced_by", "detail", "reasons_text", "query", "tracker_message"}
)
# Every other field that may occur. An event with any other field is a bug (tested).
PUBLIC_FIELDS = frozenset(
    {
        "activity_id", "run_id", "trigger", "mode", "dry_run", "status", "result", "actor", "duration_ms",
        "candidate_id", "candidate_kind", "client_id", "client_name", "source_kind", "source_id", "source_name",
        "tracker_host", "indexer_name", "rule_name", "action", "delete_data", "size_bytes", "bytes_freed",
        "status_from", "status_to", "reason_codes", "cause", "verdict", "count", "group", "force_id", "seeders",
        "counts", "setting_names", "entity", "error_kind", "logger", "timezone", "verb", "kind", "in_advance",
        "attempt", "held", "test_code", "outcome", "removed", "withdrawn", "known", "listed", "missing",
    }
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class LogEvent:
    """Already redacted: no key, password, token, cookie, passkey, URL path or IP address of the owner in any field."""

    ts: datetime
    level: LogLevel
    event: EventName
    message: str  # one sentence built from public fields only: safe to send with or without names
    fields: Mapping[str, object] = field(
        default_factory=dict
    )  # str, int, float, bool, None, or a flat list/map of them


class LogProtocol(StrEnum):
    GELF_UDP = "gelf_udp"
    GELF_TCP = "gelf_tcp"
    SYSLOG_UDP = "syslog_udp"  # RFC 5424
    SYSLOG_TCP = "syslog_tcp"  # RFC 5424 with octet counting (RFC 6587)


@dataclass(frozen=True, slots=True)
class LogTargetConfig:
    protocol: LogProtocol
    host: str
    port: int
    tls: bool = False  # TCP only
    verify_tls: bool = True
    min_level: LogLevel = LogLevel.INFO
    include_names: bool = False  # the sender of the events applies it; a sink never sees a field it must not send


@dataclass(frozen=True, slots=True)
class LogSinkStatus:
    queued: int
    sent: int  # since the start of the app; for UDP: handed to the network
    dropped: int  # queue full, or not deliverable
    last_sent_at: datetime | None
    last_error: str | None  # short, no secrets; None after the next success
    last_error_at: datetime | None


class LogSink(Protocol):
    """Queue, own thread, transport. A slow, dead or wrong target must never be noticed by a run."""

    def submit(self, event: LogEvent) -> None:
        """Returns at once and never raises. When the queue (10,000 events) is full the oldest event is dropped."""
        ...

    def status(self) -> LogSinkStatus: ...

    def send_test(self, event: LogEvent, timeout_s: float = 5.0) -> str | None:
        """Sends one event outside the queue; None = handed over, else what went wrong. UDP cannot tell whether it
        arrived, and the API says so."""
        ...

    def close(self, timeout_s: float = 2.0) -> None:
        """Sends what is queued for at most ``timeout_s``, then gives up."""
        ...


__all__ = [
    "PRIVATE_FIELDS",
    "PUBLIC_FIELDS",
    "EventName",
    "LogEvent",
    "LogLevel",
    "LogProtocol",
    "LogSink",
    "LogSinkStatus",
    "LogTargetConfig",
]
