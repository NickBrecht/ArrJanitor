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
from enum import StrEnum
from typing import Protocol

from .download_client import DownloadClientAdapter
from .models import (
    ActionStatus,
    CandidateKind,
    DataChoice,
    DecisionStatus,
    MediaRef,
    MediaStatus,
    MessageMark,
    Mode,
    OutageHold,
    Policy,
    ReasonCode,
    RuleAction,
    ScanSnapshot,
    TorrentInfo,
    TrackerClass,
    TrackerStatus,
)
from .prowlarr import ListingResult, SearchAnswer, SearchTarget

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
# SPEC 5.7: classify_message, classify_trackers and tracker_holds exist, and detect/evaluate/plan handle
# ScanSnapshot.unregistered. The runner fails any run with ``clean_unregistered`` on while it is missing.
UNREGISTERED_CHECK = "unregistered_check"
# SPEC 6.8: plan_forced exists and evaluate() fills ``unmet`` and ``force_blockers``. Without it nothing can be forced.
FORCED_REMOVAL = "forced_removal"
# SPEC 5.9, 5.10: search_target and judge_search exist, and evaluate() uses UnregisteredInput.listings and auto_show.
# Without it Prowlarr is not asked.
LISTING_CHECK = "listing_check"
# SPEC 6.9: evaluate() handles rare_max_seeders. The runner fails a run in which it is set while this is missing.
RARE_CHECK = "rare_check"
FORCE_MAX_TORRENTS = 50  # per request, group members included (SPEC 6.8 W4)


@dataclass(frozen=True, slots=True)
class TrackerObservation:
    """Output of classify_trackers(): one per torrent in every client snapshot, sorted by key (SPEC 5.7 U2, U6)."""

    key: TorrentKey
    overall: TrackerClass
    statuses: tuple[tuple[TrackerStatus, TrackerClass], ...]  # in client order; () when nothing was read
    # True only when every configured tracker was reported and says unregistered; False with overall UNREGISTERED
    # means that the client did not report all of them (the torrent waits, UNREGISTERED_OTHER_TRACKERS)
    all_trackers: bool = False


@dataclass(frozen=True, slots=True)
class TrackerHealth:
    """Output of tracker_health(): one per tracker host over all clients read, sorted by host (SPEC 5.7 U5b). Every
    torrent of the host is in exactly one of the four counts."""

    host: str
    working: int  # announce worked, or the client says that no tracker reports an error (``tracker_status`` ())
    problems: int  # TRACKER_PROBLEM and UNKNOWN_ERROR
    unregistered: int
    silent: int  # BLANK entries and NOT_OBSERVED: says nothing either way
    healthy: bool | None  # None: nothing is known (every torrent is silent)

    @property
    def torrents(self) -> int:
        return self.working + self.problems + self.unregistered + self.silent


@dataclass(frozen=True, slots=True)
class TrackerHold:
    """Output of tracker_holds(): one per held tracker host, sorted by host (SPEC 5.7 U5)."""

    host: str
    kind: str  # "unhealthy" (U5b) | "share" (most of the tracker's torrents) | "burst" (many started together)
    unregistered: int  # torrents of this host that are unregistered now
    total: int  # torrents of this host in all clients read
    since: datetime  # newest streak start among the held torrents
    until: datetime | None  # when the last held torrent is let go by time (hold_days); None = not by time
    keys: tuple[TorrentKey, ...]  # held torrents (released ones are not listed), sorted


@dataclass(frozen=True, slots=True)
class HoldProgress:
    """Output of hold_progress(): what the runner keeps about share and burst holds (SPEC 5.7 U5)."""

    holds: Mapping[str, OutageHold]  # by tracker host; to be passed on as ``UnregisteredInput.holds``
    recovered: frozenset[TorrentKey]  # were held until their tracker recovered in this scan: their streaks start again
    let_go: frozenset[TorrentKey]  # their own time is over (hold_days)


@dataclass(frozen=True, slots=True)
class UnregisteredAssessment:
    """Why a torrent counts as unregistered (SPEC 5.7); set by detect() while every reported tracker says so."""

    host: str | None  # first tracker that says so
    message: str  # sanitised display text of that tracker
    since: datetime
    scans: int
    all_trackers: bool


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
    # SPEC 5.7 (only when ScanSnapshot.unregistered is set). Independent of ``superseded``. While it is set,
    # ``media`` and ``media_server_checks`` are filled for torrents that are not superseded, too (U7 needs them).
    unregistered: UnregisteredAssessment | None = None
    unaccounted_files: int = 0  # SPEC 5.8: video files in the torrent that no recorded import accounts for


