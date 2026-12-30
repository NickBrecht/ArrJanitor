"""SPEC 5.7 U5b (owner request): a tracker with problems must not make its torrents look deleted. Permanent tests: what
must be held, what must not, and a simulation over time. All tracker names are invented."""

from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

from arrjanitor.contracts.models import (
    DecisionStatus,
    MessageMeaning,
    Mode,
    OutageHold,
    ReasonCode,
    TorrentState,
    TrackerState,
    TrackerStatus,
    TrackerWatch,
)
from arrjanitor.engine import classify_trackers, detect, evaluate, plan, tracker_health, tracker_holds

from ._outage import BLANK, HOST, NOT_FOUND, ODD, OK, TIMEOUT, Clock, Outage, simulate, torrents
from ._unreg import NOW, mark, turned_on, watch
from ._world import World, policy


def world(*groups, watches: tuple = (), marks: tuple = (), **kw):
    """``groups``: (count, status[, TrackerWatch]) of the torrents of one tracker."""
    rows = [(g[1], g[2] if len(g) > 2 else None) for g in groups for _ in range(g[0])]
    ts = [dataclasses.replace(t, tracker_status=(s,)) for t, (s, _) in zip(torrents(len(rows)), rows, strict=True)]
    w = World()
    w.torrents[1] = [dataclasses.replace(t, **kw) for t in ts]
    known = {(1, t.hash): x for t, (_, x) in zip(ts, rows, strict=True) if x is not None}
    snap = turned_on(w.snapshot(), known, marks=marks)
    return dataclasses.replace(snap, clients=tuple(dataclasses.replace(c, fetched_at=NOW) for c in snap.clients))


def health(snap):
    marks = snap.unregistered.marks if snap.unregistered is not None else ()
    (x,) = tracker_health(classify_trackers(snap, marks), snap)
    return x


def kinds(snap) -> list[str]:
    return [x.kind for x in tracker_holds(snap, NOW)]


def decisions(snap):
    return evaluate(detect(snap, NOW), snap, policy(), NOW)


OLD = watch(30)  # settled long ago, while the tracker was fine
NEW = watch(0, 1)


# ------------------------------------------------------------------------------- permanent: not held


@pytest.mark.parametrize("unreachable", [0, 1, 2])
@pytest.mark.parametrize("since", [watch(0, 1, baseline=True), watch(3, baseline=True), OLD])
@pytest.mark.parametrize(("total", "gone"), [(660, 8), (660, 30), (113, 1), (250, 1), (1825, 1)])
def test_healthy_trackers_are_not_held(total, gone, since, unreachable) -> None:
    snap = world((gone, NOT_FOUND, since), (unreachable, TIMEOUT), (total - gone - unreachable, OK))
    assert health(snap).healthy is True and kinds(snap) == []
    if since is OLD:
        assert sum(d.status is DecisionStatus.ELIGIBLE for d in decisions(snap)) == gone


def test_old_dead_torrents_do_not_count_against_a_tracker() -> None:
    """A third is dead and was so before; a few others cannot reach the tracker. Without the streaks (nothing is known
    about them) the same picture is a tracker with problems."""
    snap = world((200, NOT_FOUND, OLD), (20, TIMEOUT), (380, OK))
    assert health(snap).healthy is True and kinds(snap) == []
    assert health(dataclasses.replace(snap, unregistered=None)).healthy is False


def test_ignored_messages_are_no_trouble() -> None:
    odd = [mark(ODD.message, MessageMeaning.IGNORE)]
    snap = world((1, NOT_FOUND, OLD), (60, ODD), (40, OK), marks=tuple(odd))
    assert health(snap).healthy is True and kinds(snap) == []
    assert health(world((1, NOT_FOUND, OLD), (60, ODD), (40, OK))).healthy is False


