"""ORM models. Schema documented in SPEC section 3. Change only with a new Alembic revision."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .types import UTCDateTime


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime(), dict[str, Any]: JSON, list[Any]: JSON}


class Setting(Base):
    """Key/value runtime settings; value is JSON. Keys and defaults: api/schemas.py SettingsOut."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AdminUser(Base):
    __tablename__ = "admin_user"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))  # scrypt$n$r$p$salt_b64$hash_b64
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    password_changed_at: Mapped[datetime] = mapped_column(default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_session"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 hex of cookie token
    csrf_token: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int] = mapped_column(ForeignKey("admin_user.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime]
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    user_agent: Mapped[str | None] = mapped_column(String(255))


class ArrInstance(Base):
    __tablename__ = "arr_instance"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16))  # ArrKind
    url: Mapped[str] = mapped_column(String(512))
    api_key: Mapped[str] = mapped_column(String(255))  # secret
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    timeout_s: Mapped[float] = mapped_column(Float, default=30.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    last_sync_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)


class DownloadClient(Base):
    __tablename__ = "download_client"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16))  # ClientKind
    url: Mapped[str] = mapped_column(String(512))
    username: Mapped[str | None] = mapped_column(String(255))
    password: Mapped[str | None] = mapped_column(String(255))  # secret
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    timeout_s: Mapped[float] = mapped_column(Float, default=30.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    last_sync_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    # SPEC 4.6 (0010): {reason, known, listed, missing, since, last_seen_at, identity}; None while the list is trusted
    list_hold: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    list_accepted: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # {listed, at, actor, identity}
    daemon_identity: Mapped[str | None] = mapped_column(String(255))


class MediaServer(Base):
    __tablename__ = "media_server"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16))  # MediaServerKind
    url: Mapped[str] = mapped_column(String(512))
    token: Mapped[str] = mapped_column(String(255))  # secret
    path_mappings: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{server_prefix, arr_prefix}]
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verify_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    timeout_s: Mapped[float] = mapped_column(Float, default=60.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    last_sync_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    last_file_count: Mapped[int | None] = mapped_column(Integer)


class Rule(Base):
    __tablename__ = "rule"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    tracker_patterns: Mapped[list[Any]] = mapped_column(JSON, default=list)
    min_seed_time_hours: Mapped[float | None] = mapped_column(Float)
    min_ratio: Mapped[float | None] = mapped_column(Float)
    seed_requirement: Mapped[str] = mapped_column(String(8), default="all")
    grace_hours: Mapped[float] = mapped_column(Float, default=96.0)
    rare_max_seeders: Mapped[int | None]  # SPEC 6.9: null = global setting, 0 = never
    action: Mapped[str] = mapped_column(String(32), default="remove_with_data")
    action_tag: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Exclusion(Base):
    __tablename__ = "exclusion"
    __table_args__ = (UniqueConstraint("kind", "value"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # ExclusionKind
    value: Mapped[str] = mapped_column(String(255))  # stored lowercase
    note: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Run(Base):
    __tablename__ = "run"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trigger: Mapped[str] = mapped_column(String(16))  # scheduled | manual | apply
    mode: Mapped[str] = mapped_column(String(16))  # Mode at run start
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|succeeded|partial|failed
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # RunStats in api/schemas.py
    failures: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{source_kind, source_id, name, error}]
    error: Mapped[str | None] = mapped_column(Text)


class Torrent(Base):
    """Latest snapshot of every torrent in every enabled client (replaced each successful client read)."""

    __tablename__ = "torrent"
    client_id: Mapped[int] = mapped_column(ForeignKey("download_client.id", ondelete="CASCADE"), primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(16))
    progress: Mapped[float] = mapped_column(Float)
    save_path: Mapped[str] = mapped_column(Text)
    content_path: Mapped[str] = mapped_column(Text)
    added_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    seeding_time_s: Mapped[int | None] = mapped_column(BigInteger)
    ratio: Mapped[float | None] = mapped_column(Float)
    tracker_hosts: Mapped[list[Any]] = mapped_column(JSON, default=list)  # hosts only, never full URLs
    # file-list cache (SPEC 4.4): valid while name + size_bytes equal files_for_name / files_for_size
    files: Mapped[list[Any] | None] = mapped_column(JSON)
    file_sizes: Mapped[list[Any] | None] = mapped_column(JSON)
    files_for_name: Mapped[str | None] = mapped_column(Text)
    files_for_size: Mapped[int | None] = mapped_column(BigInteger)
    files_fetched_at: Mapped[datetime | None]
    file_list_problem: Mapped[str | None] = mapped_column(Text)  # SPEC 4.4: last fetch gave an unusable list (0009)
    category: Mapped[str | None] = mapped_column(String(255))
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    arr_instance_ids: Mapped[list[Any]] = mapped_column(JSON, default=list)
    superseded: Mapped[bool] = mapped_column(Boolean, default=False)
    superseded_at: Mapped[datetime | None]
    headline_reason: Mapped[str] = mapped_column(String(32))  # ReasonCode
    reasons: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{code, message}]
    # SPEC 5.6: [{client_id, hash, name, present, superseded}] when this not-grabbed torrent matches grabbed ones
    cross_seed_parents: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # SPEC 5.7 (0010), empty while clean_unregistered is off: [{host, state, message, tracker_class}], sanitised
    tracker_status: Mapped[list[Any]] = mapped_column(JSON, default=list)
    tracker_count: Mapped[int | None] = mapped_column(Integer)
    seeders: Mapped[int | None]  # SPEC 6.9: ourselves included; null = unknown
    trackers_read_at: Mapped[datetime | None]  # last reading that said anything (neither blank nor unreadable)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))


class RetiredTorrent(Base):
    """SPEC 6.4b: the last-seen torrents of a download client removed from ArrJanitor, kept for
    RETIRED_TORRENT_DAYS as possible users of data (migration 0009). No FK: the client row is gone."""

    __tablename__ = "retired_torrent"
    former_client_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_name: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    save_path: Mapped[str] = mapped_column(Text)
    content_path: Mapped[str] = mapped_column(Text)
    files: Mapped[list[Any] | None] = mapped_column(JSON)  # only a list that was valid for name + size
    file_sizes: Mapped[list[Any] | None] = mapped_column(JSON)
    last_seen_at: Mapped[datetime]
    retired_at: Mapped[datetime] = mapped_column(default=utcnow)


class VanishedTorrent(Base):
    """SPEC 6.4c: a torrent that left the list of a client that was read, not removed by ArrJanitor (0010)."""

    __tablename__ = "vanished_torrent"
    client_id: Mapped[int] = mapped_column(ForeignKey("download_client.id", ondelete="CASCADE"), primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    save_path: Mapped[str] = mapped_column(Text)
    content_path: Mapped[str] = mapped_column(Text)
    files: Mapped[list[Any] | None] = mapped_column(JSON)
    file_sizes: Mapped[list[Any] | None] = mapped_column(JSON)
    last_seen_at: Mapped[datetime]
    vanished_at: Mapped[datetime] = mapped_column(default=utcnow)  # first list without it; the hold counts from here


class UnregisteredWatch(Base):
    """SPEC 5.7 U4: what a torrent's trackers have been saying without a break (0010)."""

    __tablename__ = "unregistered_watch"
    client_id: Mapped[int] = mapped_column(ForeignKey("download_client.id", ondelete="CASCADE"), primary_key=True)
    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    since: Mapped[datetime | None]  # current unregistered streak; None = not unregistered now
    scans: Mapped[int] = mapped_column(Integer, default=0)
    baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    guard_released: Mapped[bool] = mapped_column(Boolean, default=False)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)  # U5b: the tracker has problems
    known_before: Mapped[bool] = mapped_column(Boolean, default=False)  # was unregistered, no OK reading since
    message_key: Mapped[str | None] = mapped_column(Text)  # error message shown now
    message_since: Mapped[datetime | None]
    message_scans: Mapped[int] = mapped_column(Integer, default=0)
    message_baseline: Mapped[bool] = mapped_column(Boolean, default=False)


class TrackerHostState(Base):
    """SPEC 5.7 U5b: one tracker host in the last evaluated run (0010); empty while the setting is off."""

    __tablename__ = "tracker_host_state"
    tracker_host: Mapped[str] = mapped_column(String(255), primary_key=True)
    working: Mapped[int] = mapped_column(Integer)
    problems: Mapped[int] = mapped_column(Integer)
    unregistered: Mapped[int] = mapped_column(Integer)
    silent: Mapped[int] = mapped_column(Integer)
    healthy: Mapped[bool | None] = mapped_column(Boolean)
    hold: Mapped[str | None] = mapped_column(String(16))  # TrackerHold.kind
    held: Mapped[int] = mapped_column(Integer, default=0)
    hold_since: Mapped[datetime | None]  # first run of this hold
    hold_until: Mapped[datetime | None]
    # contracts OutageHold (0013): {"size", "held": [[client_id, hash]], "trouble": [[client_id, hash, since]]}
    hold_state: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), default=None)