class UnmetUnit(StrEnum):
    SECONDS = "seconds"
    RATIO = "ratio"
    SCANS = "scans"


@dataclass(frozen=True, slots=True)
class UnmetRule:
    """One waiting rule that is not met, with its real numbers (SPEC 6.8). Exactly the rules that a forced removal
    overrides are listed; everything else that stops a torrent is in ``CandidateDecision.force_blockers``."""

    # SEED_TIME_NOT_MET | RATIO_NOT_MET | SEED_DATA_UNKNOWN | GRACE_NOT_ELAPSED | UNREGISTERED_NOT_PERSISTENT |
    # UNREGISTERED_TRACKER_HOLD | UNREGISTERED_STILL_LISTED
    code: ReasonCode
    unit: UnmetUnit | None  # None for a tracker hold and for "still listed"
    have: float | None  # None = unknown (SEED_DATA_UNKNOWN), or no number applies
    need: float | None
    until: datetime | None = None  # when time alone meets it, if that is known


@dataclass(frozen=True, slots=True)
class AutoRemoval:
    """SPEC 5.10: whether automatic mode would remove this unregistered torrent without asking. Description only."""

    ready: bool
    reasons: tuple[Reason, ...]  # why not; () when ready
    confirmed_at: tuple[datetime, ...] = ()  # checks that found it absent and count, oldest first, at most the first
    # and the latest


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    """Output of evaluate(): one per torrent that is superseded or unregistered (all others are KEEP in detect())."""

    assessment: TorrentAssessment
    status: DecisionStatus
    rule_id: int | None  # None for kind UNREGISTERED: tracker rules do not apply
    rule_name: str | None
    tracker_host: str | None  # host that matched the rule; for UNREGISTERED the host that says so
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
    # SPEC 6.4c: vanished torrents that may use this torrent's data, sorted; the decision is WAITING while non-empty
    shares_data_with_vanished: tuple[TorrentKey, ...] = ()
    # SPEC 5.7
    kind: CandidateKind = CandidateKind.SUPERSEDED
    # True: plan() acts only on a key in ``approved``, also in AUTO mode. Always for UNREGISTERED, and for SUPERSEDED
    # with unaccounted files whose action removes the torrent (SPEC 5.8)
    requires_approval: bool = False
    data_choice: DataChoice | None = None  # U7; None for kind SUPERSEDED
    # SPEC 6.8, description only: they never change status, action or reasons. Filled for WAITING and KEEP.
    unmet: tuple[UnmetRule, ...] = ()
    force_blockers: tuple[Reason, ...] = ()  # why a forced removal is not possible; () = it is
    # the seed time or ratio of its rule is not met, and the tracker may still count that. False for an unregistered
    # torrent only when its wait is complete on a healthy tracker
    hit_and_run: bool = False
    # SPEC 6.9: seeders as TorrentInfo.seeders. ``rare``: at or below the limit that applies, or unknown while a limit
    # applies. Always False for kind UNREGISTERED, for actions that remove nothing, and while no limit applies
    seeders: int | None = None
    rare: bool = False
    auto_removal: AutoRemoval | None = None  # SPEC 5.10; set for kind UNREGISTERED while auto_show is on


@dataclass(frozen=True, slots=True)
class PlannedAction:
    key: TorrentKey
    name: str
    action: RuleAction
    delete_data: bool
    tag: str | None
    size_bytes: int
    reclaimable_bytes: int
    rule_id: int | None  # None for kind UNREGISTERED
    superseded_at: datetime  # ordering time; for kind UNREGISTERED the start of the unregistered streak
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
class ForceOrder:
    """One torrent the owner wants removed now (SPEC 6.8)."""

    key: TorrentKey
    # True: the torrent only, its data stays (also how a single member of a data group is removed alone).
    # False: as the decision says; a decision that deletes data and has a ``data_group`` then needs an order for
    # every member of the group
    keep_data: bool = False


@dataclass(frozen=True, slots=True)
class ForceRefusal:
    key: TorrentKey
    reasons: tuple[Reason, ...]  # non-empty


