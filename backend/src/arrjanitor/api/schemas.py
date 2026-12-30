"""Pydantic request/response models for /api/v1. This module IS the API contract (with routes/*).

Conventions: snake_case JSON, ints for ids, bytes for sizes, ISO-8601 UTC datetimes ("...Z"),
secrets always returned as MASK (or null when unset). PATCH bodies are partial: omitted field = unchanged;
a secret equal to MASK = unchanged.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Generic, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator

from arrjanitor.contracts.engine import FORCE_MAX_TORRENTS, UnmetUnit
from arrjanitor.contracts.events import LogLevel, LogProtocol
from arrjanitor.contracts.models import (
    ActionStatus,
    ArrKind,
    CandidateKind,
    ClientKind,
    CrossSeedPolicy,
    DataChoice,
    DecisionStatus,
    ExclusionKind,
    MediaServerKind,
    MediaStatus,
    MediaType,
    MessageMeaning,
    Mode,
    ReasonCode,
    RuleAction,
    SeedRequirement,
    TorrentState,
    TrackerClass,
    TrackerState,
)
from arrjanitor.contracts.prowlarr import ListingCause, ListingVerdict

MASK = "********"

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Url = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512, pattern=r"^https?://")]
Secret = Annotated[str, StringConstraints(min_length=1, max_length=255)]
T = TypeVar("T")


class Model(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


# ------------------------------------------------------------------------------------------ common


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "validation_error"  # 422
    SECRET_REQUIRED = "secret_required"  # noqa: S105 - 422 URL host/port/scheme changed: re-enter the API key / password
    UNAUTHORIZED = "unauthorized"  # 401 no/invalid credentials
    SETUP_REQUIRED = "setup_required"  # 401 no admin yet; call POST /auth/setup
    SETUP_TOKEN_INVALID = "setup_token_invalid"  # noqa: S105 - 401 POST /auth/setup without the one-time token
    INVALID_HOST = "invalid_host"  # 400 Host header not allowed (ARRJANITOR_ALLOWED_HOSTS); sent by middleware
    CSRF_FAILED = "csrf_failed"  # 403 cookie auth without valid X-CSRF-Token on unsafe method
    FORBIDDEN = "forbidden"  # 403
    NOT_FOUND = "not_found"  # 404
    CONFLICT = "conflict"  # 409 duplicate name, run already running, setup already done, default rule
    RATE_LIMITED = "rate_limited"  # 429 too many failed logins
    NOT_IMPLEMENTED = "not_implemented"  # 501 (phase-0 stubs only)
    INTERNAL = "internal_error"  # 500


class ErrorDetail(Model):
    code: ErrorCode
    message: str
    details: list[dict[str, Any]] | dict[str, Any] | None = None


class ErrorResponse(Model):
    error: ErrorDetail


class Page(Model, Generic[T]):
    items: list[T]
    total: int
    page: int  # 1-based
    page_size: int


class ReasonOut(Model):
    code: ReasonCode
    message: str


class TestResultOut(Model):
    ok: bool
    message: str
    version: str | None = None


# -------------------------------------------------------------------------------------- system/auth


class HealthOut(Model):
    status: str = "ok"  # "ok" | "degraded" (db unreachable)
    version: str


class SystemStatusOut(Model):
    version: str
    started_at: datetime
    db_revision: str | None
    python_version: str
    setup_required: bool
    timezone: str = "UTC"  # IANA name from the TZ variable; the daily check runs by this clock


class AuthStateOut(Model):
    setup_required: bool
    authenticated: bool
    username: str | None = None
    method: str | None = None  # "session" | "api_key"
    csrf_token: str | None = None  # present for session auth; send as X-CSRF-Token on unsafe methods


class SetupIn(Model):
    # one-time token from the container log ("Setup token: ...") or <config>/setup-token
    setup_token: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=8, max_length=256)]


class LoginIn(Model):
    username: str
    password: str


class SessionOut(Model):
    username: str
    csrf_token: str
    expires_at: datetime


class PasswordChangeIn(Model):
    current_password: str
    new_password: Annotated[str, StringConstraints(min_length=8, max_length=256)]


# ---------------------------------------------------------------------------------------- settings


class UnregisteredAuto(StrEnum):
    """SPEC 5.10. 2.1.0-rc.1 cannot remove by itself; "on" follows in a later version."""

    OFF = "off"
    SHOW_ONLY = "show_only"  # say which ones would be removed, remove none


class SettingsOut(Model):
    mode: Mode
    scheduler_enabled: bool
    scan_interval_minutes: int  # full scans, while full_scan_daily is off
    # SPEC 7.1: one full scan a day at daily_check_time, together with the daily check
    full_scan_daily: bool = False
    # SPEC 7.1: look at what is already identified, without asking Sonarr, Radarr or Plex, and without ever removing
    recheck_enabled: bool = False
    recheck_interval_minutes: int = 180
    max_actions_per_run: int
    cross_seed_policy: CrossSeedPolicy
    # SPEC 6.4: same-client cross-seeds in other directories are hardlinks or copies, never symlinks. Default false
    # keeps such data (a symlink cross-seed would break); true lets it be deleted (space may not be freed).
    cross_seeds_use_hardlinks: bool
    # SPEC 5.6: torrents no arr grabbed can become candidates when every media file is proven by superseded
    # arr-grabbed torrents; data groups are removed together. Default false (behaviour as 2.0.0-rc.1).
    clean_cross_seeds: bool
    # SPEC 5.7: torrents that their tracker says it removed become candidates (kind "unregistered"). Each one needs
    # the owner's own approval, also in automatic mode; report mode only lists them. Default false.
    clean_unregistered: bool = False
    unregistered_min_scans: int = 3  # consecutive successful scans that must all see it
    unregistered_min_hours: int = 48  # and the time since the first of them
    # SPEC 5.7 U5: torrents held because of a suspected outage are let go after so many days of the same answer. Off
    # (default): they stay held until the tracker is fine again or the owner releases them, never by time alone
    outage_hold_expires: bool = False
    outage_hold_days: int = 14
    unregistered_auto: UnregisteredAuto = UnregisteredAuto.OFF  # SPEC 5.10; needs clean_unregistered and Prowlarr
    # SPEC 6.9: torrents with ``rare_max_seeders`` seeders or fewer, OURSELVES INCLUDED, or with an unknown number, need
    # an approval in automatic mode, too. A rule can have its own limit, also while this is off
    protect_rare: bool = False
    rare_max_seeders: int = 3
    # SPEC 6.7: once a day, remove what was approved in advance and is ready by then; idle without such approvals
    daily_check_enabled: bool = True
    daily_check_time: str = "04:00"  # HH:MM in the time zone of the app (SystemStatusOut.timezone)
    session_ttl_hours: int
    file_fetch_batch_size: int  # torrents per fetch_files call (1-100)
    file_fetch_pause_ms: int  # pause between calls
    file_fetch_max_batches: int  # calls per client per run while indexing (first runs warm the cache)
    api_key: str  # always MASK


class SettingsPatch(Model):
    mode: Mode | None = None
    scheduler_enabled: bool | None = None
    scan_interval_minutes: Annotated[int, Field(ge=5, le=10080)] | None = None
    full_scan_daily: bool | None = None
    recheck_enabled: bool | None = None
    recheck_interval_minutes: Annotated[int, Field(ge=30, le=1440)] | None = None
    max_actions_per_run: Annotated[int, Field(ge=0, le=1000)] | None = None
    cross_seed_policy: CrossSeedPolicy | None = None
    cross_seeds_use_hardlinks: bool | None = None
    clean_cross_seeds: bool | None = None
    clean_unregistered: bool | None = None
    unregistered_min_scans: Annotated[int, Field(ge=2, le=100)] | None = None
    unregistered_min_hours: Annotated[int, Field(ge=1, le=720)] | None = None
    outage_hold_expires: bool | None = None
    outage_hold_days: Annotated[int, Field(ge=2, le=365)] | None = None
    unregistered_auto: UnregisteredAuto | None = None
    protect_rare: bool | None = None
    rare_max_seeders: Annotated[int, Field(ge=1, le=1000)] | None = None
    daily_check_enabled: bool | None = None
    daily_check_time: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")] | None = None
    session_ttl_hours: Annotated[int, Field(ge=1, le=8760)] | None = None
    file_fetch_batch_size: Annotated[int, Field(ge=1, le=100)] | None = None
    file_fetch_pause_ms: Annotated[int, Field(ge=0, le=10000)] | None = None
    file_fetch_max_batches: Annotated[int, Field(ge=1, le=1000)] | None = None


SETTINGS_DEFAULTS: dict[str, Any] = {
    "mode": Mode.REPORT.value,
    "scheduler_enabled": True,
    "scan_interval_minutes": 60,
    "full_scan_daily": False,  # SPEC 7.1 S5: what an installation from before 2.1 gets
    "recheck_enabled": False,
    "recheck_interval_minutes": 180,
    "max_actions_per_run": 10,
    "cross_seed_policy": CrossSeedPolicy.REMOVE_TORRENT_ONLY.value,
    "cross_seeds_use_hardlinks": False,  # protective (SPEC 6.4 possible linked copies)
    "clean_cross_seeds": False,  # SPEC 5.6 superseded cross-seeds, opt-in
    "clean_unregistered": False,  # SPEC 5.7 torrents the tracker removed, opt-in
    "unregistered_min_scans": 3,
    "unregistered_min_hours": 48,
    "outage_hold_expires": False,  # SPEC 5.7 U5
    "outage_hold_days": 14,
    "unregistered_auto": UnregisteredAuto.OFF.value,  # SPEC 5.10
    "protect_rare": False,  # SPEC 6.9
    "rare_max_seeders": 3,
    "daily_check_enabled": True,
    "daily_check_time": "04:00",
    "session_ttl_hours": 720,
    # file-list indexing (SPEC 4.4): sequential batches with a pause, budget per client per run
    "file_fetch_batch_size": 100,
    "file_fetch_pause_ms": 250,
    "file_fetch_max_batches": 10,
}


# SPEC 7.1 S5: only for a new installation
NEW_INSTALLATION: dict[str, Any] = {"full_scan_daily": True, "recheck_enabled": True}


class ApiKeyOut(Model):
    api_key: str  # plaintext; returned ONLY by POST /settings/api-key/regenerate


# --------------------------------------------------------------------------------------- instances


class InstanceIn(Model):
    name: Name
    kind: ArrKind
    url: Url
    api_key: Secret
    enabled: bool = True
    verify_tls: bool = True
    timeout_s: Annotated[float, Field(ge=1, le=300)] = 30.0


class InstancePatch(Model):
    name: Name | None = None
    url: Url | None = None
    api_key: Secret | None = None  # MASK or omitted = unchanged
    enabled: bool | None = None
    verify_tls: bool | None = None
    timeout_s: Annotated[float, Field(ge=1, le=300)] | None = None


class InstanceTestIn(InstanceIn):
    id: int | None = None  # when editing: api_key == MASK means "use the stored key of this id"


class InstanceOut(Model):
    id: int
    name: str
    kind: ArrKind
    url: str
    api_key: str  # MASK
    enabled: bool
    verify_tls: bool
    timeout_s: float
    created_at: datetime
    updated_at: datetime
    last_sync_at: datetime | None
    last_error: str | None


# ----------------------------------------------------------------------------------------- Prowlarr (SPEC 5.9)


class ProwlarrIn(Model):
    """There is at most one Prowlarr. PUT creates or replaces it."""

    url: Url
    api_key: Secret  # MASK = unchanged (only while host, port and scheme stay the same)
    enabled: bool = True
    verify_tls: bool = True
    timeout_s: Annotated[float, Field(ge=1, le=300)] = 30.0
    searches_per_day: Annotated[int, Field(ge=2, le=500)] = 10  # per indexer in 24 hours, control searches included


class ProwlarrOut(Model):
    url: str
    api_key: str  # MASK
    enabled: bool
    verify_tls: bool
    timeout_s: float
    searches_per_day: int
    created_at: datetime
    updated_at: datetime
    last_ok_at: datetime | None
    last_error: str | None  # it never stops a scan; unregistered torrents are then handled as without Prowlarr


class IndexerOut(Model):
    id: int
    name: str
    enabled: bool
    healthy: bool
    problem: str | None
    hosts: list[str]
    searches_24h: int  # by ArrJanitor


class PairState(StrEnum):
    NONE = "none"  # no indexer: nothing is searched for this tracker
    SUGGESTED = "suggested"  # same domain; not used until the owner confirms it
    CONFIRMED = "confirmed"  # by the owner
    PROVEN = "proven"  # a torrent of this tracker was found there by its info hash


class PairOut(Model):
    """Which indexer shows the site of a tracker. One entry per tracker host of the current torrents."""

    tracker_host: str
    torrents: int
    indexer_id: int | None
    indexer_name: str | None  # also when the indexer is gone from Prowlarr
    state: PairState
    problem: str | None = None  # e.g. "the indexer no longer exists", "the last control search failed"
    last_checked_at: datetime | None = None
    # its control search failed on three days in a row: no torrent of this tracker gets an answer, except when it is
    # found. ``problem`` says why
    cannot_check: bool = False
    failing_since: datetime | None = None  # first failed control since the last good one


class PairIn(Model):
    indexer_id: int | None  # null = none, also declines a suggestion


class PairTestOut(Model):
    """A control search for a working torrent of the tracker (counts towards the daily limit)."""

    ok: bool
    by_hash: bool
    message: str


class ListingCheckOut(Model):
    checked_at: datetime
    verdict: ListingVerdict
    cause: ListingCause | None  # set for "no_answer"
    indexer_name: str
    message: str  # one plain sentence, ready to show


class ListingOut(Model):
    """What the tracker's own site shows, according to Prowlarr (SPEC 5.9)."""

    checks: list[ListingCheckOut]  # of the current streak, newest first, at most 10
    contradicts: bool  # "listed": it is held back, because tracker and site disagree
    next_check_at: datetime | None