def test_paused_and_queued_torrents_are_not_a_client_that_just_started() -> None:
    w = world((1, NOT_FOUND, OLD), (20, OK), (100, BLANK))
    assert health(w).healthy is None and kinds(w) == ["unhealthy"]
    for state in (TorrentState.PAUSED, TorrentState.QUEUED):
        (c,) = w.clients
        ts = tuple(dataclasses.replace(t, state=state) if t.tracker_status == (BLANK,) else t for t in c.torrents)
        calm = dataclasses.replace(w, clients=(dataclasses.replace(c, torrents=ts),))
        assert health(calm).healthy is True and kinds(calm) == []


# ----------------------------------------------------------------------------------- permanent: held


@pytest.mark.parametrize(
    "since", [NEW, watch(0, 1, baseline=True), watch(30, baseline=True), OLD, watch(30, paused=True)]
)
def test_mixed_answers_hold_everything(since) -> None:
    """60 "not found" and 100 timeouts of 660, also when they were pending or approved before, or when the outage was
    there first."""
    snap = world((60, NOT_FOUND, since), (100, TIMEOUT), (500, OK))
    x = health(snap)
    assert (x.working, x.problems, x.unregistered, x.silent, x.healthy) == (500, 100, 60, 0, False)
    (hold,) = tracker_holds(snap, NOW)
    assert hold.kind == "unhealthy" and hold.until is None and len(hold.keys) == 60
    ds = decisions(snap)
    assert len(ds) == 60 and all(d.status is DecisionStatus.WAITING and d.eligible_at is None for d in ds)
    assert all(ds[0].reasons[0] == d.reasons[0] for d in ds)
    assert ds[0].reasons[0].code is ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY
    assert "100 of 660 torrents report errors" in ds[0].reasons[0].message
    approved = [d.assessment.key for d in ds]
    assert plan(ds, mode=Mode.AUTO, approved=approved, max_actions=10**6).actions == ()


def test_a_tracker_with_problems_cannot_be_released() -> None:
    free = watch(30, guard_released=True)
    (hold,) = tracker_holds(world((3, NOT_FOUND, free), (30, TIMEOUT), (60, OK)), NOW)
    assert hold.kind == "unhealthy" and len(hold.keys) == 3


def test_a_release_does_not_cover_a_new_outage() -> None:
    free = watch(20, guard_released=True)
    snap = world((12, NOT_FOUND, free), (30, NOT_FOUND, NEW), (258, OK))
    (hold,) = tracker_holds(snap, NOW)
    assert len(hold.keys) == 30  # the released ones were settled; every new one is held


@pytest.mark.parametrize(
    ("groups", "healthy", "kind"),
    [
        (((1, NOT_FOUND, OLD),), True, None),  # never held before; see test_the_only_torrent_of_a_tracker
        (((2, NOT_FOUND, OLD),), True, "share"),  # nothing works
        (((1, NOT_FOUND, OLD), (1, TIMEOUT)), False, "unhealthy"),
        (((1, NOT_FOUND, OLD), (5, ODD)), False, "unhealthy"),
        (((1, NOT_FOUND, OLD), (9, BLANK)), None, "unhealthy"),  # client just started
        (((1, NOT_FOUND, OLD), (4, BLANK), (5, OK)), True, None),
        (((3, NOT_FOUND, NEW), (2, TIMEOUT), (15, OK)), False, "unhealthy"),  # 75 % work
        (((1, NOT_FOUND, OLD), (3, TIMEOUT), (27, OK)), False, "unhealthy"),  # a tenth reports errors
        (((1, NOT_FOUND, OLD), (3, TIMEOUT), (28, OK)), True, None),
    ],
)
def test_limits(groups, healthy, kind) -> None:
    snap = world(*groups)
    assert health(snap).healthy is healthy
    assert kinds(snap) == ([] if kind is None else [kind])