class TrackerMessageMark(Base):
    """SPEC 5.7 U3: the owner's verdict on a tracker message (0010). ``tracker_host`` "" = every tracker."""

    __tablename__ = "tracker_message_mark"
    __table_args__ = (UniqueConstraint("message_key", "tracker_host"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message: Mapped[str] = mapped_column(Text)
    message_key: Mapped[str] = mapped_column(Text)
    tracker_host: Mapped[str] = mapped_column(String(255), default="")
    meaning: Mapped[str] = mapped_column(String(16))  # MessageMeaning
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class CrossSeedLink(Base):
    """SPEC 5.6 X6: a cross-seed's parent as last seen while present; proves the child after the parent is gone."""

    __tablename__ = "cross_seed_link"
    __table_args__ = (Index("ix_cross_seed_link_parent", "parent_client_id", "parent_hash"),)
    child_client_id: Mapped[int] = mapped_column(ForeignKey("download_client.id", ondelete="CASCADE"), primary_key=True)
    child_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_client_id: Mapped[int] = mapped_column(
        ForeignKey("download_client.id", ondelete="CASCADE"), primary_key=True
    )
    parent_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_name: Mapped[str] = mapped_column(Text)
    parent_size: Mapped[int] = mapped_column(BigInteger)
    parent_files: Mapped[list[Any]] = mapped_column(JSON)
    parent_file_sizes: Mapped[list[Any]] = mapped_column(JSON)
    parent_instance_ids: Mapped[list[Any]] = mapped_column(JSON)
    parent_media: Mapped[list[Any]] = mapped_column(JSON)  # [[instance_id, media_type, media_id]]
    parent_superseded: Mapped[bool] = mapped_column(Boolean)
    parent_superseded_at: Mapped[datetime | None]
    parent_last_seen_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class ArrHistoryState(Base):
    """Opaque incremental-history blob per arr instance (SPEC 4.5; format owned by Integrations)."""

    __tablename__ = "arr_history_state"
    instance_id: Mapped[int] = mapped_column(ForeignKey("arr_instance.id", ondelete="CASCADE"), primary_key=True)
    blob: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Candidate(Base):
    """A superseded torrent and its review/execution lifecycle (SPEC section 6.6)."""

    __tablename__ = "candidate"
    __table_args__ = (
        UniqueConstraint("client_id", "hash"),
        Index("ix_candidate_status", "status"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("download_client.id", ondelete="CASCADE"))
    hash: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    reclaimable_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(24))  # CandidateStatus
    decision: Mapped[str] = mapped_column(String(16))  # engine DecisionStatus at last evaluation
    superseded_at: Mapped[datetime]
    eligible_at: Mapped[datetime | None]
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("rule.id", ondelete="SET NULL"))
    rule_name: Mapped[str | None] = mapped_column(String(64))
    tracker_host: Mapped[str | None] = mapped_column(String(255))
    planned_action: Mapped[str | None] = mapped_column(String(32))  # RuleAction
    delete_data: Mapped[bool] = mapped_column(Boolean, default=False)
    shares_data_with: Mapped[list[Any]] = mapped_column(JSON, default=list)
    shares_data_with_other_clients: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [[client_id, hash]]
    possible_linked_copies: Mapped[list[Any]] = mapped_column(JSON, default=list)  # same-client hashes (SPEC 6.4)
    reclaimable_uncertain: Mapped[bool] = mapped_column(Boolean, default=False)  # may not free space (hardlinks)
    # {at, from_action, to_action} when a run returned an approval to pending (SPEC 6.6); cleared by owner verbs
    approval_revoked: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    cross_seed_parents: Mapped[list[Any]] = mapped_column(JSON, default=list)  # SPEC 5.6, as Torrent
    data_group: Mapped[list[Any]] = mapped_column(JSON, default=list)  # SPEC 5.6 X9: [[client_id, hash]] others
    group_waiting_for: Mapped[list[Any]] = mapped_column(JSON, default=list)  # members the group waits for
    # SPEC 6.4b: [{client_id, client_name, hash, name, reason}] torrents of unread clients that may use the data
    shares_data_with_unread: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # 0010
    kind: Mapped[str] = mapped_column(String(16), default="superseded")  # CandidateKind (SPEC 5.7)
    # {tracker_host, message, since, scans, required_scans, confirmed_from, data_choice}
    unregistered: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    owner_delete_data: Mapped[bool | None] = mapped_column(Boolean)  # data choice given with the approval (U7)
    # SPEC 6.4c: [{client_id, hash, name, last_seen_at, hold_until}]
    shares_data_with_vanished: Mapped[list[Any]] = mapped_column(JSON, default=list)
    reappeared_at: Mapped[datetime | None]  # SPEC 6.6
    absent_since: Mapped[datetime | None]  # first run that saw the torrent missing after done/gone
    removal_confirmed: Mapped[bool | None] = mapped_column(Boolean)  # SPEC 7 step 6
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)  # in every mode (SPEC 5.7 U8, 5.8)
    unaccounted_files: Mapped[int] = mapped_column(Integer, default=0)  # SPEC 5.8
    # SPEC 6.7 (0011): {by, at, action, delete_data, unaccounted_files, ready_at}; SQL NULL = not approved in advance
    advance_approval: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), default=None)
    unmet: Mapped[list[Any]] = mapped_column(JSON, default=list)  # SPEC 6.8: [{code, unit, have, need, until}]
    force_blockers: Mapped[list[Any]] = mapped_column(JSON, default=list)  # SPEC 6.8 W2: [{code, message}]
    action_tag: Mapped[str | None] = mapped_column(String(64))
    hit_and_run: Mapped[bool] = mapped_column(default=False)
    seeders: Mapped[int | None]  # SPEC 6.9
    rare: Mapped[bool] = mapped_column(default=False)
    auto_removal: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))  # SPEC 5.10
    media_server_checks: Mapped[list[Any]] = mapped_column(JSON, default=list)  # MediaServerCheckOut list
    instance_ids: Mapped[list[Any]] = mapped_column(JSON, default=list)
    media: Mapped[list[Any]] = mapped_column(JSON, default=list)  # MediaAssessmentOut list
    reasons: Mapped[list[Any]] = mapped_column(JSON, default=list)
    first_seen_run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))
    last_run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))
    decided_by: Mapped[str | None] = mapped_column(String(64))  # actor of approve/skip/exclude
    decided_at: Mapped[datetime | None]
    executed_at: Mapped[datetime | None]
    result_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class JobState(Base):
    """SPEC 6.7 V3 (0011): the daily check, so that it runs once per due time across restarts."""

    __tablename__ = "job_state"
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_due_at: Mapped[datetime]  # last due time that was handled (or skipped because there was nothing to do)
    pending_due_at: Mapped[datetime | None]  # a due time that is being handled: running, or to be tried again
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None]
    last_run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))
    last_at: Mapped[datetime | None]
    last_result: Mapped[str | None] = mapped_column(Text)