class AutoRemovalOut(Model):
    """SPEC 5.10 "Show only": would automatic mode remove it without asking?"""

    ready: bool
    reasons: list[ReasonOut]  # why not
    message: str  # one plain sentence
    since: datetime | None  # when it became ready
    # when its site was searched and did not list it, as far as that counts: none, one, or the first and the latest
    confirmed_at: list[datetime] = []


class WouldRemoveOutcome(StrEnum):
    """What became of a torrent after automatic mode would have removed it."""

    STILL_DELETED = "still_deleted"  # its tracker still says so
    REMOVED = "removed"  # ArrJanitor removed it, on the owner's approval or by its rule
    WORKING_AGAIN = "working_again"  # the tracker accepted it later: removing it would have been WRONG. Stays for good
    LISTED_AGAIN = "listed_again"  # found on the tracker's site later; it may still turn into "working_again"
    LEFT_CLIENT = "left_client"  # it left the client without ArrJanitor


class WouldRemoveEvidence(Model):
    at: datetime
    indexer: str
    results: int
    same_title: int


class WouldRemoveOut(Model):
    id: int
    candidate_id: int | None  # null when ArrJanitor no longer knows the torrent
    client_name: str
    hash: str
    name: str
    size_bytes: int
    tracker_host: str | None
    tracker_message: str
    reported_since: datetime | None
    first_at: datetime  # when it would have been removed
    evidence: list[WouldRemoveEvidence]  # the searches that did not find it
    outcome: WouldRemoveOutcome
    outcome_at: datetime
    message: str  # one plain sentence


