"""The one place that turns a candidate into words (SPEC 8.9). The UI shows the result as it is.

Built from the structured fields of ``CandidateOut``. A value that is not known is left out, never guessed. Dates are
UTC days. Notes are display only: nothing here is read by a decision.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from arrjanitor.api.schemas import (
    CandidateNoteOut,
    CandidateOut,
    CandidateStatus,
    NoteCode,
)
from arrjanitor.contracts.models import (
    CandidateKind,
    DataChoice,
    MediaStatus,
    ReasonCode,
    RuleAction,
    TorrentState,
)

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_ACTION = {
    RuleAction.REMOVE_WITH_DATA: "remove the torrent and its data",
    RuleAction.REMOVE_KEEP_DATA: "remove the torrent and keep its data",
    RuleAction.PAUSE: "pause the torrent",
    RuleAction.TAG: "label the torrent",
}
_ACTION_DONE = {
    RuleAction.REMOVE_WITH_DATA: "removed with its data",
    RuleAction.REMOVE_KEEP_DATA: "removed, data kept",
    RuleAction.PAUSE: "paused",
    RuleAction.TAG: "labelled",
}


def day(t: datetime) -> str:
    t = t.astimezone(UTC) if t.tzinfo else t.replace(tzinfo=UTC)
    return f"{t.day} {_MONTHS[t.month - 1]} {t.year}"


def span(d: timedelta) -> str:
    hours = int(d.total_seconds() // 3600)
    n, unit = (hours // 24, "day") if hours >= 48 else (hours, "hour")
    return f"{n} {unit}{'' if n == 1 else 's'}"


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _what_happened(c: CandidateOut) -> str:
    u = c.unregistered
    if c.kind is CandidateKind.UNREGISTERED and u is not None:
        who = u.tracker_host or "The tracker"
        return f"{who} says '{u.message}' since {day(u.since)} ({_count(u.scans, 'scan')})"
    if c.is_cross_seed and c.cross_seed_parents:
        n = len(c.cross_seed_parents)
        what = c.cross_seed_parents[0].name if n == 1 else f"{n} torrents"
        return f"Cross-seed of {what}, replaced on {day(c.superseded_at)}"
    replaced = [m for m in c.media if m.status is MediaStatus.REPLACED and m.replaced_at is not None]
    if not replaced:
        return f"Replaced on {day(c.superseded_at)}"
    last = max(replaced, key=lambda m: m.replaced_at or c.superseded_at)
    by = f" by {last.replaced_by_title}" if last.replaced_by_title else ""
    if len(c.media) == 1:
        return f"Replaced on {day(last.replaced_at)}{by}"
    if len(replaced) == len(c.media):
        return f"All {len(c.media)} items replaced, the last on {day(last.replaced_at)}{by}"
    return f"{len(replaced)} of {len(c.media)} items replaced, the last on {day(last.replaced_at)}{by}"


def _waits(c: CandidateOut) -> str:
    codes = {r.code for r in c.reasons}
    if ReasonCode.NO_TRACKER_HOST in codes:
        return "the client reports no tracker for it, so remove it by hand or exclude it"
    if ReasonCode.VANISHED_SHARER in codes and c.shares_data_with_vanished:
        v = max(c.shares_data_with_vanished, key=lambda x: x.hold_until)
        text = (
            f"waits until {day(v.hold_until)}, because {v.name} has the same data and recently left the list of "
            f"{v.client_name or 'its client'}"
        )
        if c.approval_revoked is not None and c.approval_revoked.cause == "vanished_sharer":
            text += "; your approval was withdrawn, approve again after that"
        return text
    u = c.unregistered
    if c.kind is CandidateKind.UNREGISTERED and u is not None:
        withdrawn = c.approval_revoked is not None and c.approval_revoked.cause == "tracker_hold"
        end = "; your approval was withdrawn, approve again after that" if withdrawn else ""
        if ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY in codes:
            return f"waits, because this tracker has problems; the waiting time starts again when it works{end}"
        if ReasonCode.UNREGISTERED_TRACKER_HOLD in codes:
            return f"held back, because many torrents of this tracker were reported at once{end}"
        if ReasonCode.UNREGISTERED_NOT_CONFIRMED in codes:
            return "waits, because the client shows no answer from the tracker right now"
        if ReasonCode.UNREGISTERED_OTHER_TRACKERS in codes:
            return "waits, because the client does not show what its other trackers say"
        if ReasonCode.UNREGISTERED_NOT_PERSISTENT in codes:
            return f"waits until it has been seen in {u.required_scans} scans and until {day(u.confirmed_from)}"
    needs = []
    if ReasonCode.SEED_TIME_NOT_MET in codes:
        needs.append("more seeding time")
    if ReasonCode.RATIO_NOT_MET in codes:
        needs.append("a higher ratio" + (f" (now {c.ratio:.2f})" if c.ratio is not None else ""))
    if ReasonCode.SEED_DATA_UNKNOWN in codes:
        needs.append("seeding data the client does not report")
    if ReasonCode.GRACE_NOT_ELAPSED in codes:
        needs.append("the grace period")
    if ReasonCode.GROUP_WAITING in codes and not needs:
        needs.append("the other torrents with the same data")
    text = "waits for " + (" and ".join(needs) if needs else "its safety rules")
    if c.tracker_host:
        text += f" ({c.tracker_host})"
    if c.eligible_at is not None:
        text += f", until {day(c.eligible_at)} at the earliest"
    return text


def _kept_data(c: CandidateOut) -> str:
    if c.kind is CandidateKind.UNREGISTERED and c.unregistered is not None and not c.delete_data:
        if c.unregistered.data_choice is DataChoice.KEEP:
            return ", unless you choose to delete it"
    return ""


def _what_follows(c: CandidateOut) -> str:
    codes = {r.code for r in c.reasons}
    action = _ACTION.get(c.planned_action, "act on it") if c.planned_action else "act on it"
    s = c.status
    if s is CandidateStatus.WAITING:
        return _waits(c)
    if ReasonCode.FILE_LISTS_INCOMPLETE in codes and s in (
        CandidateStatus.ELIGIBLE,
        CandidateStatus.PENDING_APPROVAL,
        CandidateStatus.APPROVED,
    ):
        return "waits until every torrent's file list has been read"
    if s is CandidateStatus.ELIGIBLE:
        if ReasonCode.REPORT_MODE in codes:
            return f"passes every check; report mode does not {action}"
        return f"passes every check; the next scan can {action}"
    if s is CandidateStatus.PENDING_APPROVAL:
        again = ""
        if c.approval_revoked is not None:
            changed = c.approval_revoked.cause == "more_destructive"
            again = " again, because the action changed" if changed else " again"
        files = ""
        if c.unaccounted_files:
            n = c.unaccounted_files
            files = f"; {_count(n, 'video file')} in it {'matches' if n == 1 else 'match'} no import, so check it first"
        return f"waits for your approval{again} to {action}{_kept_data(c)}{files}"
    if s is CandidateStatus.APPROVED:
        return f"approved; the next scan will {action}"
    if s is CandidateStatus.SKIPPED:
        return "skipped until you reset it"
    if s is CandidateStatus.EXCLUDED:
        return "excluded; never acted on"
    if s is CandidateStatus.DONE:
        done = _ACTION_DONE.get(c.planned_action, "done") if c.planned_action else "done"
        when = f" on {day(c.executed_at)}" if c.executed_at else ""
        return f"{done}{when}" + ("; not confirmed by the client yet" if c.removal_confirmed is False else "")
    if s is CandidateStatus.FAILED:
        return "the last attempt failed" + (f": {c.result_message}" if c.result_message else "")
    if s is CandidateStatus.GONE:
        return "no longer in the client"
    if s is CandidateStatus.NOT_SUPERSEDED:
        return (
            "no longer reported as removed"
            if c.kind is CandidateKind.UNREGISTERED
            else "no longer replaced, the library uses it"
        )
    why = next((r.message.rstrip(".") for r in c.reasons), "")
    return "kept" + (f": {why}" if why else "")


def sentence(c: CandidateOut) -> str:
    return f"{_what_happened(c)}; {_what_follows(c)}."


# ------------------------------------------------------------------------------------------------- notes

READDED = timedelta(hours=24)
CLOCK_GAP = timedelta(days=7)


def notes(
    c: CandidateOut, added_at: datetime | None, state: str | TorrentState | None, now: datetime
) -> list[CandidateNoteOut]:
    """``seeding_clock_reset`` (SPEC 8.9)."""
    if c.seeding_time_s is None:
        return []
    seeded = timedelta(seconds=c.seeding_time_s)
    imported = min((m.imported_at for m in c.media), default=None) if not c.is_cross_seed else None
    later = [t for t in (added_at, c.completed_at) if t is not None and imported is not None and t - imported > READDED]
    if imported is not None and later:
        return [
            CandidateNoteOut(
                code=NoteCode.SEEDING_CLOCK_RESET,
                message=(
                    f"Imported on {day(imported)}, but the client has it since {day(min(later))} and counts "
                    f"{span(seeded)} of seeding: it was probably added again, so the client's clock started over."
                ),
            )
        ]
    start = min((t for t in (imported, c.completed_at) if t is not None), default=None)
    if start is None or state != TorrentState.SEEDING:
        return []
    age = now - start
    if seeded * 2 < age and age - seeded >= CLOCK_GAP:
        return [
            CandidateNoteOut(
                code=NoteCode.SEEDING_CLOCK_RESET,
                message=(
                    f"The client counts {span(seeded)} of seeding, but the torrent is complete since {day(start)}. Its "
                    "clock may have started over; a torrent that was paused, or a client that was off, looks the same."
                ),
            )
        ]
    return []