class ForceRequest(Base):
    """SPEC 6.8 (0011): a preview and what became of it."""

    __tablename__ = "force_request"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64))  # sha256; the token itself is never stored
    status: Mapped[str] = mapped_column(String(16))  # "previewed" or ForceStatus
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime]
    requested_by: Mapped[str | None] = mapped_column(String(64))
    requested_at: Mapped[datetime | None]
    orders: Mapped[list[Any]] = mapped_column(
        JSON, default=list
    )  # what is removed: [{facts, requested, keep_data, ...}]
    items: Mapped[list[Any]] = mapped_column(JSON, default=list)  # ForceItemIn list, to build the next preview
    run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))
    message: Mapped[str] = mapped_column(Text, default="")
    results: Mapped[list[Any]] = mapped_column(JSON, default=list)
    next_id: Mapped[int | None] = mapped_column(Integer)  # refused: the request that holds the new preview


class Prowlarr(Base):
    """SPEC 5.9 (0012): the one Prowlarr, id 1."""

    __tablename__ = "prowlarr"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(512))
    api_key: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(default=True)
    verify_tls: Mapped[bool] = mapped_column(default=True)
    timeout_s: Mapped[float] = mapped_column(Float, default=30.0)
    searches_per_day: Mapped[int] = mapped_column(Integer, default=10)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    last_ok_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)