class WouldRemovePage(Model):
    """SPEC 5.10 A2: the record from which the owner decides whether to trust the automatic path."""

    items: list[WouldRemoveOut]  # wrong ones first, then the newest
    total: int
    page: int
    page_size: int
    totals: dict[WouldRemoveOutcome, int]  # of all records, whatever the filter
    wrong: int  # = totals.working_again
    since: datetime | None  # first record


# -------------------------------------------------------------------------------- logging (SPEC 11.1)


class LogTargetOut(Model):
    enabled: bool = False
    protocol: LogProtocol = LogProtocol.GELF_UDP
    host: str = ""
    port: int = 12201
    tls: bool = False
    verify_tls: bool = True
    min_level: LogLevel = LogLevel.INFO
    include_names: bool = False  # torrent names, hashes and titles are sent only when true


class LogStatusOut(Model):
    queued: int
    sent: int
    dropped: int
    last_sent_at: datetime | None
    last_error: str | None
    last_error_at: datetime | None


class LoggingOut(Model):
    local_format: str  # "text" | "json", from ARRJANITOR_LOG_FORMAT
    local_level: str
    remote: LogTargetOut
    status: LogStatusOut | None  # null while nothing is sent


class LoggingPatch(Model):
    enabled: bool | None = None  # true needs a host
    protocol: LogProtocol | None = None
    host: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None
    port: Annotated[int, Field(ge=1, le=65535)] | None = None
    tls: bool | None = None  # 422 with a UDP protocol
    verify_tls: bool | None = None
    min_level: LogLevel | None = None
    include_names: bool | None = None


class LogTestOut(Model):
    ok: bool
    code: str | None = None  # to search for on the log server; also in the message. null when nothing was sent
    message: str  # for UDP: sent, but whether it arrived can only be seen on the other side


# -------------------------------------------------------------------------------- download clients


class ClientIn(Model):
    name: Name
    kind: ClientKind
    url: Url
    username: Annotated[str, StringConstraints(max_length=255)] | None = None
    password: Secret | None = None
    enabled: bool = True
    verify_tls: bool = True
    timeout_s: Annotated[float, Field(ge=1, le=300)] = 30.0


class ClientPatch(Model):
    name: Name | None = None
    url: Url | None = None
    username: Annotated[str, StringConstraints(max_length=255)] | None = None  # "" clears
    password: Annotated[str, StringConstraints(max_length=255)] | None = None  # MASK = unchanged, "" clears
    enabled: bool | None = None
    verify_tls: bool | None = None
    timeout_s: Annotated[float, Field(ge=1, le=300)] | None = None


class ClientTestIn(ClientIn):
    id: int | None = None  # password == MASK means "use the stored password of this id"


class ClientListHoldReason(StrEnum):
    EMPTY = "list_empty"  # no torrents listed although some were known
    DROPPED = "list_dropped"  # many known torrents missing at once
    DAEMON_CHANGED = "daemon_changed"  # Deluge: the Web UI is connected to another daemon than before
    # the list kept changing while ArrJanitor was about to act; clears by itself, cannot be accepted
    UNSTABLE = "list_unstable"


class ClientListHoldOut(Model):
    """SPEC 4.6: the client's last torrent list was not trusted. Runs are partial (nothing acts) until a later list
    is complete again, or the owner accepts the new count (POST /download-clients/{id}/accept-list)."""

    reason: ClientListHoldReason
    known: int  # torrents expected (seen before and not removed by ArrJanitor)
    listed: int  # torrents in the list that was not trusted
    missing: int  # expected ones that were not in it
    since: datetime  # first run that held this client's list
    last_seen_at: datetime  # latest run that held it
    can_accept: bool  # false for list_unstable
    accepted: bool = False  # the owner accepted ``listed``; takes effect with the next scan


class ClientAcceptListIn(Model):
    """The owner confirms that the torrents are really gone. ``listed`` repeats ``list_hold.listed`` as shown."""

    listed: Annotated[int, Field(ge=0)]


class ClientOut(Model):
    id: int
    name: str
    kind: ClientKind
    url: str
    username: str | None
    password: str | None  # MASK if set, null if not set
    enabled: bool
    verify_tls: bool
    timeout_s: float
    created_at: datetime
    updated_at: datetime
    last_sync_at: datetime | None
    last_error: str | None
    # file-list index (SPEC 4.4): torrents of the last snapshot with a known file list / all torrents
    file_lists_indexed: int = 0
    file_lists_total: int = 0
    list_hold: ClientListHoldOut | None = None  # SPEC 4.6; null while the list is trusted


# ------------------------------------------------------------------------------------ media servers

AbsPath = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024, pattern=r"^/")]


class PathMappingIn(Model):
    """Media-server path prefix -> arr path prefix. Both absolute POSIX paths; trailing slashes are dropped."""

    server_prefix: AbsPath
    arr_prefix: AbsPath


class MediaServerIn(Model):
    name: Name
    kind: MediaServerKind = MediaServerKind.PLEX
    url: Url
    token: Secret  # Plex X-Plex-Token
    path_mappings: Annotated[list[PathMappingIn], Field(max_length=20)] = []
    enabled: bool = True
    verify_tls: bool = True
    timeout_s: Annotated[float, Field(ge=1, le=600)] = 60.0


class MediaServerPatch(Model):
    name: Name | None = None
    url: Url | None = None
    token: Secret | None = None  # MASK or omitted = unchanged; required when the URL origin changes
    path_mappings: Annotated[list[PathMappingIn], Field(max_length=20)] | None = None  # replaces the list
    enabled: bool | None = None
    verify_tls: bool | None = None
    timeout_s: Annotated[float, Field(ge=1, le=600)] | None = None


class MediaServerTestIn(MediaServerIn):
    id: int | None = None  # token == MASK means "use the stored token of this id" (same origin only)


class PathMappingOut(Model):
    server_prefix: str
    arr_prefix: str


class MediaServerOut(Model):
    id: int
    name: str
    kind: MediaServerKind
    url: str
    token: str  # MASK
    path_mappings: list[PathMappingOut]
    enabled: bool
    verify_tls: bool
    timeout_s: float
    created_at: datetime
    updated_at: datetime
    last_sync_at: datetime | None
    last_error: str | None
    last_file_count: int | None  # files listed by the last successful read