def test_the_only_torrent_of_a_tracker() -> None:
    """Nothing shows whether its tracker works, so it is held until the owner releases it, or as long as he chose."""
    for snap in (world((1, NOT_FOUND, watch(5))), going_on(world((1, NOT_FOUND, HELD)), 1)):
        (d,) = decisions(snap)
        assert d.status is DecisionStatus.WAITING and d.eligible_at is None
        assert "we cannot tell a deleted torrent from a tracker problem" in d.reasons[0].message
        assert "until the tracker's other torrents work again, or until you release" in d.reasons[0].message
    (d,) = decisions(world((1, NOT_FOUND, watch(5, guard_released=True))))
    assert d.status is DecisionStatus.ELIGIBLE
    for days, waits in ((6, True), (5, False)):
        (d,) = decisions(limited(world((1, NOT_FOUND, watch(5))), days))
        assert (d.status is DecisionStatus.WAITING) is waits
        assert not waits or d.eligible_at == NOW + timedelta(days=1)


def limited(snap, days: int | None):
    return dataclasses.replace(snap, unregistered=dataclasses.replace(snap.unregistered, hold_days=days))


HELD = watch(100, 77)


def going_on(snap, size: int, lost: int = 0):
    """The torrents with HELD are held since long, by a hold found among ``size``; ``lost`` more of it were removed."""
    held = {k: w.since for k, w in snap.unregistered.watches.items() if w is HELD}
    trouble = held | {(1, f"{i:040x}"): HELD.since for i in range(10**6, 10**6 + lost)}
    holds = {"tracker.example.org": OutageHold(trouble, size, frozenset(held))}
    return dataclasses.replace(snap, unregistered=dataclasses.replace(snap.unregistered, holds=holds))


@pytest.mark.parametrize(
    ("groups", "size", "lost", "held"),
    [
        # the held ones go on, however old and however many torrents were added
        (((8, NOT_FOUND, HELD), (50, OK)), 58, 0, 8),
        (((8, NOT_FOUND, HELD), (500, OK)), 58, 0, 8),
        (((12, NOT_FOUND, HELD), (200, OK)), 212, 0, 12),  # a burst of 5 %, all on one day
        (((26, NOT_FOUND, HELD), (1000, OK)), 1026, 0, 26),
        # enough others work again, but not when the others are only gone
        (((8, NOT_FOUND, HELD), (100, OK)), 108, 0, 0),
        (((8, NOT_FOUND, HELD), (100, OK)), 108, 3, 8),
        (((1, NOT_FOUND, HELD), (18, OK)), 20, 1, 1),
        # ones that were never held are not pulled in, neither by old age nor by a few errors of others
        (((1, NOT_FOUND, OLD), (3, OK)), 0, 0, 0),
        (((1, NOT_FOUND, OLD), (1, TIMEOUT), (17, OK)), 0, 0, 0),
        (((8, NOT_FOUND, HELD), (2, NOT_FOUND, OLD), (50, OK)), 58, 0, 8),
        # one that is reported while the hold goes on is held, too
        (((8, NOT_FOUND, HELD), (1, NOT_FOUND, watch(1)), (50, OK)), 58, 0, 9),
        (((8, NOT_FOUND, HELD), (1, NOT_FOUND, watch(1)), (100, OK)), 108, 0, 0),
        # most of them: then the old ones as well
        (((3, NOT_FOUND, OLD), (6, NOT_FOUND, NEW), (6, OK)), 0, 0, 9),
    ],
)
def test_who_is_held(groups, size, lost, held) -> None:
    snap = world(*groups)
    snap = going_on(snap, size, lost) if size else snap
    assert sum(len(x.keys) for x in tracker_holds(snap, NOW)) == held
    short = tracker_holds(limited(snap, 2), NOW)
    assert sum(len(x.keys) for x in short) <= sum(g[0] for g in groups if len(g) > 2 and g[2] in (NEW, watch(1)))


def test_deletions_that_trickle_in_never_add_up() -> None:
    """One a month for a year on a tracker with 40 torrents: each is offered after 48 hours."""
    clock, turned = Clock(40), {i: 100 + i * 24 * 30 for i in range(12)}
    seen: dict[int, int] = {}
    for hour in range(0, 100 + 24 * 30 * 12, 12):
        for i in clock.scan(hour, lambda i, h=hour: NOT_FOUND if i in turned and h >= turned[i] else OK):
            seen.setdefault(i, hour)
    assert set(seen) == set(turned) and all(48 <= seen[i] - turned[i] <= 72 for i in turned)