@dataclass(frozen=True, slots=True)
class ForcePlan:
    """Output of plan_forced(). ``refused`` non-empty means that the request as a whole must not be executed."""

    plan: ActionPlan  # only ordered torrents, never others; ``deferred`` is ()
    refused: tuple[ForceRefusal, ...]  # sorted by key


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
        """Safety rules, SPEC section 6, for assessments that are superseded or unregistered (5.7). Sorted by key."""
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
        ``approved``; the rest NOT_APPROVED. AUTO: every ELIGIBLE, except that a decision with
        ``requires_approval`` needs its key in ``approved`` as in MANUAL. Then cap at max_actions (CAP_REACHED)."""
        ...

    # SPEC 6.8 (capability FORCED_REMOVAL)
    def plan_forced(self, decisions: Sequence[CandidateDecision], orders: Sequence[ForceOrder]) -> ForcePlan:
        """Plan exactly the ordered torrents from ordinary decisions. An order is refused when there is no decision
        for its key, when the decision has ``force_blockers`` that apply to it (one that only protects data does not
        apply with ``keep_data``), when the action is not a removal, or when it would delete data that a member of
        its data group without an order still uses. The limit per run does not apply: the owner confirmed this very
        list, and the API bounds its length (FORCE_MAX_TORRENTS). Data groups run as
        in plan() (same group id, cross-seeds first)."""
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

    # SPEC 5.7 (capability UNREGISTERED_CHECK)
    def classify_message(
        self, message: str, tracker_host: str | None, marks: Sequence[MessageMark] = ()
    ) -> TrackerClass:
        """Class of one error message (U2): the owner's marks, then the built-in phrases. Sanitises again."""
        ...

    def classify_trackers(self, snapshot: ScanSnapshot, marks: Sequence[MessageMark]) -> list[TrackerObservation]:
        """One observation per torrent. Does not need ``snapshot.unregistered``: the runner calls it first and
        updates the streaks (U4) with the result."""
        ...

    def tracker_health(self, observations: Sequence[TrackerObservation], snapshot: ScanSnapshot) -> list[TrackerHealth]:
        """U5b, from the output of classify_trackers() on the same snapshot; needs no watches. The runner uses it to
        pause streaks (U4) and to show it; evaluate() and tracker_holds() use the same function on their snapshot, so
        the verdict before acting is made from the fresh lists."""
        ...

    def tracker_holds(self, snapshot: ScanSnapshot, now: datetime) -> list[TrackerHold]:
        """Outage guard (U5) from ``snapshot.unregistered``; evaluate() uses the same function."""
        ...

    def hold_progress(
        self, observations: Sequence[TrackerObservation], snapshot: ScanSnapshot, now: datetime
    ) -> HoldProgress:
        """The same holds as something to keep until the next scan. The runner asks before it updates the streaks (for
        ``recovered``) and afterwards (for the rest), with the same ``holds``, those of the last scan."""
        ...

    # SPEC 5.9 (capability LISTING_CHECK)
    def search_target(self, torrent: TorrentInfo, release_title: str | None = None) -> SearchTarget | None:
        """How to look for this torrent. ``release_title``: the title under which an arr grabbed it, better than the
        name in the client. None when no title can be read from either."""
        ...

    def judge_search(self, target: SearchTarget, answer: SearchAnswer, control: bool | None) -> ListingResult:
        """P4. ``control``: whether a living torrent of the same tracker was found in the same way in this run; None =
        there was none to look for. Used for the control itself with ``control=True``: it was found when the verdict is
        LISTED or, on an indexer without hashes, MAYBE_LISTED."""
        ...


# Statuses re-exported for convenience
__all__ = [
    "ActionPlan",
    "ActionResult",
    "ActionStatus",
    "AutoRemoval",
    "CandidateDecision",
    "CrossSeedParent",
    "DecisionStatus",
    "DeferredAction",
    "EngineProtocol",
    "FORCED_REMOVAL",
    "FORCE_MAX_TORRENTS",
    "ForceOrder",
    "ForcePlan",
    "ForceRefusal",
    "LISTING_CHECK",
    "MEDIA_SERVER_CHECK",
    "MediaAssessment",
    "MediaServerCheck",
    "MediaServerMatch",
    "PlannedAction",
    "RARE_CHECK",
    "Reason",
    "TorrentAssessment",
    "TorrentKey",
    "TrackerHealth",
    "TrackerHold",
    "TrackerObservation",
    "UNREGISTERED_CHECK",
    "UnmetRule",
    "UnmetUnit",
    "UnregisteredAssessment",
]