# ------------------------------------------------------------------------------------------- rules

TrackerPattern = Annotated[
    str,
    BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),  # lowercase before the pattern
    StringConstraints(
        min_length=1,
        max_length=255,
        pattern=r"^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$",
    ),
]


# SPEC 6.9: null = the global setting, 0 = no protection for this rule, n = rare with n seeders or fewer (ourselves
# included), whatever the global setting says
RareLimit = Annotated[int, Field(ge=0, le=1000)]


class RuleIn(Model):
    name: Name
    enabled: bool = True
    priority: Annotated[int, Field(ge=0, le=10000)] = 100
    tracker_patterns: Annotated[list[TrackerPattern], Field(min_length=1, max_length=50)]
    min_seed_time_hours: Annotated[float, Field(ge=0)] | None = None
    min_ratio: Annotated[float, Field(ge=0)] | None = None
    seed_requirement: SeedRequirement = SeedRequirement.ALL
    grace_hours: Annotated[float, Field(ge=0)] = 96.0
    rare_max_seeders: RareLimit | None = None
    action: RuleAction = RuleAction.REMOVE_WITH_DATA
    action_tag: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None


class RulePatch(Model):
    """For the default rule: tracker_patterns must stay empty and enabled must stay true (409 otherwise)."""

    name: Name | None = None
    enabled: bool | None = None
    priority: Annotated[int, Field(ge=0, le=10000)] | None = None
    tracker_patterns: Annotated[list[TrackerPattern], Field(max_length=50)] | None = None
    min_seed_time_hours: Annotated[float, Field(ge=0)] | None = None  # send null explicitly to clear
    min_ratio: Annotated[float, Field(ge=0)] | None = None  # send null explicitly to clear
    seed_requirement: SeedRequirement | None = None
    grace_hours: Annotated[float, Field(ge=0)] | None = None
    rare_max_seeders: RareLimit | None = None  # send null explicitly to go back to the global setting
    action: RuleAction | None = None
    action_tag: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None


class RuleOut(Model):
    id: int
    name: str
    is_default: bool
    enabled: bool
    priority: int
    tracker_patterns: list[str]
    min_seed_time_hours: float | None
    min_ratio: float | None
    seed_requirement: SeedRequirement
    grace_hours: float
    rare_max_seeders: int | None = None
    action: RuleAction
    action_tag: str | None
    created_at: datetime
    updated_at: datetime


DEFAULT_RULE: dict[str, Any] = {
    "name": "Default",
    "is_default": True,
    "enabled": True,
    "priority": 10000,
    "tracker_patterns": [],
    "min_seed_time_hours": 14 * 24.0,
    "min_ratio": 1.0,
    "seed_requirement": SeedRequirement.ANY.value,
    "grace_hours": 96.0,
    "action": RuleAction.REMOVE_WITH_DATA.value,
    "action_tag": None,
}


class ExclusionIn(Model):
    kind: ExclusionKind
    value: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=255)]
    note: Annotated[str, StringConstraints(max_length=255)] | None = None


class ExclusionOut(Model):
    id: int
    kind: ExclusionKind
    value: str
    note: str | None
    created_at: datetime


# -------------------------------------------------------------------------------------------- runs


class RunTrigger(StrEnum):
    SCHEDULED = "scheduled"
    MANUAL = "manual"
    APPLY = "apply"  # started by approving candidates in manual mode
    DAILY_CHECK = "daily_check"  # SPEC 6.7: removes what was approved in advance
    FORCE = "force"  # SPEC 6.8: the owner forced named torrents; acts on nothing else
    RECHECK = "recheck"  # SPEC 7.1: known torrents only, no Sonarr, Radarr or Plex; never removes


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"  # some source failed; no actions were executed (SPEC 6.7)
    FAILED = "failed"


class RunIn(Model):
    dry_run: bool = False  # true: plan as the current mode would, execute nothing, audit as dry_run


class RunGroupMemberOut(Model):
    client_id: int
    hash: str
    name: str
    action: RuleAction
    delete_data: bool  # false for a member whose data a later member deletes (SPEC 5.6 X11)
    result: ActionStatus
    error: str | None = None


class RunGroupOut(Model):
    """SPEC 5.6 X10/X11: actions planned together because the torrents share data; members in execution order."""

    group: str  # PlannedAction.group; also AuditOut.group of each member's action entry
    result: str  # "dry_run" | "ok" | "aborted" (a member failed or was not attempted; the rest stopped)
    cause: str | None = None  # for "aborted": the first member that failed and why
    members: list[RunGroupMemberOut]


class TrackerHoldOut(Model):
    """SPEC 5.7 U5: a tracker whose unregistered torrents are held back because too many of them turned up at once."""

    tracker_host: str
    # "unhealthy" (the tracker has problems, U5b) | "share" (most of the tracker's torrents) | "burst" (many started
    # together)
    kind: str
    unregistered: int
    total: int
    held: int  # torrents held back now (without the ones the owner released)
    since: datetime
    until: datetime | None  # when the last one is let go by time (outage_hold_expires); null: not by time alone
    can_release: bool = True  # false for "unhealthy" (it ends when the tracker works again) and once released
    released: bool = False  # the owner released it; the numbers stay as they were until the next scan


class RunStats(Model):
    torrents_seen: int = 0
    arr_grabbed: int = 0  # torrents whose hash was grabbed by an enabled instance (cross-seeds never count)
    cross_seeds: int = (
        0  # not-grabbed torrents matched to arr-grabbed ones (SPEC 5.6; 0 while clean_cross_seeds is off)
    )
    superseded: int = 0
    waiting: int = 0
    eligible: int = 0
    actions_planned: int = 0
    actions_ok: int = 0
    actions_failed: int = 0
    actions_aborted: int = 0  # not attempted: an earlier failure stopped its client or its data group (SPEC 5.6 X11)
    actions_dry_run: int = 0
    bytes_reclaimable: int = 0  # sum reclaimable_bytes of superseded and unregistered torrents
    bytes_freed: int = 0
    # false for partial runs: detection was not trustworthy, counts above are not a statement about the library
    evaluated: bool = True
    kept_by_media_server: int = 0  # arr says replaced, a media server still lists it (headline still_in_media_server)
    waiting_for_indexing: int = 0  # eligible data-deleting candidates held back by FILE_LISTS_INCOMPLETE (SPEC 4.4)
    groups: list[RunGroupOut] = []  # data groups this run executed or dry-ran (SPEC 5.6), in plan order
    groups_aborted: int = 0
    removals_unconfirmed: int = 0  # removed, but the client could not be read again to confirm it (SPEC 7 step 6)
    removed_in_advance: int = 0  # actions_ok of candidates approved in advance (SPEC 6.7)
    approvals_withdrawn: int = 0  # advance approvals this run withdrew
    forced: int = 0  # actions_ok of a forced removal (SPEC 6.8)
    listing_checks: int = 0  # torrents looked up through Prowlarr in this run (SPEC 5.9)
    listing_no_answer: int = 0  # of them without a usable answer
    would_remove: int = 0  # unregistered torrents that automatic mode would remove without asking (SPEC 5.10)
    prowlarr_error: str | None = None  # it could not be asked; the run is not affected
    unregistered: int = 0  # candidates of kind "unregistered" in this run (SPEC 5.7; not part of ``superseded``)
    tracker_holds: list[TrackerHoldOut] = []  # SPEC 5.7 U5


