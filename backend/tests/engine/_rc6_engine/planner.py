"""Planning (SPEC 6.5): which ELIGIBLE decisions become actions this run."""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Sequence
from datetime import datetime

from arrjanitor.contracts.engine import (
    ActionPlan,
    CandidateDecision,
    DeferredAction,
    ForceOrder,
    ForcePlan,
    ForceRefusal,
    PlannedAction,
    Reason,
    TorrentKey,
)
from arrjanitor.contracts.models import CandidateKind, DecisionStatus, Mode, ReasonCode, RuleAction, normalize_hash

from ._common import as_utc

_FAR_FUTURE = datetime.max


def _norm_key(key: TorrentKey) -> TorrentKey:
    return (key[0], normalize_hash(key[1]) or "")


def _since(d: CandidateDecision) -> datetime | None:
    """When the torrent became a candidate: the start of its unregistered streak, or when it was superseded."""
    if d.kind is CandidateKind.UNREGISTERED:
        return d.assessment.unregistered.since if d.assessment.unregistered is not None else None
    return d.assessment.superseded_at if d.assessment.superseded else None


def _needs_approval(d: CandidateDecision, mode: Mode) -> bool:
    """Unregistered torrents need the owner's approval in every mode (SPEC 5.7 U8)."""
    return mode is not Mode.AUTO or d.requires_approval is not False or d.kind is not CandidateKind.SUPERSEDED


def _order(d: CandidateDecision) -> tuple[datetime, TorrentKey]:
    at = _since(d)
    return (as_utc(at) if at else as_utc(_FAR_FUTURE), d.assessment.key)


def plan(
    decisions: Sequence[CandidateDecision],
    *,
    mode: Mode,
    approved: Collection[TorrentKey],
    max_actions: int,
) -> ActionPlan:
    """REPORT: no actions, every ELIGIBLE deferred REPORT_MODE. MANUAL: only ELIGIBLE keys in ``approved``;
    the rest NOT_APPROVED. AUTO: every ELIGIBLE, except that a decision that requires approval (every unregistered
    torrent) needs its key in ``approved`` as in MANUAL. Then cap at max_actions (CAP_REACHED)."""
    mode = Mode(mode)
    approved_keys = {_norm_key(k) for k in approved}
    seen: set[TorrentKey] = set()
    eligible: list[CandidateDecision] = []
    for d in sorted(decisions, key=_order):
        key = _norm_key(d.assessment.key)
        if key in seen:  # never plan the same torrent twice
            continue
        seen.add(key)
        if d.status is DecisionStatus.ELIGIBLE and d.action is not None and _since(d) is not None:
            eligible.append(d)

    units = _units(eligible)
    chosen: list[list[CandidateDecision]] = []
    deferred: list[DeferredAction] = []
    for unit in units:
        if mode is Mode.REPORT:
            for d in unit:
                deferred.append(
                    DeferredAction(
                        d.assessment.key, Reason(ReasonCode.REPORT_MODE, "Report-only mode: no action taken")
                    )
                )
            continue
        if isinstance(unit, _Incomplete):
            for d in unit:
                deferred.append(DeferredAction(d.assessment.key, Reason(ReasonCode.GROUP_INCOMPLETE, unit.why)))
            continue
        missing = [d for d in unit if _needs_approval(d, mode) and _norm_key(d.assessment.key) not in approved_keys]
        if missing:
            n = len(unit)
            for d in unit:
                if d in missing:
                    deferred.append(
                        DeferredAction(d.assessment.key, Reason(ReasonCode.NOT_APPROVED, "Waiting for approval"))
                    )
                else:
                    deferred.append(
                        DeferredAction(
                            d.assessment.key,
                            Reason(
                                ReasonCode.GROUP_INCOMPLETE,
                                f"Removed together with {n - 1} torrent(s) that share its data; "
                                f"{len(missing)} of them not approved yet",
                            ),
                        )
                    )
            continue
        chosen.append(unit)

    cap = max(0, int(max_actions))
    actions: list[PlannedAction] = []
    for unit in chosen:
        n = len(unit)
        if len(actions) + n > cap:
            if n > 1 and n > cap:
                why = (
                    f"A group of {n} torrents with the same data is removed together, which exceeds the per-run "
                    f"limit of {cap}; raise the limit to remove it"
                )
            elif n > 1:
                why = f"Per-run limit of {cap} action(s) reached; this group of {n} runs next time"
            else:
                why = f"Per-run limit of {cap} action(s) reached; next run"
            for d in unit:
                deferred.append(DeferredAction(d.assessment.key, Reason(ReasonCode.CAP_REACHED, why)))
            continue
        group = _group_id(unit) if n > 1 else None
        for i, d in enumerate(unit):
            actions.append(_planned(d, group, keep_data=_covered_later(d, unit[i + 1 :])))
    return ActionPlan(actions=tuple(actions), deferred=tuple(deferred))


# 6.8 W2: these protect only data, so they do not stop a removal that keeps it
_DATA_ONLY = frozenset({ReasonCode.VANISHED_SHARER, ReasonCode.FILE_LISTS_INCOMPLETE})
_REMOVALS = (RuleAction.REMOVE_WITH_DATA, RuleAction.REMOVE_KEEP_DATA)


