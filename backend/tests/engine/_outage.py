"""A tracker over time: hourly scans, an outage that starts, spreads and ends (SPEC 5.7 U4, U5, U5b).

``Clock.scan`` is what the runner does with the streaks, written down again from the SPEC, so that the engine is judged
together with it."""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Callable
from datetime import timedelta

from arrjanitor.contracts.models import (
    ClientKind,
    ClientSnapshot,
    DecisionStatus,
    ScanSnapshot,
    TorrentInfo,
    TrackerClass,
    TrackerState,
    TrackerStatus,
    TrackerWatch,
    UnregisteredInput,
)
from arrjanitor.contracts.prowlarr import ListingCheck
from arrjanitor.engine import classify_trackers, detect, evaluate, tracker_health, tracker_holds

from ._world import T0, World, h, policy

HOST = "tracker.example.org"
OK = TrackerStatus(HOST, TrackerState.WORKING)
TIMEOUT = TrackerStatus(HOST, TrackerState.ERROR, "Connection timed out")
ODD = TrackerStatus(HOST, TrackerState.ERROR, "something nobody has seen")
NOT_FOUND = TrackerStatus(HOST, TrackerState.ERROR, "Torrent not found")
BLANK = TrackerStatus(HOST, TrackerState.NOT_CONTACTED)
MIN_SCANS, MIN_AGE = 3, timedelta(hours=48)
Random = random.Random  # seeded, deterministic test data (not crypto)


def torrents(n: int) -> list[TorrentInfo]:
    w = World()
    for i in range(n):
        w.torrent(h(f"{i:05x}"), name=f"t{i}", size_bytes=(1 << 30) + i, tracker_count=1)
    return w.torrents[1]


class Clock:
    """One tracker, one client, one scan after the other. Times are hours since the setting was turned on."""

    def __init__(self, n: int, hold_days: int | None = None) -> None:
        self.hold_days = hold_days
        self.listings: dict[tuple[int, str], tuple[ListingCheck, ...]] = {}
        self.auto_show = False
        self.torrents = torrents(n)
        self.watches: dict[tuple[int, str], TrackerWatch] = {}
        self.seen: set[tuple[int, str]] = set()
        self.healthy: bool | None = None

    def snapshot(self, hour: float, says: Callable[[int], TrackerStatus]) -> ScanSnapshot:
        now = T0 + timedelta(hours=hour)
        ts = tuple(dataclasses.replace(t, tracker_status=(says(i),)) for i, t in enumerate(self.torrents))
        return ScanSnapshot((), (ClientSnapshot(1, ClientKind.DELUGE, "c", now, ts),), unregistered=self.input())

    def input(self) -> UnregisteredInput:
        return UnregisteredInput(
            MIN_SCANS,
            MIN_AGE,
            (),
            dict(self.watches),
            listings=dict(self.listings),
            auto_show=self.auto_show,
            hold_days=self.hold_days,
        )

    def scan(self, hour: float, says: Callable[[int], TrackerStatus]) -> set[int]:
        """The torrents that are offered for removal after this scan (all others wait or are fine)."""
        now = T0 + timedelta(hours=hour)
        snap = self.snapshot(hour, says)
        obs = classify_trackers(snap, ())
        (health,) = tracker_health(obs, snap)
        self.healthy = health.healthy
        held = {k for x in tracker_holds(snap, now) for k in x.keys}  # from the streaks of the last scan
        # A hold that ends, but not by time, ends because the others came back: the rest starts again.
        for o in obs:
            w = self.watches.get(o.key)
            again = w is not None and w.held and o.key not in held and not self._over(w, now)
            self._step(o.key, o.overall, now, sick=health.healthy is False, again=again)
        after = tracker_holds(dataclasses.replace(snap, unregistered=self.input()), now)
        held = {k for x in after if x.kind != "unhealthy" for k in x.keys}
        sick = {k for x in after if x.kind == "unhealthy" for k in x.keys}
        self.watches = {k: w if k in sick else dataclasses.replace(w, held=k in held) for k, w in self.watches.items()}
        ripe = [k for k, w in self.watches.items() if w.scans >= MIN_SCANS and now - w.since >= MIN_AGE]
        if not ripe:
            return set()
        snap = dataclasses.replace(snap, unregistered=self.input())
        ds = evaluate(detect(snap, now), snap, policy(), now)
        return {int(d.assessment.key[1], 16) for d in ds if d.status is DecisionStatus.ELIGIBLE}

    def _over(self, w: TrackerWatch, now) -> bool:
        return self.hold_days is not None and now >= w.since + timedelta(days=self.hold_days)

    def _step(self, key, overall, now, *, sick: bool, again: bool) -> None:
        old = self.watches.get(key)
        first, _ = key not in self.seen, self.seen.add(key)
        if overall is TrackerClass.NOT_OBSERVED:
            return
        if overall is not TrackerClass.UNREGISTERED:
            self.watches.pop(key, None)
        elif old is None:
            self.watches[key] = TrackerWatch(now, 1, baseline=first, paused=sick)
        elif sick:
            settled = not old.paused and old.scans >= MIN_SCANS and now - old.since >= MIN_AGE
            self.watches[key] = TrackerWatch(old.since, old.scans, old.baseline or settled, paused=True, held=old.held)
        elif old.paused or (again and not old.guard_released):
            self.watches[key] = TrackerWatch(now, 1, old.baseline)
        else:
            self.watches[key] = dataclasses.replace(old, scans=old.scans + 1)


@dataclasses.dataclass(frozen=True)
class Outage:
    start: int  # hour; negative: it runs already when the setting is turned on
    hours: int
    affected: float = 1.0  # share of the torrents that get a wrong answer
    not_found: float = 0.3  # share of the wrong answers that say "Torrent not found"
    spread: int = 0  # hours until all of the affected ones have one
    changing: bool = False  # another wrong answer at every announce


def simulate(
    n: int,
    outage: Outage,
    *,
    dead: int = 0,
    broken: int = 0,
    seed: int = 0,
    until: int = 0,
    hold_days: int | None = None,
):
    """Runs hourly scans and returns (torrents offered although they are fine, dead ones offered at the end).

    ``dead`` torrents really are gone all the time, ``broken`` ones never reach the tracker. After the outage every
    torrent needs up to two hours to announce again."""
    rng = Random(seed)
    clock = Clock(n, hold_days)
    fine = [i for i in range(n) if i >= dead + broken]
    hit = rng.sample(fine, k=round(len(fine) * outage.affected))
    begin = {i: outage.start + (rng.uniform(0, outage.spread) if outage.spread else 0) for i in hit}
    end = {i: outage.start + outage.hours + rng.uniform(0, 2) for i in hit}
    wrong = {i: rng.random() < outage.not_found for i in hit}

    wrongly: set[int] = set()
    offered: set[int] = set()
    for hour in range(until or max(0, outage.start + outage.hours) + 24 * 4):

        def says(i: int, hour: int = hour) -> TrackerStatus:
            if i < dead:
                return NOT_FOUND
            if i < dead + broken:
                return TIMEOUT
            if i not in begin or not begin[i] <= hour < end[i]:
                return OK
            bad = rng.random() < outage.not_found if outage.changing else wrong[i]
            return NOT_FOUND if bad else TIMEOUT if i % 4 else ODD

        offered = clock.scan(hour, says)
        wrongly |= offered & set(fine)
    return wrongly, offered & set(range(dead))