@pytest.mark.parametrize("n", [1, 5, 12, 40])
def test_off_means_never_by_time(n) -> None:
    """An outage of 60 days that says "not found" to a third of the torrents, and one that says it to all."""
    for part in (3, 1):
        clock, bad = Clock(n), set(range(0, n, part))
        for hour in range(0, 100 + 24 * 60, 6):
            offered = clock.scan(hour, lambda i, h=hour, bad=bad: NOT_FOUND if i in bad and h >= 100 else OK)
            assert offered == set(), (part, hour)
        for hour in range(100 + 24 * 60, 100 + 24 * 60 + 80, 2):  # over: nothing was ever deleted
            assert clock.scan(hour, lambda i: OK) == set()


@pytest.mark.parametrize("days", [2, 8, 14, 30])
def test_on_lets_go_after_the_chosen_days(days) -> None:
    clock = Clock(12, hold_days=days)
    first = next(h for h in range(0, 24 * 40) if clock.scan(h, lambda i: NOT_FOUND if i < 4 else OK))
    assert first == days * 24, "also the ones that were dead when the setting was turned on"
    assert clock.scan(first + 1, lambda i: NOT_FOUND if i < 4 else OK) == {0, 1, 2, 3}, "and they stay offered"


def test_a_paused_streak_waits_until_it_starts_again() -> None:
    snap = world((1, NOT_FOUND, watch(30, paused=True)), (40, OK))
    (d,) = decisions(snap)
    assert d.status is DecisionStatus.WAITING and d.reasons[0].code is ReasonCode.UNREGISTERED_TRACKER_UNHEALTHY


def test_an_empty_state_counts_as_working_and_other_trackers_do_not() -> None:
    snap = world((5, OK), (1, NOT_FOUND, OLD))
    (c,) = snap.clients
    no_error = dataclasses.replace(c.torrents[0], tracker_status=())
    # the client does not say which of its two trackers failed: that says nothing about this one
    two = dataclasses.replace(
        c.torrents[1], trackers=(f"https://{HOST}/a", "https://other.example/a"), tracker_count=2,
        tracker_status=(TrackerStatus(None, TrackerState.ERROR, "Connection timed out"),),
    )  # fmt: skip
    snap = dataclasses.replace(snap, clients=(dataclasses.replace(c, torrents=(no_error, two, *c.torrents[2:])),))
    x = next(x for x in tracker_health(classify_trackers(snap, ()), snap) if x.host == HOST)
    assert (x.working, x.problems, x.unregistered, x.silent) == (4, 0, 1, 1)


# ------------------------------------------------------------------------------------------ over time