def plan_forced(decisions: Sequence[CandidateDecision], orders: Sequence[ForceOrder]) -> ForcePlan:
    """SPEC 6.8: plan exactly the ordered torrents from ordinary decisions, in the order of plan(). Any refusal means
    that the caller must not execute anything."""
    by_key: dict[TorrentKey, CandidateDecision] = {}
    for d in decisions:
        by_key.setdefault(_norm_key(d.assessment.key), d)
    keep = {_norm_key(o.key): o.keep_data is not False for o in orders}
    refused: dict[TorrentKey, list[Reason]] = {}
    chosen: list[CandidateDecision] = []
    for key in sorted(keep):
        d = by_key.get(key)
        if d is None:
            refused[key] = [
                Reason(ReasonCode.STILL_CURRENT, "It is not a candidate any more: nothing says it can be removed")
            ]
            continue
        deletes = d.delete_data and d.action is RuleAction.REMOVE_WITH_DATA and not keep[key]
        why = [r for r in d.force_blockers if deletes or r.code not in _DATA_ONLY]
        if d.status is DecisionStatus.KEEP and not why:
            why = list(d.reasons)
        if not why and (d.action not in _REMOVALS or _since(d) is None):
            what = d.action.value if d.action is not None else "nothing"
            why = [Reason(ReasonCode.NOT_APPROVED, f"Its rule does not remove torrents (action: {what})")]
        if why:
            refused[key] = why
            continue
        if not deletes and d.action is RuleAction.REMOVE_WITH_DATA:
            d = dataclasses.replace(
                d, action=RuleAction.REMOVE_KEEP_DATA, delete_data=False, reclaimable_bytes=0, data_group=()
            )
        chosen.append(d)
    # a torrent whose data goes with its group needs every other member to go with the data in this request, too
    while True:
        together = {_norm_key(d.assessment.key) for d in chosen if d.delete_data and d.data_group}
        broken = [d for d in chosen if d.delete_data and not {_norm_key(m) for m in d.data_group} <= together]
        if not broken:
            break
        for d in broken:
            text = "Other torrents share its data and do not go with it in this request; its data can only be kept"
            refused[_norm_key(d.assessment.key)] = [Reason(ReasonCode.GROUP_INCOMPLETE, text)]
        chosen = [d for d in chosen if d not in broken]
    actions: list[PlannedAction] = []
    for unit in _units(sorted(chosen, key=_order)):
        group = _group_id(unit) if len(unit) > 1 else None
        for i, d in enumerate(unit):
            actions.append(_planned(d, group, keep_data=_covered_later(d, unit[i + 1 :])))
    return ForcePlan(
        ActionPlan(tuple(actions), ()), tuple(ForceRefusal(k, tuple(v)) for k, v in sorted(refused.items()))
    )


class _Incomplete(list):
    why: str = ""


def _units(eligible: list[CandidateDecision]) -> list[list[CandidateDecision]]:
    """Single decisions, and data groups (SPEC 5.6 X10) as one unit at the position of their first member:
    cross-seeds first, arr-grabbed torrents last. A group with a member that is not ELIGIBLE here is incomplete."""
    by_key = {_norm_key(d.assessment.key): d for d in eligible}
    placed: set[TorrentKey] = set()
    units: list[list[CandidateDecision]] = []
    for d in eligible:
        key = _norm_key(d.assessment.key)
        if key in placed:
            continue
        if not (d.delete_data and d.data_group):
            placed.add(key)
            units.append([d])
            continue
        members = {key}
        todo = [d]
        incomplete = False
        while todo:  # members of members belong to the same group
            x = todo.pop()
            for m in x.data_group:
                mk = _norm_key(m)
                if mk in members:
                    continue
                members.add(mk)
                md = by_key.get(mk)
                if md is None or not (md.delete_data and md.data_group):
                    incomplete = True  # not eligible to delete data here: the data cannot go yet
                else:
                    todo.append(md)
        placed |= members
        ds = [by_key[k] for k in sorted(members) if k in by_key]
        ds.sort(key=lambda x: (not x.assessment.cross_seed_parents, x.assessment.key))
        if incomplete:
            unit = _Incomplete(ds)
            unit.why = "A torrent with the same data is not eligible in this plan; the group waits"
            units.append(unit)
        else:
            units.append(ds)
    return units


def _group_id(unit: list[CandidateDecision]) -> str:
    k = min(d.assessment.key for d in unit)
    return f"{k[0]}:{k[1]}"


def _covered_later(d: CandidateDecision, later: list[CandidateDecision]) -> bool:
    """X11 safety: a member that may hold the very same files as a member running after it (path overlap in the
    same client, or an F3 match in another client, which may be the same files under another mount) is removed
    without data. Its data is deleted by the later member, so no data delete ever runs while a torrent that may
    need those files is still present, and a failure part-way leaves nothing half deleted. Possible linked copies
    (another directory, same client) delete their own data first: removing a symlink or a hardlink never touches
    the original, which runs last."""
    same = {_norm_key((d.assessment.key[0], h)) for h in d.shares_data_with}
    same |= {_norm_key(k) for k in d.shares_data_with_other_clients}
    return any(_norm_key(x.assessment.key) in same for x in later)


def _planned(d: CandidateDecision, group: str | None, keep_data: bool = False) -> PlannedAction:
    since = _since(d)
    assert d.action is not None and since is not None
    delete_data = d.action is RuleAction.REMOVE_WITH_DATA and d.delete_data and not keep_data
    action = RuleAction.REMOVE_KEEP_DATA if keep_data and d.action is RuleAction.REMOVE_WITH_DATA else d.action
    return PlannedAction(
        key=d.assessment.key,
        name=d.assessment.name,
        action=action,
        delete_data=delete_data,
        tag=d.action_tag if d.action is RuleAction.TAG else None,  # execute() refuses a TAG with no tag
        size_bytes=d.assessment.size_bytes,
        reclaimable_bytes=d.reclaimable_bytes if delete_data else 0,
        rule_id=d.rule_id,
        superseded_at=since,
        group=group,
    )