class IndexerPair(Base):
    """SPEC 5.9 P2 (0012): which indexer shows the site of a tracker. A row exists once it was decided or proven."""

    __tablename__ = "indexer_pair"
    tracker_host: Mapped[str] = mapped_column(String(255), primary_key=True)
    indexer_id: Mapped[int | None] = mapped_column(Integer)  # null = the owner wants none
    indexer_name: Mapped[str | None] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(16))  # "none" | "confirmed" | "proven"
    control_client_id: Mapped[int | None] = mapped_column(Integer)  # the torrent that the last good control found
    control_hash: Mapped[str | None] = mapped_column(String(64))
    problem: Mapped[str | None] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class ListingSearch(Base):
    """SPEC 5.9 (0012): every search ArrJanitor sent, kept 30 days. Counts for the daily limit; the ones for a torrent
    are its evidence."""

    __tablename__ = "listing_search"
    __table_args__ = (
        Index("ix_listing_search_torrent", "client_id", "hash", "at"),
        Index("ix_listing_search_indexer", "indexer_id", "at"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime]
    run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))
    indexer_id: Mapped[int] = mapped_column(Integer)
    indexer_name: Mapped[str] = mapped_column(String(255))
    control: Mapped[bool] = mapped_column(default=False)  # a living torrent was looked for
    client_id: Mapped[int] = mapped_column(Integer)
    hash: Mapped[str] = mapped_column(String(64))
    verdict: Mapped[str] = mapped_column(String(16))  # ListingVerdict
    cause: Mapped[str | None] = mapped_column(String(24))  # ListingCause
    searches: Mapped[int] = mapped_column(Integer, default=0)  # sent for it: 0 (decided without), 1, or 2 (narrowed)
    results: Mapped[int] = mapped_column(Integer, default=0)
    same_title: Mapped[int] = mapped_column(Integer, default=0)
    by_hash: Mapped[bool] = mapped_column(default=False)
    answers: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [[query, results]] per search sent (P4 "cut off")