class SourceFailureOut(Model):
    source_kind: str  # "arr" | "client" | "media_server"
    source_id: int
    name: str
    error: str
    code: str | None = None  # a ClientListHoldReason (SPEC 4.6); null for every other failure


class RunOut(Model):
    id: int
    trigger: RunTrigger
    mode: Mode
    dry_run: bool
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None
    stats: RunStats
    failures: list[SourceFailureOut]
    error: str | None


# -------------------------------------------------------------------------------- torrents/candidates


class MediaOut(Model):
    instance_id: int
    media_type: MediaType
    media_id: int
    title: str
    status: MediaStatus
    imported_at: datetime
    replaced_at: datetime | None
    replaced_by_download_id: str | None
    replaced_by_title: str | None = None  # release name of the replacing import (arr history sourceTitle)


class CrossSeedParentOut(Model):
    """SPEC 5.6: an arr-grabbed torrent whose media files a cross-seed matches."""

    client_id: int
    client_name: str
    hash: str
    name: str
    present: bool  # false = removed from the client; the stored link still proves the cross-seed (X6)
    superseded: bool  # this run's verdict for the parent


class TrackerStatusOut(Model):
    """SPEC 5.7. ``message`` is sanitised: URLs, addresses and keys are replaced before it is stored."""

    host: str | None
    state: TrackerState
    message: str
    tracker_class: TrackerClass


class TorrentOut(Model):
    client_id: int
    client_name: str
    hash: str
    name: str
    size_bytes: int
    state: TorrentState
    progress: float
    save_path: str
    content_path: str
    added_at: datetime | None
    completed_at: datetime | None
    seeding_time_s: int | None
    ratio: float | None
    tracker_hosts: list[str]  # never full announce URLs
    category: str | None
    tags: list[str]
    arr_instance_ids: list[int]
    superseded: bool
    superseded_at: datetime | None
    headline_reason: ReasonCode
    reasons: list[ReasonOut]
    candidate_id: int | None
    last_seen_at: datetime
    is_cross_seed: bool = False  # SPEC 5.6
    # SPEC 4.4: the client gave no usable file list (text names the problem, never a file name); its data is kept
    file_list_problem: str | None = None
    # SPEC 4.4: files in the last list whose size the client did not report (protective: the data is treated as
    # possibly shared and cannot prove a cross-seed); the list is fetched again every scan until they are known
    file_sizes_unknown: int = 0
    cross_seed_parents: list[CrossSeedParentOut] = []
    tracker_status: list[TrackerStatusOut] = []  # SPEC 5.7; [] while clean_unregistered is off or nothing was read
    tracker_count: int | None = None  # trackers configured on the torrent, when the client says
    seeders: int | None = None  # SPEC 6.9: in the whole swarm, ourselves included; null = unknown


class CandidateStatus(StrEnum):
    WAITING = "waiting"  # superseded, safety rules not met yet
    ELIGIBLE = "eligible"  # report mode: would be acted on
    PENDING_APPROVAL = "pending_approval"  # manual mode: eligible, awaiting approve/skip/exclude
    APPROVED = "approved"  # manual mode: will be executed by the next run if still eligible
    SKIPPED = "skipped"  # user chose not to act; stays until reset
    EXCLUDED = "excluded"  # hash exclusion created
    DONE = "done"  # action executed OK (terminal)
    FAILED = "failed"  # last execution failed; re-planned next run if still eligible
    GONE = "gone"  # torrent disappeared from the client without our action (terminal)
    # was a candidate, no longer is: file re-imported, or (kind "unregistered") the tracker lists it again
    NOT_SUPERSEDED = "not_superseded"
    KEPT = "kept"  # superseded but permanently blocked (label exclusion, cross-seed skip)


class MediaServerMatchOut(Model):
    item_key: str
    item_title: str
    library: str
    server_path: str
    match: str  # "path" | "name_size"


class MediaServerCheckOut(Model):
    server_id: int
    server_name: str
    listed: bool
    matches: list[MediaServerMatchOut]


class ApprovalCause(StrEnum):
    """Why an approval was withdrawn (values of ApprovalRevokedOut.cause; tolerate unknown ones)."""

    MORE_DESTRUCTIVE = "more_destructive"
    OTHER_KIND = "other_kind"
    VANISHED_SHARER = "vanished_sharer"
    TRACKER_HOLD = "tracker_hold"
    # only for approvals in advance (SPEC 6.7):
    TRACKER_UNHEALTHY = "tracker_unhealthy"
    NO_LONGER_CANDIDATE = "no_longer_candidate"  # not superseded any more, or its tracker lists it again
    KEPT = "kept"  # an exclusion or the cross-seed policy keeps it now
    MORE_UNACCOUNTED_FILES = "more_unaccounted_files"  # never-imported videos that were not shown before
    RETURNED = "returned"  # it left the client and came back
    BECAME_RARE = "became_rare"  # SPEC 6.9: it is rare now and was not when it was approved
    # SPEC 5.9, also for ordinary approvals: the tracker's site still lists it
    STILL_LISTED = "still_listed"


class ApprovalRevokedOut(Model):
    at: datetime  # when the run returned the approval to pending_approval
    from_action: RuleAction | None  # action the owner had approved
    to_action: RuleAction | None  # more destructive action it would now take; null for "vanished_sharer"
    # "more_destructive" | "vanished_sharer" (a torrent with the same data left the client's list, SPEC 6.4c) |
    # "other_kind" (it was approved as superseded and is now unregistered, or the other way round) |
    # "tracker_hold" (its tracker has problems or reported too many torrents at once, SPEC 5.7 U5b)
    cause: str = "more_destructive"
    in_advance: bool = False  # it was an approval in advance (SPEC 6.7)
    message: str = ""  # one plain sentence, ready to show


class DataGroupMemberOut(Model):
    """SPEC 5.6 X9: another torrent whose data must be removed in the same run as this candidate's."""

    client_id: int
    client_name: str
    hash: str
    name: str  # candidate or snapshot name; "" when neither is known any more
    candidate_id: int | None  # null when the member is not a candidate (not superseded)
    status: CandidateStatus | None  # the member's candidate status; null when it is not a candidate
    eligible_at: datetime | None  # the member's own estimate
    waits_for: bool  # the group waits for this member to meet its own rules
    present: bool  # in the latest snapshot of its client


class UnreadSharerOut(Model):
    """SPEC 6.4b: a last-seen torrent of a client not read in the run (disabled or removed) that may use the data."""

    client_id: int  # the client's id when disabled; minus its former id when removed
    client_name: str
    hash: str
    name: str
    reason: str  # "disabled" | "removed"
    last_seen_at: datetime | None = None  # when its client was last read (newest last-seen time of its torrents)


class SharedTorrentRef(Model):
    client_id: int
    client_name: str
    hash: str


class SharedMemberOut(Model):
    candidate_id: int | None
    client_id: int
    client_name: str
    hash: str
    name: str
    status: CandidateStatus | None