def test_gradual_outage_over_two_days() -> None:
    """Every day stays under the burst limit of a day."""
    for step in (5, 6, 11):  # torrents turning every 6 hours; 20, 24 or 44 a day
        clock = Clock(660)
        for hour in range(24 * 7):
            n = min(hour // 6 + 1, 8) * step
            offered = clock.scan(hour + 100, lambda i, n=n: NOT_FOUND if i < n else TIMEOUT if i % 40 == 39 else OK)
            assert offered == set(), (step, hour)


@pytest.mark.parametrize("mix", [0.3, 1.0])
def test_outage_while_torrents_are_pending(mix) -> None:
    """Three are really gone and offered. In the outage nothing is; afterwards the three wait again."""
    clock, hour = Clock(100), 0

    def says(i):
        return NOT_FOUND if i < 3 else OK

    while not clock.scan(hour, says):
        hour += 1
    assert hour == 48
    for h in range(hour + 1, hour + 30):
        assert (
            clock.scan(h, lambda i: NOT_FOUND if i < 3 or i % 10 < 7 * mix else TIMEOUT if i % 10 < 7 else OK) == set()
        )
    back = hour + 30
    waits = [bool(clock.scan(h, says)) for h in range(back, back + 60)]
    assert waits.index(True) == 48 and clock.scan(back + 60, says) == {0, 1, 2}


LENGTHS = (1, 6, 24, 47, 49, 72, 120, 168)


@pytest.mark.parametrize("start", [-30, 0, 100])
@pytest.mark.parametrize("n", [1, 2, 3, 5, 8, 12, 40])
def test_nothing_that_works_again_was_ever_offered(n, start) -> None:
    """Outages of an hour to seven days that reach at least an eighth of the tracker; before, at and after the moment
    the setting is turned on; at once or spreading over two days; any mix of "not found" and errors."""
    runs = 0
    for seed, hours in enumerate(LENGTHS):
        for affected in (0.125, 0.3, 1.0):
            for not_found in (0.1, 0.5, 1.0):
                for spread, changing in ((0, False), (48, False), (0, True)):
                    runs += 1
                    if n > 12 and (runs + seed) % 5:  # every fifth combination: these take long
                        continue
                    affected = max(affected, 1 / n)
                    extra = {"dead": 1, "broken": 1} if n >= 30 else {}
                    outage = Outage(start, hours, affected, not_found, spread, changing)
                    wrongly, _ = simulate(n, outage, seed=runs, **extra)
                    assert wrongly == set(), (n, outage)


def test_the_protection_is_needed() -> None:
    """The same simulation with the owner's release (no share or burst hold) offers torrents that work again."""
    clock = Clock(30)
    wrongly = set()
    for hour in range(24 * 4):
        wrongly |= clock.scan(hour + 100, lambda i: NOT_FOUND if i < 10 else OK)
        clock.watches = {k: dataclasses.replace(w, guard_released=True) for k, w in clock.watches.items()}
    assert len(wrongly) == 10


def test_known_limit_small_partial_outage() -> None:
    """What still gets through: for more than two days under a tenth of the torrents get "not found", hardly any gets
    another error, and all others work. In one scan that is exactly what real deletions look like."""
    wrongly, _ = simulate(100, Outage(100, 60, 0.05, 1.0))
    assert len(wrongly) == 5
    for hours in (24, 45):  # not within the waiting time
        assert simulate(100, Outage(100, hours, 0.05, 1.0))[0] == set()


@pytest.mark.parametrize(
    ("n", "dead", "broken", "days"),
    [(660, 30, 2, 2), (113, 1, 0, 2), (30, 1, 1, 2), (30, 10, 2, 8), (12, 4, 1, 8), (10, 1, 0, 8), (10, 7, 0, 14)],
)
def test_real_deletions_are_offered_in_the_end(n, dead, broken, days) -> None:
    clock = Clock(n, hold_days=days)

    def says(i):
        return NOT_FOUND if i < dead else TIMEOUT if i < dead + broken else OK

    step = 1 if n < 200 else 6
    first = next(h for h in range(0, 24 * 40, step) if clock.scan(h, says))
    assert days * 24 <= first <= days * 24 + step and clock.scan(first + step, says) == set(range(dead))


@pytest.mark.parametrize(("n", "dead", "broken"), [(100, 3, 1), (30, 8, 1), (12, 4, 1), (60, 20, 2)])
def test_real_deletions_are_offered_after_an_outage_too(n, dead, broken) -> None:
    """Dead for long, then an outage of two days, then normal again: they do not keep the tracker "unhealthy"."""
    outage = Outage(24 * 20, 48, 0.8, 0.3)
    _, offered = simulate(n, outage, dead=dead, broken=broken, until=24 * 40, hold_days=8)
    assert offered == set(range(dead))


def test_watch_without_a_streak_is_a_new_one() -> None:
    assert health(world((3, NOT_FOUND), (2, TIMEOUT), (15, OK))).healthy is False
    settled = TrackerWatch(NOW - timedelta(days=3), 3)
    assert health(world((3, NOT_FOUND, settled), (2, TIMEOUT), (15, OK))).healthy is True
