"""SPEC 5.9 P5 and 5.10 (2.1): what the tracker's own site changes about an unregistered torrent, and "show only"."""

from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

from arrjanitor.contracts.engine import ForceOrder, UnmetRule
from arrjanitor.contracts.models import CandidateKind, DataChoice, DecisionStatus, Mode, ReasonCode, TrackerState
from arrjanitor.contracts.prowlarr import ListingCause, ListingCheck, ListingResult, ListingVerdict
from arrjanitor.engine import detect, evaluate, plan, plan_forced

from ._unreg import NOW, edit, status, turned_on, unregister, vanish, watch
from .test_unregistered import KA, KX, STRICT, codes, current, decide, pair, upgraded

R, V, C = ReasonCode, ListingVerdict, ListingCause
DAY = timedelta(days=1)
KEEPS = current()  # an arr still uses its file, so the data stays
SHOWN = {R.UNREGISTERED_STILL_LISTED, R.LISTING_ABSENT, R.LISTING_MAYBE, R.LISTING_NO_ANSWER}


def check(days_ago: float, verdict: ListingVerdict = V.ABSENT, cause: ListingCause | None = None) -> ListingCheck:
    if verdict is V.NO_ANSWER:
        cause = cause or C.INDEXER_DOWN
    return ListingCheck(NOW - days_ago * DAY, ListingResult(verdict, cause, 9, 3, True), "Example indexer")


TWICE = (check(2), check(1))


def snap(*checks: ListingCheck, w=KEEPS, since=None, show: bool = True, **kw):
    s = unregister(w.snapshot(), [KA], since or watch(10), **kw)
    given = dataclasses.replace(s.unregistered, listings={KA: checks}, auto_show=show)
    return dataclasses.replace(s, unregistered=given)


def auto(*checks: ListingCheck, **kw):
    return decide(snap(*checks, **kw)).auto_removal


def why(a) -> set[ReasonCode]:
    return {r.code for r in a.reasons}


# ----------------------------------------------------------------------------------------- P5: listed


def test_still_listed_waits_with_a_date_and_can_be_forced() -> None:
    d = decide(snap(check(1, V.LISTED)))
    until = NOW + 6 * DAY
    assert d.status is DecisionStatus.WAITING and codes(d)[0] is R.UNREGISTERED_STILL_LISTED
    assert d.eligible_at == until and "still listed" in d.reasons[0].message
    assert d.unmet == (UnmetRule(R.UNREGISTERED_STILL_LISTED, None, None, None, until),) and d.force_blockers == ()
    assert plan([d], mode=Mode.AUTO, approved=[KA], max_actions=9).actions == ()
    assert len(plan_forced([d], [ForceOrder(KA)]).plan.actions) == 1


def test_still_listed_warns_of_hit_and_run_like_an_unproven_message() -> None:
    fresh = {"seeding_time": timedelta(0), "ratio": 0.0}
    assert decide(snap(check(1, V.LISTED), w=current(**fresh))).hit_and_run
    done = decide(snap(check(1, V.LISTED), w=current(seeding_time=timedelta(days=10**5))))
    assert not done.hit_and_run


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ((), None),
        ((check(1, V.LISTED),), R.UNREGISTERED_STILL_LISTED),
        ((check(7, V.LISTED),), R.UNREGISTERED_STILL_LISTED),
        ((check(7.01, V.LISTED),), None),  # too old
        ((check(3, V.LISTED), check(1)), R.LISTING_ABSENT),  # a copy that lagged behind has caught up
        ((check(3), check(1, V.LISTED)), R.UNREGISTERED_STILL_LISTED),
        ((check(3, V.LISTED), check(1, V.NO_ANSWER)), R.UNREGISTERED_STILL_LISTED),  # "no answer" ends nothing
        ((check(3, V.LISTED), check(1, V.MAYBE_LISTED)), R.LISTING_MAYBE),
        ((check(1, V.NO_ANSWER),), R.LISTING_NO_ANSWER),
        ((check(8, V.LISTED), check(1, V.NO_ANSWER)), R.LISTING_NO_ANSWER),
        ((check(1), check(3, V.LISTED)), R.LISTING_ABSENT),  # the order given does not matter
        ((check(-1, V.LISTED),), None),  # from the future: the clock was wrong
        ((check(11, V.LISTED), check(10.5)), None),  # before the tracker's message
    ],
)
def test_the_last_valid_answer_counts(checks, expected) -> None:
    d = decide(snap(*checks))
    assert SHOWN & set(codes(d)) == ({expected} if expected else set())
    listed = expected is R.UNREGISTERED_STILL_LISTED
    assert d.status is (DecisionStatus.WAITING if listed else DecisionStatus.ELIGIBLE)


@pytest.mark.parametrize("cause", list(ListingCause))
def test_no_answer_changes_nothing_and_says_why(cause) -> None:
    d = decide(snap(check(1, V.NO_ANSWER, cause), show=False))
    plain = decide(snap(show=False))
    rest = tuple(r for r in d.reasons if r.code is not R.LISTING_NO_ANSWER)
    assert dataclasses.replace(d, reasons=rest) == plain
    assert len(d.reasons) == len(plain.reasons) + 1 and "unusable" not in d.reasons[-1].message


