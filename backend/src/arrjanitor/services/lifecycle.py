"""Candidate status transitions (SPEC 6.6). Pure functions; unit-tested in tests/api/test_lifecycle.py."""

from __future__ import annotations

from datetime import datetime

from arrjanitor.api.schemas import CandidateStatus as S
from arrjanitor.api.schemas import CandidateVerb as V
from arrjanitor.contracts.models import ActionStatus, CandidateKind, DecisionStatus, Mode
from arrjanitor.db import models

STICKY = frozenset({S.SKIPPED, S.EXCLUDED, S.DONE, S.GONE})
ACTIVE = frozenset({S.WAITING, S.ELIGIBLE, S.PENDING_APPROVAL, S.APPROVED, S.FAILED})  # count as reclaimable
READY = frozenset({S.ELIGIBLE, S.PENDING_APPROVAL, S.APPROVED})

VERB_FROM: dict[V, frozenset[S]] = {
    V.APPROVE: frozenset({S.PENDING_APPROVAL, S.FAILED}),
    V.SKIP: frozenset({S.WAITING, S.ELIGIBLE, S.PENDING_APPROVAL, S.APPROVED, S.FAILED}),
    V.EXCLUDE: frozenset(set(S) - {S.DONE, S.GONE, S.EXCLUDED}),
    V.CANCEL: frozenset({S.WAITING, S.APPROVED}),
    V.RESET: frozenset({S.SKIPPED, S.APPROVED, S.EXCLUDED}),
}
VERB_TO: dict[V, S] = {
    V.APPROVE: S.APPROVED,
    V.SKIP: S.SKIPPED,
    V.EXCLUDE: S.EXCLUDED,
    V.CANCEL: S.WAITING,
    V.RESET: S.WAITING,
}


def next_status(
    prev: S | None,
    decision: DecisionStatus,
    mode: Mode,
    result: ActionStatus | None = None,
    *,
    needs_approval: bool = False,
) -> S:
    """Status after a run for a superseded or unregistered torrent. ``result`` = real execution result (never
    DRY_RUN). ``needs_approval`` (SPEC 5.7 U8): automatic mode asks for this one like manual mode."""
    if prev in STICKY:
        return prev
    # what happened first: a forced removal acts on torrents that are still waiting (SPEC 6.8)
    if result is ActionStatus.OK:
        return S.DONE
    if result is ActionStatus.GONE:
        return S.GONE
    if result is ActionStatus.FAILED:
        return S.FAILED
    if decision is DecisionStatus.KEEP:
        return S.KEPT
    if decision is DecisionStatus.WAITING:
        return S.WAITING
    if mode is Mode.MANUAL or (needs_approval and mode is Mode.AUTO):
        return S.APPROVED if prev is S.APPROVED else S.PENDING_APPROVAL
    if mode is Mode.AUTO and prev is S.FAILED:
        return S.FAILED
    return S.ELIGIBLE


def status_when_not_superseded(prev: S, torrent_present: bool) -> S:
    if prev in STICKY:
        return prev
    return S.NOT_SUPERSEDED if torrent_present else S.GONE


def reappears(status: S, planned_action: str | None, seen_absent: bool) -> bool:
    """SPEC 6.6: a listed torrent with this candidate came back after it was gone or removed."""
    if status is S.GONE:
        return True
    return status is S.DONE and seen_absent and planned_action in ("remove_with_data", "remove_keep_data")


def reopens(status: S | None, planned_action: str | None, kind: CandidateKind) -> bool:
    """SPEC 6.6: ``done`` after pause or tag ends the superseded path only; the tracker deleting the torrent later is
    something new."""
    return status is S.DONE and planned_action in ("pause", "tag") and kind is CandidateKind.UNREGISTERED


def revive(cand: models.Candidate, now: datetime) -> None:
    """SPEC 6.6: forget every decision and result; the caller computes the status as for a new candidate."""
    cand.status = S.NOT_SUPERSEDED.value
    cand.decided_by = cand.decided_at = cand.approval_revoked = cand.owner_delete_data = None
    cand.executed_at = cand.result_message = cand.removal_confirmed = cand.absent_since = None
    cand.advance_approval = None
    cand.reappeared_at = now


def status_on_mode_change(prev: S, mode: Mode, needs_approval: bool = False) -> S:
    """Re-plan the existing queue when the mode changes, without a scan (SPEC 6.6 "mode change").

    Only ready statuses move; everything else (waiting, failed, sticky, kept, not_superseded) is unchanged.
    manual: eligible -> pending_approval (approved stays approved). automatic and report: pending_approval and
    approved -> eligible (automatic acts on every eligible candidate anyway; report clears approvals).
    """
    if mode is Mode.MANUAL or (needs_approval and mode is Mode.AUTO):
        return S.PENDING_APPROVAL if prev is S.ELIGIBLE else prev
    if prev in (S.PENDING_APPROVAL, S.APPROVED):
        return S.ELIGIBLE
    return prev


# How destructive an action is; an approval covers the action the owner saw and anything less destructive.
_ACTION_RANK = {"tag": 0, "pause": 1, "remove_keep_data": 2, "remove_with_data": 3}


def approval_covers(approved_action: str | None, approved_delete: bool, action: str | None, delete: bool) -> bool:
    """SPEC 6.6: an approval stops covering a candidate whose action became more destructive since approval
    (e.g. data kept for a possible linked copy, then the owner declares hardlinks and the data would be deleted)."""
    if action is None:
        return True  # not actionable (waiting/keep): nothing would run on this approval
    if approved_action is None or approved_action not in _ACTION_RANK or action not in _ACTION_RANK:
        return approved_action == action and (approved_delete or not delete)
    if delete and not approved_delete:
        return False
    return _ACTION_RANK[action] <= _ACTION_RANK[approved_action]
