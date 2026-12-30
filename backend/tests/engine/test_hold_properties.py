"""SPEC 5.7 U5 over random histories of one tracker: a held torrent is offered only because the tracker recovered,
because the owner released it, or because its own days are over. The reasons are worked out here again, without the
engine."""

from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

from arrjanitor.contracts.models import TrackerClass

from ._outage import HOST, MIN_AGE, NOT_FOUND, OK, TIMEOUT, Clock, Random, torrents
from ._world import T0

STEP = 12  # hours between two scans
CLASS = {id(OK): TrackerClass.OK, id(NOT_FOUND): TrackerClass.UNREGISTERED, id(TIMEOUT): TrackerClass.TRACKER_PROBLEM}


class History:
    """What happens to one tracker, and why each torrent stopped being held."""

    def __init__(self, seed: int) -> None:
        self.rng = r = Random(seed)
        self.n = r.choice([1, 3, 8, 12, 20, 40, 120])
        self.days = r.choice([None, None, 5, 14])
        self.clock = Clock(self.n, self.days)
        self.pool = torrents(self.n + 400)
        self.says = {i: OK for i in range(self.n)}
        self.hour = 0
        self.held: set[int] = set()
        self.start: dict[int, int] = {}  # first scan of the present report, never moved by what others do
        self.trouble: set[int] = set()  # reported in this hold and not seen working since
        self.size = 0
        self.back = False  # some that had trouble work again
        self.paused: set[int] = set()
        self.free: dict[int, int] = {}  # let go or released: from this hour on
        self.recovered: dict[int, int] = {}
        self.offered_ever = 0
        self.counts = dict.fromkeys(("recovered", "released", "time", "left"), 0)

    def some(self, xs, most: int) -> list[int]:
        xs = sorted(xs)
        return self.rng.sample(xs, min(len(xs), self.rng.randint(1, most))) if xs else []

    def change(self) -> set[int]:
        """One random event; returns the torrents that the owner released."""
        r, bad = self.rng, {i for i, s in self.says.items() if s is not OK}
        kinds = "fail fail fail-many work work-many leave leave leave-held add add-many release timeouts".split()
        what = r.choice(["nothing"] * 4 + kinds).replace("-", " ")
        fine = set(self.says) - bad
        if what in ("fail", "fail many"):
            for i in self.some(fine, 2 if what == "fail" else max(1, len(fine))):
                self.says[i] = NOT_FOUND
        elif what in ("work", "work many"):
            for i in self.some(bad, 2 if what == "work" else max(1, len(bad))):
                self.says[i] = OK
        elif what in ("leave", "leave held"):
            for i in self.some(self.held if what == "leave held" else set(self.says), 3):
                self.says.pop(i, None)
        elif what in ("add", "add many"):
            for _ in range(r.randint(1, 3) if what == "add" else r.randint(20, 60)):
                if self.n < len(self.pool):
                    self.says[self.n] = r.choice([OK, OK, OK, NOT_FOUND]) if what == "add" else OK
                    self.n += 1
        elif what == "timeouts":
            for i in self.some(self.says, 6):
                self.says[i] = TIMEOUT
        elif what == "release" and self.clock.healthy:
            w = self.clock.watches
            for k in w:
                if int(k[1], 16) in self.held:
                    w[k] = dataclasses.replace(w[k], guard_released=True)
            return set(self.held)
        return set()

    def scan(self) -> None:
        released = self.change()
        self.hour += self.rng.choice([1, STEP, STEP, 4 * STEP])
        self.clock.torrents = [self.pool[i] for i in sorted(self.says)]
        if not self.says:
            return
        before, trouble = self.held, set(self.trouble)
        offered = self.clock.scan(self.hour, self.says.__getitem__)
        self.offered_ever += len(offered)
        working = {i for i, s in self.says.items() if s is OK}
        not_found = {i for i, s in self.says.items() if s is NOT_FOUND}
        for i in list(self.start):
            if i not in not_found:
                del self.start[i]
        sick = self.clock.healthy is False
        if sick:
            self.paused |= not_found
        else:  # U5b: they start again when the problems are over
            self.start |= dict.fromkeys(self.paused & not_found, self.hour)
            self.paused = set()
        for i in not_found:
            self.start.setdefault(i, self.hour)
        state = self.clock.holds.get(HOST)
        held = {int(k[1], 16) for k in state.held} if state is not None else set()

        # (a) the tracker recovered: some that had trouble work, and the ones that did not are few
        left = trouble - working
        self.back = bool(trouble & working) or self.back
        recovery = self.back and 10 * len(left) < self.size
        for i in before - held:
            if i in working or i not in self.says:
                self.counts["left"] += 1
            elif i in released:
                self.counts["released"] += 1
                self.free[i] = self.hour
            elif i in not_found and self.days is not None and self.hour - self.start[i] >= 24 * self.days:
                self.counts["time"] += 1
                self.free[i] = self.hour
            else:
                assert recovery, f"torrent {i} is free at {self.hour} for no reason: {len(left)} of {self.size}"
                self.counts["recovered"] += 1
                self.recovered[i] = self.start[i] = self.hour
        if recovery:  # also one that is held anew in the same scan
            for i in before & held & not_found:
                if self.since(i) == self.hour:
                    self.recovered[i] = self.start[i] = self.hour

        # nothing that others do moves a start
        for i in held & not_found - self.paused:
            assert self.since(i) == self.start[i], f"torrent {i}: its start was moved at {self.hour}"
        # offered: never held, or free for one of the three reasons, and after a recovery not before 48 hours are over
        assert not offered & held
        assert offered <= not_found
        for i in offered:
            wait = self.hour - self.start[i]
            assert wait >= MIN_AGE.total_seconds() / 3600, (i, wait)
        self.trouble = {int(k[1], 16) for k in state.trouble} if state is not None else set()
        if state is not None:
            carried = {i for i in before & set(self.says) - working - released if self.free.get(i) != self.hour}
            # the evidence shrinks only by torrents that work, unless the hold is a new one
            assert trouble - working <= self.trouble or recovery or not carried, self.hour
            assert not self.trouble & working
        self.size = state.size if state is not None else 0
        self.held = held
        self.back = self.back and sick  # nothing is decided while the tracker has problems (U5b)

    def since(self, i: int) -> int:
        w = self.clock.watches[(1, self.pool[i].hash)]
        return round((w.since - T0) / timedelta(hours=1))


