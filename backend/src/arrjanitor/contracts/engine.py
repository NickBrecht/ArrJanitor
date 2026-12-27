"""Engine contract: pure library (no HTTP, no DB, no clock). Implemented by Engine in ``arrjanitor.engine``.

Pipeline, called by the runner (``arrjanitor.services.runner``) once per run:

    assessments = engine.detect(snapshot, now)                       # superseded detection
    decisions   = engine.evaluate(assessments, snapshot, policy, now)  # safety rules
    plan        = engine.plan(decisions, mode=..., approved=..., max_actions=...)
    results     = engine.execute(plan, adapters, dry_run=..., clock=...)         # only step with side effects

``arrjanitor.engine`` must export module-level functions with exactly these signatures
(see ``EngineProtocol``). Determinism: same inputs -> same outputs, outputs sorted as documented.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .download_client import DownloadClientAdapter
from .models import (
    ActionStatus,
    DecisionStatus,
    MediaRef,
    MediaStatus,
    Mode,
    Policy,
    ReasonCode,
    RuleAction,
    ScanSnapshot,
)

TorrentKey = tuple[int, str]  # (client_id, lowercase hash)


@dataclass(frozen=True, slots=True)
class Reason:
    code: ReasonCode
    message: str  # short human sentence, e.g. "S01E03 still uses a file from this torrent"


@dataclass(frozen=True, slots=True)
class MediaAssessment:
    media: MediaRef
    title: str
    status: MediaStatus
    imported_at: datetime  # latest import of this item from the assessed torrent
    replaced_at: datetime | None = None  # occurred_at of the replacing import (REPLACED only)
    replaced_by_download_id: str | None = None  # None also for manual imports without id


@dataclass(frozen=True, slots=True)
class MediaServerMatch:
    item_key: str
    item_title: str
    library: str
    server_path: str  # as the server reports it
    match: str  # "path" (an imported library path, rename chain included) | "name_size" (file name + size)


@dataclass(frozen=True, slots=True)
class MediaServerCheck:
    """Result of the media-server check (SPEC 5.5) for one server."""

    server_id: int
    server_name: str
    listed: bool  # True -> the torrent is kept (STILL_IN_MEDIA_SERVER)
    matches: tuple[MediaServerMatch, ...] = ()  # at most 10, sorted by (item_title, server_path)


# Engine capability flags: ``arrjanitor.engine.CAPABILITIES`` must contain MEDIA_SERVER_CHECK once detect()
# implements SPEC 5.5. The runner fails any run with an enabled media server while it is missing.
MEDIA_SERVER_CHECK = "media_server_check"


@dataclass(frozen=True, slots=True)
class CrossSeedParent:
    """SPEC 5.6: an arr-grabbed torrent that a not-grabbed torrent's media files match (X2)."""

    key: TorrentKey
    name: str
    present: bool  # False = persisted parent (X6), no longer in any client read this run
    superseded: bool  # this run's verdict (re-verified for absent parents)
    superseded_at: datetime | None
    headline: ReasonCode  # the parent's own headline reason (e.g. still_current, never_imported, superseded)
    files_matched: int  # media files of the cross-seed matched to this parent


@dataclass(frozen=True, slots=True)
class TorrentAssessment:
    """Output of detect(): one per torrent in every client snapshot."""

    key: TorrentKey
    name: str
    size_bytes: int
    superseded: bool
    superseded_at: datetime | None  # set iff superseded
    instance_ids: tuple[int, ...]  # instances that grabbed this hash, sorted
    media: tuple[MediaAssessment, ...]  # every item imported from it, sorted by media
    reasons: tuple[Reason, ...]  # non-empty; first reason is the headline
    # one entry per media server in the snapshot, for torrents that passed every arr check (else ()):
    media_server_checks: tuple[MediaServerCheck, ...] = ()
    # SPEC 5.6 (only when ScanSnapshot.cross_seeds is set): for a not-grabbed torrent with at least one media file
    # matching an arr-grabbed torrent, every matched parent, sorted by key. Non-empty = "cross-seed".
    cross_seed_parents: tuple[CrossSeedParent, ...] = ()


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    """Output of evaluate(): one per *superseded* torrent (non-superseded ones are KEEP in detect())."""

    assessment: TorrentAssessment
    status: DecisionStatus
    rule_id: int
    rule_name: str
    tracker_host: str | None  # host that matched the rule (None for default rule w/o trackers)
    action: RuleAction | None  # effective action after cross-seed handling; None when KEEP
    delete_data: bool  # True only for REMOVE_WITH_DATA after cross-seed check
    shares_data_with: tuple[str, ...]  # other hashes in the same client sharing data, sorted
    reclaimable_bytes: int  # size if delete_data else 0
    eligible_at: datetime | None  # best estimate when WAITING becomes ELIGIBLE; None if unknown
    reasons: tuple[Reason, ...]  # all failed checks for WAITING/KEEP, (ELIGIBLE,...) otherwise
    # added 2026-12-27 (defaults keep older constructors working):
    action_tag: str | None = None  # matched Rule.action_tag when action == TAG, else None; plan copies it to .tag
    shares_data_with_other_clients: tuple[TorrentKey, ...] = ()  # (client_id, hash) in OTHER clients, sorted
    # added 2026-12-27 (SPEC 6.4 possible linked copies):
    possible_linked_copies: tuple[str, ...] = ()  # same-client hashes with the same files in another directory, sorted
    # True when delete_data is True but the space may not be freed: a possible linked copy is declared a hardlink
    # (Policy.cross_seeds_use_hardlinks) and keeps the blocks in use. reclaimable_bytes stays the full size (upper
    # bound); the UI shows it as "up to". Always False when delete_data is False.
    reclaimable_uncertain: bool = False
    # SPEC 5.6 X9 (Policy.clean_cross_seeds only): other torrents (any client) whose data overlaps or may be linked
    # to this one and that must be removed in the same run for this torrent's data to be deleted, sorted
    data_group: tuple[TorrentKey, ...] = ()
    # SPEC 5.6 X9: the members of data_group that are not yet eligible by their own rules (the group waits for
    # them), sorted; empty when the group does not wait. Members waiting only for the group are not listed.
    group_waiting_for: tuple[TorrentKey, ...] = ()
    # SPEC 6.4b: (client_id, hash) of torrents in ScanSnapshot.unread_clients that may use this torrent's data
    # (F3 rule), sorted; non-empty means the data is never deleted in this run
    shares_data_with_unread: tuple[TorrentKey, ...] = ()