class UnregisteredOut(Model):
    """SPEC 5.7: what the tracker says about this candidate, and what may happen to its data."""

    tracker_host: str | None
    message: str  # sanitised
    since: datetime  # first scan of the current uninterrupted streak
    scans: int  # successful scans that saw it
    required_scans: int
    confirmed_from: datetime  # ``since`` plus the minimum time; the required scans apply as well
    data_choice: DataChoice | None  # null for a candidate of kind "superseded": its rule decides
    # the owner's choice stored with the approval; null = the default of ``data_choice``
    delete_data_chosen: bool | None = None


class VanishedSharerOut(Model):
    """SPEC 6.4c: a torrent with the same data that recently left its client's list; data deletes wait for a day."""

    client_id: int
    client_name: str
    hash: str
    name: str
    last_seen_at: datetime
    hold_until: datetime


class NoteCode(StrEnum):
    SEEDING_CLOCK_RESET = "seeding_clock_reset"  # the client's seeding time looks restarted (SPEC 8.9)


class AdvanceApprovalOut(Model):
    """SPEC 6.7: approved before it was ready. Only the daily check removes it."""

    approved_by: str
    approved_at: datetime
    action: RuleAction  # what was approved; the approval covers this or less
    delete_data: bool
    unaccounted_files: int  # as shown when it was approved
    rare: bool = False  # as shown when it was approved (SPEC 6.9)
    ready_at_when_approved: datetime | None  # compare with ``ready_at``: a rule edited since then moves the date
    ready_at: datetime | None  # when every rule is met, as far as that is known; null: depends on ratio or a scan
    # the daily check that will remove it, counting the limit per run; null when unknown or the check is off
    expected_removal_at: datetime | None
    waits_for: list[SharedMemberOut] = []  # members of its data group that still need an approval


class ApprovalInfoOut(Model):
    """What the owner can do now, and why not (SPEC 6.7). For every candidate, whatever its status."""

    can_approve_now: bool  # approve acts at once
    can_approve_in_advance: bool  # approve with ``in_advance: true``
    ready_at: datetime | None  # when it can be approved the normal way, as far as that is known
    message: str  # one plain sentence: why it cannot be approved now and what the owner can do; "" when it can
    can_force: bool  # a forced removal is possible, at least without the data (SPEC 6.8)


class UnmetRuleOut(Model):
    """A waiting rule that is not met, with real numbers (SPEC 6.8)."""

    code: ReasonCode
    unit: UnmetUnit | None
    have: float | None  # seconds, ratio or scans; null = unknown
    need: float | None
    until: datetime | None
    message: str  # e.g. "seeded 5.7 of 7 days"


class CandidateNoteOut(Model):
    """Display only: a note never changes a decision."""

    code: NoteCode
    message: str


class CandidateOut(Model):
    id: int
    client_id: int
    client_name: str
    hash: str
    name: str
    size_bytes: int
    reclaimable_bytes: int
    status: CandidateStatus
    decision: DecisionStatus
    superseded_at: datetime
    eligible_at: datetime | None
    rule_id: int | None
    rule_name: str | None
    tracker_host: str | None
    planned_action: RuleAction | None
    delete_data: bool
    action_tag: str | None  # tag that a 'tag' action adds
    shares_data_with: list[str]  # hashes in the same client sharing data on disk
    shares_data_with_other_clients: list[SharedTorrentRef]  # same data path in other clients
    # same-client torrents with the same files in another directory (SPEC 6.4 possible linked copies)
    possible_linked_copies: list[str] = []
    # delete_data is true but deleting may not free space (a declared hardlink copy keeps the blocks):
    # reclaimable_bytes is an upper bound, show it as "up to"
    reclaimable_uncertain: bool = False
    # set when a run returned an approval to pending_approval because the action became more destructive (SPEC 6.6);
    # cleared by the next owner decision (approve/skip/exclude/reset)
    approval_revoked: ApprovalRevokedOut | None = None
    is_cross_seed: bool = False  # not grabbed by an arr; matched to arr-grabbed torrents (SPEC 5.6)
    cross_seed_parents: list[CrossSeedParentOut] = []  # the parents that prove (or block) it
    # SPEC 5.6 X9 (clean_cross_seeds only): the other torrents removed together with this one, as decided by the
    # engine in the last evaluated run; [] when the candidate is not part of a data group
    data_group: list[DataGroupMemberOut] = []
    # SPEC 6.4b: why the data is kept although no read client shares it; [] normally
    shares_data_with_unread_clients: list[UnreadSharerOut] = []
    # latest torrent snapshot values; null when unknown or the torrent is no longer in the client
    seeding_time_s: int | None
    ratio: float | None
    completed_at: datetime | None
    media_server_checks: list[MediaServerCheckOut]  # last media-server check per server; [] if none configured
    instance_ids: list[int]
    media: list[MediaOut]
    reasons: list[ReasonOut]
    decided_by: str | None
    decided_at: datetime | None
    executed_at: datetime | None
    result_message: str | None
    created_at: datetime
    updated_at: datetime
    # why it is a candidate (SPEC 5.7). For "unregistered": ``unregistered`` is set, rule_id/rule_name are null
    # (tracker rules do not apply) and ``superseded_at`` is ``unregistered.since`` (for sorting). A superseded
    # candidate that is unregistered as well has kind "superseded" with ``unregistered`` set until U9 switches it.
    kind: CandidateKind = CandidateKind.SUPERSEDED
    requires_approval: bool = False  # true: needs the owner's approval in every mode, automatic included
    unaccounted_files: int = 0  # SPEC 5.8: video files in it that no recorded import accounts for
    unregistered: UnregisteredOut | None = None
    summary: str = ""  # one plain sentence with the real values (SPEC 8.9); show it as is
    notes: list[CandidateNoteOut] = []
    shares_data_with_vanished: list[VanishedSharerOut] = []  # SPEC 6.4c
    reappeared_at: datetime | None = None  # it was gone or removed and came back; evaluated afresh (SPEC 6.6)
    # after an executed removal: true = the client no longer lists it, false = not confirmed yet, null = not removed
    # by ArrJanitor or removed before 2.0.0-rc.5
    removal_confirmed: bool | None = None
    # SPEC 6.7. Set while status is "waiting" (approved, not ready yet) or "approved" (ready, removed by the next daily
    # check); null otherwise
    advance_approval: AdvanceApprovalOut | None = None
    approval: ApprovalInfoOut | None = None  # null only for done and gone
    unmet: list[UnmetRuleOut] = []  # SPEC 6.8: the rules it waits for
    seeders: int | None = None  # SPEC 6.9: ourselves included; null = unknown
    rare: bool = False  # needs an approval because it has few seeders, or because their number is unknown
    listing: ListingOut | None = None  # SPEC 5.9; null when it was never looked up
    auto_removal: AutoRemovalOut | None = None  # SPEC 5.10; null unless "Show only" is on and it is unregistered


class CandidateSort(StrEnum):
    SUPERSEDED_AT = "superseded_at"
    ELIGIBLE_AT = "eligible_at"  # candidates without eligible_at sort last in both orders
    SIZE_BYTES = "size_bytes"
    RECLAIMABLE_BYTES = "reclaimable_bytes"
    NAME = "name"  # case-insensitive


class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