@pytest.mark.parametrize("block", range(8))
def test_held_torrents_are_offered_for_three_reasons_only(block) -> None:
    total: dict[str, int] = {}
    offered = 0
    for seed in range(block * 25, block * 25 + 25):
        x = History(seed)
        for _ in range(60):
            x.scan()
        offered += x.offered_ever
        for k, v in x.counts.items():
            total[k] = total.get(k, 0) + v
    assert offered and all(total.values()), total


@pytest.mark.parametrize("removed", [0, 1])
@pytest.mark.parametrize(("n", "hit", "dead"), [(40, 12, 2), (205, 15, 3), (660, 60, 12), (100, 100, 6), (30, 30, 2)])
def test_a_real_recovery_ends_the_hold(n, hit, dead, removed) -> None:
    """After months, most of them work again, one after the other, and a few were really deleted: those are offered 48
    hours after the recovery, although the owner has removed one of them meanwhile."""
    clock, back = Clock(n), 100 + 24 * 60
    for hour in [0, 100, *range(110, back, 96)]:
        assert clock.scan(hour, lambda i, h=hour: NOT_FOUND if i < hit and h >= 100 else OK) == set()
    clock.torrents = clock.torrents[removed:]
    for step in range(5):  # they announce again within some hours
        bad = dead + (hit - dead) * (4 - step) // 5
        assert clock.scan(back + step, lambda i, bad=bad: NOT_FOUND if i < bad else OK) == set()
    assert clock.holds == {}
    first = next(h for h in range(back + 5, back + 80) if clock.scan(h, lambda i: NOT_FOUND if i < dead else OK))
    assert 48 <= first - back <= 53
    assert clock.scan(first + 5, lambda i: NOT_FOUND if i < dead else OK) == set(range(removed, dead))


def test_new_torrents_are_no_recovery() -> None:
    clock = Clock(20)
    clock.scan(0, lambda i: OK)
    for hour in (100, 200, 300):
        clock.scan(hour, lambda i: NOT_FOUND if i < 2 else OK)
    clock.torrents = torrents(500)
    for hour in range(400, 2000, 50):
        assert clock.scan(hour, lambda i: NOT_FOUND if i < 2 else OK) == set()
    assert len(clock.holds[HOST].held) == 2