def test_absent_and_maybe_only_inform() -> None:
    plain = decide(snap(show=False))
    for v in (V.ABSENT, V.MAYBE_LISTED):
        d = decide(snap(check(1, v), show=False))
        assert (d.status, d.action, d.delete_data, d.requires_approval) == (
            plain.status, plain.action, plain.delete_data, True,
        )  # fmt: skip


def test_the_superseded_path_is_not_affected() -> None:
    from ._world import policy

    s = snap(check(1, V.LISTED), w=upgraded())
    d = decide(s, policy())
    assert d.kind is CandidateKind.SUPERSEDED and d.status is DecisionStatus.ELIGIBLE and d.auto_removal is None
    d = decide(s, STRICT)  # both wait: it stays superseded and says so
    assert d.kind is CandidateKind.SUPERSEDED and R.UNREGISTERED_STILL_LISTED in codes(d)


# ------------------------------------------------------------------------------------------- 5.10 A1


def test_ready() -> None:
    a = auto(*TWICE)
    assert a.ready and a.reasons == () and a.confirmed_at == (NOW - 2 * DAY, NOW - DAY)


def test_ready_decides_nothing() -> None:
    d, plain = decide(snap(*TWICE)), decide(snap(*TWICE, show=False))
    assert dataclasses.replace(d, auto_removal=None) == plain and d.requires_approval
    for mode in Mode:
        assert plan([d], mode=mode, approved=(), max_actions=9).actions == ()


@pytest.mark.parametrize(
    ("checks", "confirmed"),
    [
        ((), 0),
        ((check(1),), 1),
        ((check(1.99), check(1)), 1),  # less than a day apart
        ((check(2), check(1)), 2),
        ((check(9), check(7)), 2),
        ((check(9), check(7.01)), 0),  # the latest is too old
        ((check(3), check(2, V.NO_ANSWER), check(1)), 2),  # neither counts nor resets
        ((check(3), check(2, V.LISTED), check(1)), 1),
        ((check(3), check(2, V.MAYBE_LISTED), check(1)), 1),
        ((check(3), check(2), check(1, V.MAYBE_LISTED)), 0),
        ((check(3), check(2), check(1, V.LISTED)), 0),
        ((check(3), check(2), check(1, V.NO_ANSWER)), 2),
        ((check(12), check(1)), 1),  # the first belongs to an earlier streak
        ((check(4), check(3), check(1)), 2),
    ],
)
def test_confirmed_twice(checks, confirmed) -> None:
    a = auto(*checks)
    assert len(a.confirmed_at) == confirmed and a.ready is (confirmed == 2)
    assert (R.AUTO_NOT_CONFIRMED in why(a)) is (confirmed < 2)


@pytest.mark.parametrize(("working", "ready"), [(4, False), (5, True)])
def test_enough_others_work(working, ready) -> None:
    s = snap(*TWICE, since=watch(9))
    keep = iter(range(working))
    s = edit(s, lambda t: t if t.hash == KA[1] or next(keep, None) is not None else None)
    a = decide(s).auto_removal
    assert a.ready is ready and (R.AUTO_FEW_OTHERS in why(a)) is not ready


def test_data_that_would_be_deleted_is_for_the_owner() -> None:
    d = decide(snap(*TWICE, w=upgraded()))
    assert d.data_choice is DataChoice.DELETE and why(d.auto_removal) == {R.AUTO_DATA_NOT_KEPT}
    d = decide(snap(*TWICE, w=upgraded(), choices={KA: False}))  # an approval's choice is no standing order
    assert not d.auto_removal.ready


@pytest.mark.parametrize("w", [watch(1), watch(10, 2), watch(10, paused=True)])
def test_a_wait_is_named(w) -> None:
    d = decide(snap(check(0.9), check(0), since=w))
    assert d.status is DecisionStatus.WAITING and not d.auto_removal.ready
    assert {r.code for r in d.reasons} & why(d.auto_removal)


def test_never_ready_for_other_answers_of_the_tracker() -> None:
    """Silence, a timeout or an announce in progress never lead here, whatever the site showed."""
    for s in (status("timed out"), status(""), status("", state=TrackerState.UPDATING), status("odd text")):
        x = edit(snap(*TWICE), lambda t, s=s: dataclasses.replace(t, tracker_status=(s,)) if t.hash == KA[1] else t)
        d = decide(x)
        assert d is None or not d.auto_removal.ready
    x = edit(snap(*TWICE), lambda t: dataclasses.replace(t, tracker_count=2) if t.hash == KA[1] else t)
    assert not decide(x).auto_removal.ready


def test_a_vanished_sharer_and_the_setting_off() -> None:
    s = snap(*TWICE, w=pair())
    assert decide(s).auto_removal.ready  # its data stays for X
    gone = vanish(s, KX)
    d = decide(gone)
    assert d.auto_removal is None or not d.auto_removal.ready  # nothing keeps the data any more: the owner decides
    assert decide(snap(*TWICE, show=False)).auto_removal is None


def test_a_check_of_another_torrent_does_not_count() -> None:
    s = unregister(KEEPS.snapshot(), [KA], watch(10))
    given = dataclasses.replace(s.unregistered, listings={KX: TWICE}, auto_show=True)
    assert not decide(dataclasses.replace(s, unregistered=given)).auto_removal.ready


def test_leftovers_without_the_setting() -> None:
    off = dataclasses.replace(turned_on(KEEPS.snapshot()), unregistered=None)
    assert evaluate(detect(off, NOW), off, STRICT, NOW) == []
