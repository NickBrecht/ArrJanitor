"""The tracker's own site as Prowlarr shows it (SPEC 5.9), for the simulation of SPEC 10. ``Checker`` is what the
runner does with it, written down again from 5.9 P3. Answers are judged by the real engine."""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Callable
from datetime import datetime, timedelta

from arrjanitor.contracts.models import DecisionStatus, TorrentInfo, TrackerClass
from arrjanitor.contracts.prowlarr import (
    ListingCause,
    ListingCheck,
    ListingResult,
    ListingVerdict,
    SearchAnswer,
    SearchResult,
    SearchStatus,
)
from arrjanitor.engine import (
    classify_trackers,
    detect,
    evaluate,
    judge_search,
    search_target,
    tracker_health,
)

from ._outage import MIN_AGE, MIN_SCANS, OK, Clock, Outage
from ._world import T0, h, policy

Random = random.Random  # seeded, deterministic test data (not crypto)
DAY = timedelta(hours=24)
PER_DAY = 10
V = ListingVerdict


@dataclasses.dataclass(frozen=True)
class Site:
    """``false_absent``: share of living torrents that a complete, normal-looking answer does not show; ``sticky``:
    always the same ones, else drawn for every search. The other faults belong to a title, so they are sticky."""

    status: SearchStatus = SearchStatus.OK
    hashes: bool = True
    empty: float = 0.0  # share of titles with an empty answer
    cut: float = 0.0  # share of titles with a cut-off answer
    narrow_helps: bool = False  # the narrower query then gives a complete answer
    false_absent: float = 0.0
    sticky: bool = False
    stale: int = 0  # hours for which a deleted torrent still shows
    down_in_outage: bool = False


class Shown:
    """What one site shows; ``gone[i]`` = the hour in which torrent ``i`` was really deleted."""

    def __init__(self, site: Site, seed: object, gone: dict[int, float], outage: tuple[float, float] | None = None):
        self.site, self.gone, self.outage = site, gone, outage
        self.rng = Random(f"{seed} each")
        self.seed = seed

    def _drawn(self, what: str, i: int, share: float, sticky: bool = True) -> bool:
        return (Random(f"{self.seed} {what} {i}") if sticky else self.rng).random() < share

    def search(self, i: int, t: TorrentInfo, hour: float, narrow: bool = False) -> SearchAnswer:
        s = self.site
        if s.status is not SearchStatus.OK:
            return SearchAnswer(s.status)
        if s.down_in_outage and self.outage and self.outage[0] <= hour < self.outage[1]:
            return SearchAnswer(SearchStatus.INDEXER_DOWN)
        kind = Random(f"{self.seed} title {i}").random()
        if kind < s.empty:
            return SearchAnswer(SearchStatus.OK, (), True)
        others = [
            self._entry(f"Title.{i}.x.2001.720p.OTHER{k}", 7_000_000 + k, h(f"0f{i:05x}{k:03x}")) for k in range(3)
        ]
        if kind < s.empty + s.cut and not (narrow and s.narrow_helps):
            others += [self._entry("Something.else.2001", 5_000_000 + k, "e" * 40) for k in range(97)]
            return SearchAnswer(SearchStatus.OK, tuple(others), False)
        there = i not in self.gone or hour < self.gone[i] + s.stale
        if there and not (i not in self.gone and self._drawn("absent", i, s.false_absent, s.sticky)):
            others.append(self._entry(t.name, t.size_bytes, t.hash.rjust(40, "0")))
        return SearchAnswer(SearchStatus.OK, tuple(others), True)

    def _entry(self, title: str, size: int, digest: str) -> SearchResult:
        return SearchResult(title, size, digest if self.site.hashes else None)


class Checker:
    """5.9 P3 for one tracker: which torrents are due, the control, the limit of searches in any 24 hours."""

    def __init__(self, shown: Shown, per_day: int = PER_DAY) -> None:
        self.shown, self.per_day = shown, per_day
        self.checks: dict[int, list[ListingCheck]] = {}
        self.sent: list[datetime] = []
        self.control: int | None = None

    def _left(self, now: datetime) -> bool:
        self.sent = [x for x in self.sent if now - x < DAY]
        return len(self.sent) < self.per_day

    def _judge(self, i: int, t: TorrentInfo, hour: float, now: datetime, control: bool | None) -> ListingResult:
        target = search_target(t)
        assert target is not None and target.narrow_query is not None
        self.sent.append(now)
        result = judge_search(target, self.shown.search(i, t, hour), control)
        if result.cause is ListingCause.CUT_OFF and self._left(now):
            self.sent.append(now)
            result = judge_search(target, self.shown.search(i, t, hour, narrow=True), control)
        return result

    def _control(self, alive: list[int], ts: list[TorrentInfo], hour: float, now: datetime) -> bool | None:
        if not alive:
            return None
        first = [self.control] if self.control in alive else []
        for i in [*first, *[a for a in alive if a != self.control]][:2]:
            if not self._left(now):
                break
            r = self._judge(i, ts[i], hour, now, True)
            if r.verdict is V.LISTED or (r.verdict is V.MAYBE_LISTED and not self.shown.site.hashes):
                self.control = i
                return True
        return False

    def run(self, due: dict[int, datetime], alive: list[int], ts: list[TorrentInfo], hour: float) -> None:
        """``due``: torrents that could be asked about now -> start of their streak."""
        now = T0 + timedelta(hours=hour)
        waiting = []
        for i, since in due.items():
            mine = [c for c in self.checks.get(i, ()) if c.checked_at >= since]
            verdicts = [c.result.verdict for c in mine]
            rested = verdicts.count(V.ABSENT) >= 2 or (verdicts and verdicts[-1] is V.MAYBE_LISTED)
            if not mine or now - mine[-1].checked_at >= (6 * DAY if rested else DAY):
                waiting.append((mine[-1].checked_at if mine else T0 - DAY, i))
        if not waiting or not self._left(now):
            return
        control = self._control(alive, ts, hour, now)
        for _, i in sorted(waiting):
            if control is not True:
                cause = ListingCause.NO_CONTROL if control is None else ListingCause.CONTROL_FAILED
                result = ListingResult(V.NO_ANSWER, cause, 0, 0, False)
            elif self._left(now):
                result = self._judge(i, ts[i], hour, now, True)
            else:
                return
            self.checks.setdefault(i, []).append(ListingCheck(now, result, "site"))