@dataclass(frozen=True, slots=True)
class PlannedAction:
    key: TorrentKey
    name: str
    action: RuleAction
    delete_data: bool
    tag: str | None
    size_bytes: int
    reclaimable_bytes: int
    rule_id: int
    superseded_at: datetime
    # SPEC 5.6 X10: members of one data group share a group id and run consecutively (cross-seeds first, arr-grabbed
    # last); a FAILED/ABORTED member makes execute() return ABORTED for the group's remaining members
    group: str | None = None


@dataclass(frozen=True, slots=True)
class DeferredAction:
    key: TorrentKey
    reason: Reason  # CAP_REACHED | NOT_APPROVED | REPORT_MODE | GROUP_INCOMPLETE


@dataclass(frozen=True, slots=True)
class ActionPlan:
    actions: tuple[PlannedAction, ...]  # ordered: superseded_at asc, then key
    deferred: tuple[DeferredAction, ...]


@dataclass(frozen=True, slots=True)
class ActionResult:
    planned: PlannedAction
    status: ActionStatus
    executed_at: datetime | None
    bytes_freed: int  # reclaimable_bytes on OK with delete_data, else 0
    error: str | None = None


class EngineProtocol(Protocol):
    def detect(self, snapshot: ScanSnapshot, now: datetime) -> list[TorrentAssessment]:
        """Superseded detection, SPEC section 5. Sorted by key."""
        ...

    def evaluate(
        self,
        assessments: Sequence[TorrentAssessment],
        snapshot: ScanSnapshot,
        policy: Policy,
        now: datetime,
    ) -> list[CandidateDecision]:
        """Safety rules, SPEC section 6, for assessments with superseded=True. Sorted by key."""
        ...

    def plan(
        self,
        decisions: Sequence[CandidateDecision],
        *,
        mode: Mode,
        approved: Collection[TorrentKey],
        max_actions: int,
    ) -> ActionPlan:
        """REPORT: no actions, every ELIGIBLE deferred REPORT_MODE. MANUAL: only ELIGIBLE keys in
        ``approved``; the rest NOT_APPROVED. AUTO: every ELIGIBLE. Then cap at max_actions (CAP_REACHED)."""
        ...

    def execute(
        self,
        plan: ActionPlan,
        adapters: Mapping[int, DownloadClientAdapter],
        *,
        dry_run: bool,
        clock: Callable[[], datetime],
    ) -> list[ActionResult]:
        """Run the plan in order. dry_run=True: call nothing on adapters, return DRY_RUN for each.
        TorrentNotFoundError -> GONE. ServiceUnreachableError/AuthenticationError -> FAILED for that one and
        ABORTED for the remaining actions of that client. Other IntegrationError -> FAILED, continue.
        Never raises for adapter errors. One result per planned action, same order.
        ``clock()`` supplies executed_at (UTC); tests pass a fixed clock."""
        ...


# Statuses re-exported for convenience
__all__ = [
    "ActionPlan",
    "ActionResult",
    "ActionStatus",
    "CandidateDecision",
    "CrossSeedParent",
    "DecisionStatus",
    "DeferredAction",
    "EngineProtocol",
    "MEDIA_SERVER_CHECK",
    "MediaAssessment",
    "MediaServerCheck",
    "MediaServerMatch",
    "PlannedAction",
    "Reason",
    "TorrentAssessment",
    "TorrentKey",
]
