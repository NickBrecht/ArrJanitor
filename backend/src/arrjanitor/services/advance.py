"""Approvals in advance (SPEC 6.7): when they end, what the owner can do with a candidate, and when it is removed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.api.schemas import ApprovalCause, CandidateStatus
from arrjanitor.contracts.engine import CandidateDecision
from arrjanitor.contracts.models import CandidateKind, DecisionStatus, Mode, ReasonCode
from arrjanitor.db import models

from . import daily, lifecycle

S = CandidateStatus
Key = tuple[int, str]

# waits that do not end by themselves: approving in advance would promise something that never happens (V1)
_NEVER_ENDS = {
    ReasonCode.NO_TRACKER_HOST.value: (
        "The client reports no tracker for this torrent, so no rule can be chosen for it: remove it by hand in the "
        "client, or exclude it."
    ),
    ReasonCode.UNREGISTERED_OTHER_TRACKERS.value: (
        "The client does not show what its other trackers say, so this cannot be decided: remove it by hand in the "
        "client, or exclude it."
    ),
}
STILL_LISTED = (
    "The tracker says it is gone, but its own site still lists it. You can approve it when both agree, or remove it "
    "now if you are sure."
)
_UNHEALTHY = ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY.value

SENTENCES = {
    ApprovalCause.MORE_DESTRUCTIVE: "it would now delete more than you approved",
    ApprovalCause.OTHER_KIND: "the reason for the removal changed",
    ApprovalCause.VANISHED_SHARER: "a torrent with the same data left the client's list",
    ApprovalCause.TRACKER_HOLD: "its tracker has problems or reported many torrents at once",
    ApprovalCause.TRACKER_UNHEALTHY: "its tracker has problems, so what it says cannot be believed now",
    ApprovalCause.NO_LONGER_CANDIDATE: "it is no longer a candidate",
    ApprovalCause.KEPT: "it is kept now, because of an exclusion or the cross-seed setting",
    ApprovalCause.MORE_UNACCOUNTED_FILES: "it holds more videos that were never imported than you were shown",
    ApprovalCause.RETURNED: "it was gone from the client and came back",
    ApprovalCause.BECAME_RARE: "it has few seeders now, or their number is unknown",
    ApprovalCause.STILL_LISTED: "the tracker's own site still lists it",
}


def withdrawn(cause: ApprovalCause, at: datetime, from_action: str | None, to_action: str | None) -> dict[str, Any]:
    """Value of ``candidate.approval_revoked`` for an approval in advance."""
    return {
        "at": at.isoformat(),
        "from_action": from_action,
        "to_action": to_action,
        "cause": cause.value,
        "in_advance": True,
        "message": f"Your approval in advance was withdrawn: {SENTENCES[cause]}.",
    }


def end_cause(approval: dict[str, Any], kind: str, d: CandidateDecision) -> ApprovalCause | None:
    """V4 for a torrent that is still a candidate. None = the approval stands (a later date does not end it)."""
    if kind != d.kind.value:
        return ApprovalCause.OTHER_KIND
    if d.status is DecisionStatus.KEEP:
        return ApprovalCause.KEPT
    if d.kind is CandidateKind.UNREGISTERED and any(r.code.value == _UNHEALTHY for r in d.reasons):
        return ApprovalCause.TRACKER_UNHEALTHY
    if any(r.code is ReasonCode.UNREGISTERED_STILL_LISTED for r in d.reasons) and d.kind is CandidateKind.UNREGISTERED:
        return ApprovalCause.STILL_LISTED
    if d.rare and not approval.get("rare"):
        return ApprovalCause.BECAME_RARE
    if d.assessment.unaccounted_files > int(approval["unaccounted_files"]):
        return ApprovalCause.MORE_UNACCOUNTED_FILES
    action = d.action.value if d.action is not None else None
    vanished = d.status is DecisionStatus.WAITING and any(r.code is ReasonCode.VANISHED_SHARER for r in d.reasons)
    if vanished:  # the sharer may come back within the hold (6.4c); what the action is then decides
        return None
    if not lifecycle.approval_covers(approval["action"], bool(approval["delete_data"]), action, d.delete_data):
        return ApprovalCause.MORE_DESTRUCTIVE
    return None


def grant(cand: models.Candidate, actor: str, at: datetime) -> dict[str, Any]:
    return {
        "by": actor,
        "at": at.isoformat(),
        "action": cand.planned_action,
        "delete_data": bool(cand.delete_data),
        "unaccounted_files": cand.unaccounted_files,
        "rare": bool(cand.rare),
        "ready_at": cand.eligible_at.isoformat() if cand.eligible_at else None,
    }


@dataclass(frozen=True)
class Can:
    now: bool
    in_advance: bool
    message: str  # "" when it can be approved now
    force: bool


def can(cand: models.Candidate, mode: Mode, daily_on: bool, contradicted: bool = False) -> Can:
    """V1 and 6.8 W2/W7 for one candidate, from its stored row."""
    status = S(cand.status)
    codes = {r.get("code") for r in cand.reasons or ()}
    data_only = {ReasonCode.VANISHED_SHARER.value, ReasonCode.FILE_LISTS_INCOMPLETE.value}
    open_ = status in (S.WAITING, S.ELIGIBLE, S.PENDING_APPROVAL, S.APPROVED, S.FAILED)
    removes = cand.planned_action in ("remove_with_data", "remove_keep_data")
    blocked = [b for b in cand.force_blockers or () if b.get("code") not in data_only]
    force = open_ and removes and not blocked and mode is not Mode.REPORT
    needs = mode is Mode.MANUAL or (mode is Mode.AUTO and cand.requires_approval)

    def no(message: str, *, now: bool = False, in_advance: bool = False) -> Can:
        return Can(now, in_advance, message, force)

    if status in (S.SKIPPED, S.EXCLUDED):
        what = "You skipped it" if status is S.SKIPPED else "You excluded it"
        return no(f"{what}. Reset it first if you want it removed.")
    if status is S.KEPT:
        return no("It is kept because of an exclusion or the cross-seed setting.")
    if status in (S.DONE, S.GONE, S.NOT_SUPERSEDED):
        return no("There is nothing to approve any more.")
    if mode is Mode.REPORT:
        return no("Report only never removes anything. Change the mode under Settings to approve it.")
    if not needs:
        when = "in the next scan" if status is not S.WAITING else "when it is ready"
        return no(f"Automatic mode removes it by itself {when}; it needs no approval.")
    still_listed = contradicted or ReasonCode.UNREGISTERED_STILL_LISTED.value in codes
    if cand.kind == CandidateKind.UNREGISTERED.value and still_listed:
        return no(STILL_LISTED)
    if status is S.APPROVED:
        if cand.advance_approval is None:
            return no("You approved it; it is removed by the next run.")
        return no("You approved it in advance and it is ready: the daily check removes it.", now=True)
    if status is not S.WAITING:
        return Can(True, False, "", force)
    never = next((text for code, text in _NEVER_ENDS.items() if code in codes), None)
    if never:
        return no(never)
    if cand.kind == CandidateKind.UNREGISTERED.value and _UNHEALTHY in codes:
        return no(
            "Its tracker has problems, so what it says about this torrent cannot be believed now. You can approve it "
            "when the tracker works again."
        )
    if cand.advance_approval is not None:
        return no("You approved it in advance: the daily check removes it when it is ready.")
    if not daily_on:
        return no(
            "It is not ready yet. Turn on the daily check under Settings to approve it in advance, or wait until it is "
            "ready."
        )
    return no(
        "It is not ready yet. You can approve it in advance: the daily check removes it when it is ready.",
        in_advance=True,
    )


# --------------------------------------------------------------------------------------------- the forecast


@dataclass(frozen=True)
class Forecast:
    removal_at: dict[int, datetime]  # candidate id -> the check that will take it
    waits_for: dict[int, list[Key]]  # candidate id -> members of its group that still need an approval
    waiting: int = 0  # approved in advance, not ready
    ready: int = 0
    due_next: int = 0
    runs_next: int = 0
    next_at: datetime | None = None
    last_at: datetime | None = None


def forecast(db: Session, settings: dict, now: datetime, *, running: bool = True) -> Forecast:
    """V3: which check removes what, with the limit per run and the order of plan(). An estimate: every check decides
    afresh. ``running``: the scheduler runs at all."""
    rows = list(db.scalars(select(models.Candidate).where(models.Candidate.advance_approval.is_not(None))))
    rows = [r for r in rows if r.status in (S.WAITING.value, S.APPROVED.value)]
    if not rows:
        on = running and settings["daily_check_enabled"]
        return Forecast({}, {}, next_at=daily.next_due(now, settings["daily_check_time"], daily.zone()) if on else None)
    mode = Mode(settings["mode"])
    by_key = {(c.client_id, c.hash): c for c in rows}
    others = {(int(k[0]), str(k[1])) for r in rows if r.delete_data for k in r.data_group or ()} - by_key.keys()
    if others:
        ids = {k[0] for k in others}
        for c in db.scalars(select(models.Candidate).where(models.Candidate.client_id.in_(ids))):
            if (c.client_id, c.hash) in others:
                by_key[(c.client_id, c.hash)] = c

    def approved(c: models.Candidate | None) -> bool:
        if c is None:
            return False
        needs = mode is Mode.MANUAL or c.requires_approval
        return c.advance_approval is not None or c.status == S.APPROVED.value or not needs

    waits_for: dict[int, list[Key]] = {}
    units: dict[Key, list[models.Candidate]] = {}
    for r in rows:
        members = [(int(k[0]), str(k[1])) for k in r.data_group or ()] if r.delete_data else []
        missing = [k for k in members if not approved(by_key.get(k))]
        if missing:
            waits_for[r.id] = missing
        units.setdefault(min([(r.client_id, r.hash), *members]), []).append(r)
    waiting = sum(r.status == S.WAITING.value for r in rows)
    out = Forecast({}, waits_for, waiting, len(rows) - waiting)
    if not (running and settings["daily_check_enabled"]) or mode is Mode.REPORT:
        return out
    tz, at, cap = daily.zone(), settings["daily_check_time"], int(settings["max_actions_per_run"])
    first = daily.next_due(now, at, tz)
    todo: list[tuple[datetime, Key, list[models.Candidate], int]] = []  # (ready, key, members, size)
    for key, cands in units.items():
        times = [now if c.status == S.APPROVED.value else c.eligible_at for c in cands]
        if any(c.id in waits_for for c in cands) or any(t is None for t in times):
            continue
        size = 1 + (len(cands[0].data_group or ()) if cands[0].delete_data else 0)
        todo.append((max(t for t in times if t is not None), key, cands, size))
    todo.sort(key=lambda x: (min(c.superseded_at for c in x[2]), x[1]))
    due_ids = {c.id for ready, _, cands, _ in todo if ready <= first for c in cands}
    removal_at: dict[int, datetime] = {}
    check, runs_next = first, 0
    todo = [x for x in todo if x[3] <= cap]  # a group larger than the limit never fits (plan() says so)
    while todo:
        room, left = cap, []
        for item in todo:
            ready, _, cands, size = item
            if ready <= check and size <= room:
                room -= size
                removal_at.update({c.id: check for c in cands})
                runs_next += len(cands) if check == first else 0
            else:
                left.append(item)
        if len(left) == len(todo):  # nothing ready yet: go to the check after the next one becomes ready
            check = max(check, min(x[0] for x in left))
        todo, check = left, daily.next_due(check, at, tz)
    last = max((at_ for i, at_ in removal_at.items() if i in due_ids), default=None)
    return Forecast(removal_at, waits_for, waiting, len(rows) - waiting, len(due_ids), runs_next, first, last)


def _day(t: datetime) -> str:
    t = t.astimezone(daily.zone())
    return f"{t.day} {t.strftime('%b')} {t.strftime('%H:%M')}"


def daily_message(f: Forecast, settings: dict) -> str:
    """The numbers of ``f`` in words, with the place where the limit is set."""
    total = f.waiting + f.ready
    if not total:
        return ""
    if f.next_at is None:
        return f"{total} approved in advance, but the daily check is off, so none of them is removed."
    cap = int(settings["max_actions_per_run"])
    if not f.due_next:
        return f"{total} approved in advance, none of them due at the next check on {_day(f.next_at)}."
    text = f"The next check on {_day(f.next_at)} removes {f.runs_next} of {f.due_next} due"
    if f.runs_next < f.due_next:
        rest = f", the last ones on {_day(f.last_at)}" if f.last_at is not None else ""
        text += (
            f"; the rest follow on the next days{rest}, because at most {cap} are removed per run. You can change that "
            "limit under Rules > Global safety"
        )
    return text + "."