@dataclasses.dataclass
class Moment:
    """One scan, as far as the site and the decision need it."""

    hour: float
    due: dict[int, datetime]
    alive: list[int]
    eligible: set[int]
    snapshot: object  # with the streaks after this scan


def timeline(
    n: int, hours, says: Callable[[int, float], object], hold_days: int | None = None
) -> tuple[list[Moment], list[TorrentInfo]]:
    """The tracker side alone: it does not depend on what a site shows while nothing is removed automatically."""
    clock, out = Clock(n, hold_days), []
    clock.torrents = [dataclasses.replace(t, name=f"Title.{i}.x.2001.1080p.GRP") for i, t in enumerate(clock.torrents)]
    clock.torrents = [dataclasses.replace(t, hash=t.hash.rjust(40, "0")) for t in clock.torrents]
    for hour in hours:
        now = T0 + timedelta(hours=hour)
        eligible = clock.scan(hour, lambda i, hour=hour: says(i, hour))
        near = {
            k: w for k, w in clock.watches.items()
            if w.scans >= MIN_SCANS and not w.paused and now - w.since >= MIN_AGE - DAY
        }  # fmt: skip
        if not near:
            continue
        snap = clock.snapshot(hour, lambda i, hour=hour: says(i, hour))
        obs = classify_trackers(snap, ())
        (health,) = tracker_health(obs, snap)
        gone = {o.key for o in obs if o.overall is TrackerClass.UNREGISTERED and o.all_trackers}
        due = {int(k[1], 16): w.since for k, w in near.items() if k in gone and health.healthy}
        alive = [i for i in range(n) if says(i, hour) is OK]
        out.append(Moment(hour, due, alive, eligible, snap))
    return out, clock.torrents


def with_site(moments: list[Moment], ts: list[TorrentInfo], checker: Checker | None):
    """Per torrent the first hour in which it is offered and in which "show only" says that it would be removed.
    Without a site the second is what automatic removal by the tracker's message alone would do."""
    offered: dict[int, float] = {}
    removed: dict[int, float] = {}
    for m in moments:
        now = T0 + timedelta(hours=m.hour)
        if checker is None:
            for i in m.eligible:
                offered.setdefault(i, m.hour)
                if len(m.alive) >= 5:
                    removed.setdefault(i, m.hour)
            continue
        checker.run(m.due, m.alive, ts, m.hour)
        if m.eligible <= offered.keys() & removed.keys():
            continue  # nothing new to learn
        listings = {(1, ts[i].hash): tuple(v) for i, v in checker.checks.items()}
        snap = m.snapshot
        given = dataclasses.replace(snap.unregistered, listings=listings, auto_show=True)
        snap = dataclasses.replace(snap, unregistered=given)
        for d in evaluate(detect(snap, now), snap, policy(), now):
            i = int(d.assessment.key[1], 16)
            assert d.auto_removal is not None
            if d.status is DecisionStatus.ELIGIBLE:
                offered.setdefault(i, m.hour)
            if d.auto_removal.ready:
                assert d.status is DecisionStatus.ELIGIBLE and i in m.eligible
                removed.setdefault(i, m.hour)
    return offered, removed


def the_270_outages():
    """Outages of one to seven days on trackers with 5, 12 or 40 torrents that reach an eighth to all of them, at once
    or spreading over two days. Yields (number, outage, tracker, torrents there, answer of a torrent at an hour)."""
    from ._outage import NOT_FOUND, TIMEOUT

    number = 0
    for n in (5, 12, 40):
        for hours in (24, 49, 72, 120, 168):
            for affected in (0.125, 0.3, 1.0):
                for not_found in (0.1, 0.5, 1.0):
                    for spread in (0, 48):
                        rng = Random(number)
                        hosts = max(4, 160 // n)
                        total = hosts * n
                        hit = {i for i in range(total) if i // n < hosts // 2 and rng.random() < max(affected, 1 / n)}
                        begin = {i: 100 + rng.uniform(0, spread) for i in hit}
                        end = {i: 100 + hours + rng.uniform(0, 2) for i in hit}
                        wrong = {i: rng.random() < not_found for i in hit}
                        outage = Outage(100, hours, affected, not_found, spread)
                        for host in range(hosts // 2):
                            first = host * n
                            if not any(wrong.get(i) for i in range(first, first + n)):
                                continue  # nothing here ever says "not found"

                            def says(i, hour, first=first, begin=begin, end=end, wrong=wrong):
                                k = first + i
                                if k in begin and begin[k] <= hour < end[k]:
                                    return NOT_FOUND if wrong[k] else TIMEOUT
                                return OK

                            yield number, outage, host, n, says
                        number += 1
