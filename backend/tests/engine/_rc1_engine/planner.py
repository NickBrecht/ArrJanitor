"""Planning (SPEC 6.5): which ELIGIBLE decisions become actions this run."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime

from arrjanitor.contracts.engine import (
    ActionPlan,
    CandidateDecision,
    DeferredAction,
    PlannedAction,
    Reason,
    TorrentKey,
)
from arrjanitor.contracts.models import DecisionStatus, Mode, ReasonCode, RuleAction, normalize_hash

from ._common import as_utc

_FAR_FUTURE = datetime.max


def _norm_key(key: TorrentKey) -> TorrentKey:
    return (key[0], normalize_hash(key[1]) or "")


def _order(d: CandidateDecision) -> tuple[datetime, TorrentKey]:
    at = d.assessment.superseded_at
    return (as_utc(at) if at else as_utc(_FAR_FUTURE), d.assessment.key)


def plan(
    decisions: Sequence[CandidateDecision],
    *,
    mode: Mode,
    approved: Collection[TorrentKey],
    max_actions: int,
) -> ActionPlan:
    """REPORT: no actions, every ELIGIBLE deferred REPORT_MODE. MANUAL: only ELIGIBLE keys in ``approved``;
    the rest NOT_APPROVED. AUTO: every ELIGIBLE. Then cap at max_actions (CAP_REACHED)."""
    mode = Mode(mode)
    approved_keys = {_norm_key(k) for k in approved}
    seen: set[TorrentKey] = set()
    eligible: list[CandidateDecision] = []
    for d in sorted(decisions, key=_order):
        key = _norm_key(d.assessment.key)
        if key in seen:  # never plan the same torrent twice
            continue
        seen.add(key)
        if d.status is DecisionStatus.ELIGIBLE and d.action is not None and d.assessment.superseded:
            eligible.append(d)

    chosen: list[CandidateDecision] = []
    deferred: list[DeferredAction] = []
    for d in eligible:
        key = d.assessment.key
        if mode is Mode.REPORT:
            deferred.append(DeferredAction(key, Reason(ReasonCode.REPORT_MODE, "Report-only mode: no action taken")))
        elif mode is Mode.MANUAL and _norm_key(key) not in approved_keys:
            deferred.append(DeferredAction(key, Reason(ReasonCode.NOT_APPROVED, "Waiting for approval")))
        else:
            chosen.append(d)

    cap = max(0, int(max_actions))
    actions: list[PlannedAction] = []
    for i, d in enumerate(chosen):
        if i >= cap:
            deferred.append(
                DeferredAction(
                    d.assessment.key,
                    Reason(ReasonCode.CAP_REACHED, f"Per-run limit of {cap} action(s) reached; next run"),
                )
            )
            continue
        assert d.action is not None and d.assessment.superseded_at is not None
        delete_data = d.action is RuleAction.REMOVE_WITH_DATA and d.delete_data
        actions.append(
            PlannedAction(
                key=d.assessment.key,
                name=d.assessment.name,
                action=d.action,
                delete_data=delete_data,
                tag=d.action_tag if d.action is RuleAction.TAG else None,  # execute() refuses a TAG with no tag
                size_bytes=d.assessment.size_bytes,
                reclaimable_bytes=d.reclaimable_bytes if delete_data else 0,
                rule_id=d.rule_id,
                superseded_at=d.assessment.superseded_at,
            )
        )
    return ActionPlan(actions=tuple(actions), deferred=tuple(deferred))