class CandidateVerb(StrEnum):
    APPROVE = "approve"  # allowed from pending_approval, failed
    SKIP = "skip"  # allowed from waiting, eligible, pending_approval, approved, failed
    EXCLUDE = "exclude"  # allowed from any non-terminal status; creates a hash exclusion
    # takes an approval back: in advance -> stays waiting (or pending_approval when ready); approved -> pending_approval
    CANCEL = "cancel"
    RESET = "reset"  # allowed from skipped, approved, excluded (deletes the hash exclusion) -> waiting until next run


class CandidateApproveIn(Model):
    """Optional body of approve, only for kind "unregistered" (SPEC 5.7 U7): the owner's choice for the data.
    Omitted = the default shown. ``delete_data: true`` is refused (409) when ``data_choice`` is keep_required."""

    delete_data: bool | None = None
    # SPEC 6.7: required to approve a waiting candidate; without it that is refused (409) as before. Ignored for a
    # candidate that is ready: approving that acts at once
    in_advance: bool = False


class CandidateActionOut(Model):
    candidate: CandidateOut
    apply_run_id: int | None  # set when approve started an apply run


class CandidateBulkIn(Model):
    ids: Annotated[list[int], Field(min_length=1, max_length=500)]  # explicit ids only; there is no filter form
    verb: CandidateVerb
    preview: bool = False  # true: change nothing, only report what the verb would do
    in_advance: bool = False  # approve only: as CandidateApproveIn; without it waiting ids are reported as errors


class BulkError(Model):
    id: int
    code: ErrorCode
    message: str


class BulkBytes(Model):
    count: int
    bytes: int


class BulkApproveTotals(Model):
    """For approve: how the updated ids would be handled now. Every item uses its default; the choice to delete the
    data of one unregistered torrent is never part of a bulk request (SPEC 5.7 U8)."""

    torrent_only: BulkBytes  # removed, data stays on disk (also pause/tag); bytes = size of that data
    with_data: BulkBytes  # removed with data; bytes = reclaimable bytes (an upper bound)
    # the part of both that is approved in advance and removed later by the daily check (SPEC 6.7)
    in_advance: BulkBytes = BulkBytes(count=0, bytes=0)


class CandidateBulkOut(Model):
    updated: list[int]
    errors: list[BulkError]
    apply_run_id: int | None
    approve_totals: BulkApproveTotals | None = None  # only for approve
    preview: bool = False


# ------------------------------------------------------------------------------------------- audit


# --------------------------------------------------------------------------- forced removal (SPEC 6.8)


class ForceItemIn(Model):
    id: int  # candidate id
    # null: as planned. false: remove the torrent, keep its data. true: only for a single unregistered candidate whose
    # data is kept by default (SPEC 5.7 U7), never together with other items
    delete_data: bool | None = None
    # true: remove the whole data group; every member is then listed in the preview. false: only this torrent, and if
    # others share its data, the data is kept
    whole_group: bool = False


class ForcePreviewIn(Model):
    items: Annotated[list[ForceItemIn], Field(min_length=1, max_length=500)]  # named torrents only, no filter form

    @field_validator("items")
    @classmethod
    def _each_once(cls, items: list[ForceItemIn]) -> list[ForceItemIn]:
        if len({i.id for i in items}) != len(items):  # two wishes for one torrent: which one counts?
            raise ValueError("every torrent may be named only once")
        return items


class ForceItemOut(Model):
    candidate_id: int
    client_id: int
    client_name: str
    hash: str
    name: str
    kind: CandidateKind
    tracker_host: str | None
    rule_name: str | None
    requested: bool  # false: part of the group of a requested torrent (whole_group)
    group: str | None  # torrents with the same value share data and are removed together
    action: RuleAction
    delete_data: bool
    size_bytes: int
    bytes_freed: int  # upper bound; 0 when the data is kept
    data_message: str  # what happens to the files and why, one plain sentence
    overrides: list[UnmetRuleOut]  # rules that are not met and are overridden; [] = it is ready anyway
    blockers: list[ReasonOut]  # why it cannot be forced; any entry stops the whole request
    hit_and_run: bool  # seed time or ratio is not met on a tracker that still has the torrent
    unaccounted_files: int
    seeders: int | None = None  # SPEC 6.9
    rare: bool = False
    # members of its data group that are not part of this request; with one or more, the data is kept
    not_included: list[SharedMemberOut] = []


class ForcePreviewOut(Model):
    """What forcing would do, from the last evaluated scan. Nothing is changed by asking."""

    max_items: int = FORCE_MAX_TORRENTS  # torrents per request, group members included
    token: str | None  # confirms exactly this preview, once, until ``expires_at``; null when it cannot be done
    expires_at: datetime | None
    evaluated_at: datetime | None  # start of the scan these numbers come from
    items: list[ForceItemOut]
    torrent_only: BulkBytes
    with_data: BulkBytes
    warnings: list[str]  # plain sentences to show above the confirm button (hit-and-run, permanent, group)
    refused: str | None = (
        None  # why the request as a whole cannot be done (report mode, more than 50 torrents, a blocker)
    )


class ForceIn(Model):
    token: Annotated[str, StringConstraints(min_length=16, max_length=128)]


class ForceStatus(StrEnum):
    QUEUED = "queued"  # another run is still going on
    RUNNING = "running"  # fresh scan, then the removal
    DONE = "done"  # executed; see ``results``
    REFUSED = "refused"  # nothing was removed; ``message`` says why and ``preview`` is the new situation
    FAILED = "failed"  # the run failed; nothing was removed


class ForceResultOut(Model):
    candidate_id: int
    name: str
    result: ActionStatus
    error: str | None
    bytes_freed: int


class ForceOut(Model):
    id: int
    status: ForceStatus
    requested_by: str
    requested_at: datetime
    run_id: int | None
    message: str  # plain sentence
    results: list[ForceResultOut] = []
    preview: ForcePreviewOut | None = None  # only for "refused": confirm this one instead


# ------------------------------------------------------------------------- unregistered (SPEC 5.7)


class TrackerMessageOut(Model):
    """One distinct tracker message in the latest snapshot (messages are compared with digits masked)."""

    message: str  # sanitised, one example
    message_key: str
    tracker_host: str | None
    tracker_class: TrackerClass  # as classified now, marks included
    builtin_class: TrackerClass  # without the owner's marks
    torrents: int  # per message and tracker: a torrent showing it for two trackers is in both rows
    torrents_all_trackers: int  # torrents showing this message for any tracker, each counted once
    mark_id: int | None  # the mark that applies, if any
    can_mark_removed: bool  # false for tracker problems and texts too general to mean anything


class MessageMarkIn(Model):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    tracker_host: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=255)] | None = None
    meaning: MessageMeaning


class MessageMarkOut(Model):
    id: int
    message: str
    message_key: str
    tracker_host: str | None  # null = every tracker
    meaning: MessageMeaning
    created_at: datetime


class TrackerHealthOut(Model):
    """SPEC 5.7 U5b: one tracker in the last evaluated scan. Every torrent is in exactly one of the four counts."""

    tracker_host: str
    torrents: int
    working: int
    problems: int  # tracker problems and messages that are not known
    unregistered: int
    silent: int  # no answer yet, or not read
    healthy: bool | None  # null: nothing is known
    hold: str | None  # "unhealthy" | "share" | "burst"; null when nothing is held back
    held: int  # unregistered torrents held back now
    since: datetime | None  # when this hold started
    until: datetime | None  # when the last one is let go by time (outage_hold_expires); null: not by time alone
    can_release: bool  # false for "unhealthy" and once released
    released: bool = False  # the owner released this hold; the numbers stay as they were until the next scan