class WouldRemove(Base):
    """SPEC 5.10 A2 (0012): one torrent that automatic mode would have removed, and what became of it. No FK: it
    outlives the torrent, the candidate and the client."""

    __tablename__ = "would_remove"
    __table_args__ = (Index("ix_would_remove_torrent", "client_id", "hash", unique=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(Integer)
    client_name: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    tracker_host: Mapped[str | None] = mapped_column(String(255))
    tracker_message: Mapped[str] = mapped_column(Text, default="")  # sanitised
    first_at: Mapped[datetime]  # when it would have been removed
    reported_since: Mapped[datetime | None]  # start of the streak
    evidence: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{at, indexer, verdict, results, same_title}]
    outcome: Mapped[str] = mapped_column(String(24))  # WouldRemoveOutcome
    outcome_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]


class LogTarget(Base):
    """SPEC 11.1 (0012): where log events are sent, id 1. No row = nowhere."""

    __tablename__ = "log_target"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(default=False)
    protocol: Mapped[str] = mapped_column(String(16))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    tls: Mapped[bool] = mapped_column(default=False)
    verify_tls: Mapped[bool] = mapped_column(default=True)
    min_level: Mapped[str] = mapped_column(String(8), default="info")
    include_names: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AuditEntry(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_ts", "ts"), Index("ix_audit_hash", "hash"), Index("ix_audit_group", "group"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(default=utcnow)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"))
    actor: Mapped[str] = mapped_column(String(64))  # "system" | "user:<username>" | "api_key"
    event: Mapped[str] = mapped_column(String(32))  # AuditEvent
    result: Mapped[str | None] = mapped_column(String(16))  # ActionStatus or ok/failed
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    client_id: Mapped[int | None] = mapped_column(Integer)  # no FK: audit outlives deleted clients
    client_name: Mapped[str | None] = mapped_column(String(64))
    hash: Mapped[str | None] = mapped_column(String(64))
    torrent_name: Mapped[str | None] = mapped_column(Text)
    rule_id: Mapped[int | None] = mapped_column(Integer)
    rule_name: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str | None] = mapped_column(String(32))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    bytes_freed: Mapped[int | None] = mapped_column(BigInteger)
    reasons: Mapped[list[Any]] = mapped_column(JSON, default=list)
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    group: Mapped[str | None] = mapped_column(String(160))  # SPEC 5.6 X10 data group id (PlannedAction.group)