class TrackerHoldReleaseIn(Model):
    tracker_host: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=255)]


class TrackerHoldReleaseOut(Model):
    released: int  # torrents released; they still need every other check and an approval each


class AuditEvent(StrEnum):
    RUN_STARTED = "run_started"
    RUN_FINISHED = "run_finished"
    CANDIDATE_STATUS = "candidate_status"  # status transition; details {from, to}
    ACTION = "action"  # executed/dry-run action; result = ActionStatus
    USER_DECISION = "user_decision"  # approve/skip/exclude/reset; details {verb}
    CONFIG_CHANGED = "config_changed"  # details {entity, id, fields:[names]} - never values of secrets
    GROUP_ABORTED = "group_aborted"  # a data group stopped after a member failed; details {group, cause, members}
    TRACKER_HOLD_STARTED = "tracker_hold_started"  # SPEC 5.7 U5b; details {tracker_host, kind, held, counts}
    TRACKER_HOLD_ENDED = "tracker_hold_ended"  # same details, as of the scan that ended it
    APPROVAL_WITHDRAWN = "approval_withdrawn"  # an approval in advance ended by itself; details {cause, ...}
    DAILY_CHECK = "daily_check"  # SPEC 6.7: details {due_at, attempt, ready, removed, left}
    # SPEC 6.8: details {force_id, items: [{hash, overridden}]}; result ok | failed (refused). The removal itself is an
    # "action" entry with details.forced = {force_id, by, overridden}
    FORCE = "force"
    REMOVAL_CONFIRMED = "removal_confirmed"  # a later scan settled an unconfirmed removal; result ok | failed
    CLIENT_LIST_HELD = "client_list_held"  # SPEC 4.6: a list was not trusted; details {reason, known, listed, missing}
    CLIENT_LIST_ACCEPTED = "client_list_accepted"  # the owner accepted the new count; same details
    # SPEC 5.9: tracker and site disagree, or agree again; details {tracker_host, indexer, listed}
    LISTING_CONTRADICTION = "listing_contradiction"
    WOULD_REMOVE = "would_remove"  # SPEC 5.10, once per streak; details {confirmed_at}
    AUTH = "auth"  # setup, login ok/failed, logout, password change/CLI reset (actor "cli"), api key regenerated


class AuditOut(Model):
    id: int
    ts: datetime
    run_id: int | None
    actor: str
    event: AuditEvent
    result: str | None  # ActionStatus value for ACTION, "ok"/"failed" otherwise
    dry_run: bool
    client_id: int | None
    client_name: str | None
    hash: str | None
    torrent_name: str | None
    rule_id: int | None
    rule_name: str | None
    action: RuleAction | None
    size_bytes: int | None
    bytes_freed: int | None
    reasons: list[ReasonOut]
    message: str
    details: dict[str, Any]
    group: str | None = None  # data group id for action / group_aborted entries (SPEC 5.6 X10)


# --------------------------------------------------------------------------------------- dashboard


class SourceHealth(Model):
    instances_total: int
    instances_enabled: int
    instances_failing: int
    clients_total: int
    clients_enabled: int
    clients_failing: int
    media_servers_total: int = 0
    media_servers_enabled: int = 0
    media_servers_failing: int = 0


class FileIndexingOut(Model):
    """A client whose file lists are still being indexed: its data-deleting actions wait (SPEC 4.4)."""

    client_id: int
    client_name: str
    indexed: int
    total: int


class DailyCheckOut(Model):
    """SPEC 6.7."""

    enabled: bool
    time: str  # HH:MM
    timezone: str
    next_at: datetime | None  # null when switched off or the scheduler does not run
    approved_waiting: int  # approved in advance, not ready yet
    approved_ready: int  # approved in advance and ready
    limit_per_run: int  # max_actions_per_run (Rules > Global safety)
    due_next: int  # ready by the next check, as far as is known today
    runs_next: int  # how many of these the next check removes (the limit)
    last_removal_at: datetime | None  # the check that takes the last of them; null when nothing is due
    message: str  # one or two plain sentences with these numbers and where to change the limit; "" when idle
    last_at: datetime | None  # last check that had something to do
    last_run_id: int | None
    last_result: str | None  # one plain sentence


class DashboardListHoldOut(Model):
    client_id: int
    client_name: str
    hold: ClientListHoldOut


class DashboardOut(Model):
    mode: Mode
    reclaimable_bytes: int  # candidates in waiting|eligible|pending_approval|approved|failed
    ready_bytes: int  # candidates in eligible|pending_approval|approved, except those waiting for file-list indexing
    ready_after_indexing_bytes: int = 0  # ready candidates held back by file_lists_incomplete (SPEC 4.4)
    # torrents in the latest snapshot with headline still_in_media_server; a partial run keeps the verdicts of the
    # last evaluated run, so this stays valid during e.g. a Plex outage (as of evaluated_at)
    # parts of reclaimable_bytes / ready_bytes from candidates with reclaimable_uncertain (may not free space)
    reclaimable_uncertain_bytes: int = 0
    ready_uncertain_bytes: int = 0
    kept_by_media_server: int = 0
    evaluated_at: datetime | None = None  # start of the last run that evaluated torrents (status succeeded)
    freed_bytes_total: int  # sum of bytes_freed over ACTION audit entries with result ok, not dry_run
    freed_bytes_30d: int
    candidate_counts: dict[CandidateStatus, int]  # every status present, 0 if none
    last_run: RunOut | None
    running_run_id: int | None
    next_run_at: datetime | None  # the next scheduled full scan; null when scheduler disabled
    next_recheck_at: datetime | None = None  # SPEC 7.1; null when switched off
    last_recheck: RunOut | None = None
    last_full_scan: RunOut | None = None  # finished, of any kind that reads everything
    recent_actions: list[AuditOut]  # last 10 ACTION entries, newest first
    sources: SourceHealth
    file_indexing: list[FileIndexingOut] = []  # enabled clients not fully indexed; [] when all are
    daily_check: DailyCheckOut | None = None  # SPEC 6.7
    client_list_holds: list[DashboardListHoldOut] = []  # SPEC 4.6: clients whose list is not trusted
    # the part of candidate_counts that is of kind "unregistered"; every status present
    unregistered_counts: dict[CandidateStatus, int] = {}
    unregistered_pending: int = 0  # candidates of kind "unregistered" waiting for approval, in every mode
    tracker_holds: list[TrackerHoldOut] = []  # SPEC 5.7 U5, from the last evaluated run
    rare_pending: int = 0  # SPEC 6.9: candidates that wait for an approval because they are rare
    rare: int = 0  # all candidates not finished yet that are rare, ready or not
    would_remove: int = 0  # SPEC 5.10
    would_remove_not_yet: int = 0  # unregistered candidates that automatic mode would not remove (yet)
    would_remove_wrong: int = 0  # recorded ones that work again: removing them would have been wrong
    prowlarr_error: str | None = None  # SPEC 5.9: null when it works or is not set up
    log_error: str | None = None  # SPEC 11.1: why log events are not sent; null when all is well


__all__ = [n for n in dir() if not n.startswith("_")] + ["ActionStatus"]
