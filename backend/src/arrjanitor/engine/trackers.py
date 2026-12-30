"""What a torrent's trackers say (SPEC 5.7 U2, U3, U5, U6): message classes, one observation per torrent, and the
outage guard per tracker host.

Only the class UNREGISTERED can lead to a candidate, so every doubt ends in another class: tracker problems are
looked for before the few phrases that mean "removed", phrases match whole words only, and any text that is not
known is an unknown error.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from arrjanitor.contracts.engine import HoldProgress, TorrentKey, TrackerHealth, TrackerHold, TrackerObservation
from arrjanitor.contracts.models import (
    MessageMark,
    MessageMeaning,
    OutageHold,
    ScanSnapshot,
    TorrentInfo,
    TorrentState,
    TrackerClass,
    TrackerState,
    TrackerStatus,
    TrackerWatch,
    normalize_hash,
    tracker_hosts,
)
from arrjanitor.contracts.tracker_messages import tracker_message_key

from ._common import as_utc, require_aware

# ------------------------------------------------------------------------------------------ messages

# U2 step 2, compared with ``tracker_message_key`` (case-folded, every run of digits is one "#").
_PROBLEM_PHRASES = (
    "unreachable", "skipping tracker announce", "timed out", "timeout", "connection", "refused", "reset",
    "cannot connect", "can not connect", "can't connect", "could not connect", "couldn't connect",
    "cannot resolve", "can not resolve", "can't resolve", "could not resolve", "couldn't resolve",
    "host not found", "name resolution", "ssl", "tls", "certificate", "http #", "http error", "http status",
    "error code", "gateway", "unavailable", "maintenance", "offline", "is down", "down for", "temporarily",
    "try again", "rate limit", "too many", "slow down", "min interval", "announce interval", "min announce interval",
    "unauthorized", "forbidden", "authentication", "permission", "passkey", "pass key", "torrent pass",
    "torrent_pass", "auth key", "account", "banned", "unregistered user", "unknown user", "user not found",
    "not allowed", "whitelist", "blacklist", "client version", "invalid", "retry", "database", "restored",
    "restoring", "cache", "access denied", "not authorized", "torrent client", "torrent key",
)  # fmt: skip
_PROBLEM_WHOLE = frozenset({"error", "failed", "failure", "unknown", "unknown error", "not found", "none"})

# U2 step 3
_UNREGISTERED_PHRASES = (
    "unregistered torrent", "torrent not registered", "torrent is not registered", "torrent not found",
    "torrent does not exist", "torrent has been deleted", "torrent was deleted", "torrent has been removed",
    "torrent is no longer registered", "infohash not found",
)  # fmt: skip
_UNREGISTERED_WHOLE = "unregistered"
_UNREGISTERED_START = ("trumped:", "trumped by", "dupe:", "complete season uploaded")


def _words(phrases: Iterable[str]) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(p) for p in phrases) + r")(?!\w)")


_PROBLEM = _words(_PROBLEM_PHRASES)
_UNREGISTERED = _words(_UNREGISTERED_PHRASES)
_UNREGISTERED_PREFIX = re.compile(
    "|".join(re.escape(p) + ("" if p.endswith(":") else r"(?!\w)") for p in _UNREGISTERED_START)
)


def _host(value: str | None) -> str | None:
    return value.strip().lower().rstrip(".") or None if isinstance(value, str) else None


def _is_problem(key: str) -> bool:
    key = key.replace("\u2019", "'")
    return key in _PROBLEM_WHOLE or _PROBLEM.search(key) is not None


def _mark_for(key: str, host: str | None, marks: Sequence[MessageMark]) -> MessageMeaning | None:
    """The owner's mark for this message and host, else the one for all trackers. Two marks that contradict each
    other (the table allows only one per message and host) mean "ignore"."""
    for scope in (host, None) if host is not None else (None,):
        found = {m.meaning for m in marks if m.message_key == key and _host(m.tracker_host) == scope}
        if found:
            return MessageMeaning.IGNORE if MessageMeaning.IGNORE in found else MessageMeaning.REMOVED
    return None


def classify_message(message: str, tracker_host: str | None, marks: Sequence[MessageMark] = ()) -> TrackerClass:
    """Class of one error message (U2): the owner's marks, tracker problems, unregistered, unknown error."""
    key = tracker_message_key(message)
    if not key:
        return TrackerClass.BLANK
    mark = _mark_for(key, _host(tracker_host), marks)
    if mark is MessageMeaning.IGNORE:
        return TrackerClass.BLANK
    if _is_problem(key):  # before a "removed" mark: a bad passkey must never read as "unregistered"
        return TrackerClass.TRACKER_PROBLEM
    if mark is MessageMeaning.REMOVED:
        return TrackerClass.UNREGISTERED
    if key == _UNREGISTERED_WHOLE or _UNREGISTERED.search(key) or _UNREGISTERED_PREFIX.match(key):
        return TrackerClass.UNREGISTERED
    return TrackerClass.UNKNOWN_ERROR


# -------------------------------------------------------------------------------------- observations

# U6 "first match" for torrents that are not unregistered as a whole
_OVERALL_ORDER = (
    TrackerClass.OK,
    TrackerClass.TRACKER_PROBLEM,
    TrackerClass.UNKNOWN_ERROR,
    TrackerClass.NOT_OBSERVED,
)
# the same hash listed twice by one client: the view that protects most wins (R3)
_PROTECTIVE_ORDER = (*_OVERALL_ORDER[:3], TrackerClass.BLANK, TrackerClass.NOT_OBSERVED, TrackerClass.UNREGISTERED)


class _Classifier:
    """classify_message with the marks bound; tracker messages repeat, so results are kept for one call."""

    def __init__(self, marks: Sequence[MessageMark]) -> None:
        self.marks = tuple(marks)
        self._memo: dict[tuple[str, str | None], TrackerClass] = {}

    def status(self, s: TrackerStatus) -> TrackerClass:
        if s.state is TrackerState.WORKING:
            return TrackerClass.OK
        if s.state is TrackerState.UPDATING:
            return TrackerClass.NOT_OBSERVED
        k = (s.message, s.host)
        got = self._memo.get(k)
        if got is None:
            got = self._memo[k] = classify_message(s.message, s.host, self.marks)
        return got


def _overall(classes: Sequence[TrackerClass]) -> TrackerClass:
    if TrackerClass.OK in classes:
        return TrackerClass.OK
    if classes and all(c is TrackerClass.UNREGISTERED for c in classes):
        return TrackerClass.UNREGISTERED
    return next((c for c in _OVERALL_ORDER if c in classes), TrackerClass.BLANK)


def _observe(t: TorrentInfo, key: TorrentKey, classifier: _Classifier) -> TrackerObservation:
    if t.tracker_status is None:  # not read in this run
        return TrackerObservation(key, TrackerClass.NOT_OBSERVED, ())
    statuses = tuple((s, classifier.status(s)) for s in t.tracker_status)
    overall = _overall([c for _, c in statuses])
    hosts = {_host(s.host) for s, _ in statuses}
    # Every configured tracker was reported: the count agrees, each status names its tracker, and no announce URL
    # belongs to a tracker without a status.
    every = (
        overall is TrackerClass.UNREGISTERED
        and t.tracker_count == len(statuses)
        and None not in hosts
        and set(tracker_hosts(t.trackers)) <= hosts
    )
    return TrackerObservation(key, overall, statuses, every)


def classify_trackers(snapshot: ScanSnapshot, marks: Sequence[MessageMark]) -> list[TrackerObservation]:
    """One observation per torrent in every client snapshot (U2, U6), sorted by key."""
    classifier = _Classifier(marks)
    out: dict[TorrentKey, TrackerObservation] = {}

    def rank(o: TrackerObservation) -> tuple[int, bool]:
        return _PROTECTIVE_ORDER.index(o.overall), o.all_trackers

    for cs in snapshot.clients:
        for t in cs.torrents:
            key = (t.client_id, normalize_hash(t.hash) or "")
            o = _observe(t, key, classifier)
            prev = out.get(key)
            if prev is None or rank(o) < rank(prev):
                out[key] = o
    return [out[k] for k in sorted(out)]


def watches_by_key(snapshot: ScanSnapshot) -> dict[TorrentKey, TrackerWatch]:
    if snapshot.unregistered is None:
        return {}
    return {(cid, normalize_hash(h) or ""): w for (cid, h), w in snapshot.unregistered.watches.items()}


# ---------------------------------------------------------------------------- trackers with problems

# An outage does not only produce timeouts: some announces are answered with "torrent not found". One message proves
# nothing, so the guard looks at everything a tracker's torrents report in the same scan (U5, U5b).
# Outages of up to a week are waited out: a week, and a day for every torrent to announce again.
LONG = timedelta(days=8)  # what counts as "turned lately": a week-long outage and a day to announce again
YOUNG_SHARE = 10  # 1 / 10 %
PROBLEMS_MIN = 3
SHARE_MIN = 3  # torrents, while another one works
BURST_WINDOW = timedelta(hours=72)  # together with 5 % of the host's torrents; an outage can spread slowly
BURST_MIN = 10
BURST_SHARE = 20  # 1 / 5 %
BURST_ALWAYS = 25  # within a day, whatever the share
BURST_ALWAYS_WINDOW = timedelta(hours=24)
_ACTIVE = (TorrentState.SEEDING, TorrentState.DOWNLOADING)  # others do not announce and stay blank for good


@dataclass(slots=True)
class _Host:
    """What the torrents of one tracker report now; every torrent is in one of the first four."""

    working: set[TorrentKey] = field(default_factory=set)
    problems: set[TorrentKey] = field(default_factory=set)
    unregistered: set[TorrentKey] = field(default_factory=set)
    silent: set[TorrentKey] = field(default_factory=set)
    asked_again: set[TorrentKey] = field(default_factory=set)  # silent, an announce runs, streak goes on
    active: int = 0  # torrents that should announce and were read
    blank: int = 0  # of these, without any answer yet

    @property
    def total(self) -> int:
        return len(self.working) + len(self.problems) + len(self.unregistered) + len(self.silent)

    @property
    def said(self) -> set[TorrentKey]:
        return self.unregistered | self.asked_again


def _hosts(
    observations: Sequence[TrackerObservation], snapshot: ScanSnapshot, watches: Mapping[TorrentKey, TrackerWatch]
) -> dict[str, _Host]:
    torrents: dict[TorrentKey, list[TorrentInfo]] = defaultdict(list)
    for cs in snapshot.clients:
        for t in cs.torrents:
            torrents[(t.client_id, normalize_hash(t.hash) or "")].append(t)
    out: dict[str, _Host] = defaultdict(_Host)
    for o in observations:
        ts = torrents[o.key]
        names = {h for t in ts for h in tracker_hosts(t.trackers)}
        # a host the client names only in its status counts too: the guard must see every host that says so
        names |= {h for h in (_host(s.host) for s, _ in o.statuses) if h}
        no_error = not o.statuses and any(t.tracker_status == () for t in ts)  # "no tracker reports an error"
        for name in names:
            host = out[name]
            own = [(s, c) for s, c in o.statuses if _host(s.host) == name]
            unnamed = [(s, c) for s, c in o.statuses if _host(s.host) is None]
            if len(names) == 1:
                own, unnamed = own + unnamed, []
            classes = {c for _, c in own}
            if no_error or TrackerClass.OK in classes:
                host.working.add(o.key)
            elif classes & _TROUBLE:
                host.problems.add(o.key)
            elif TrackerClass.UNREGISTERED in classes or any(c is TrackerClass.UNREGISTERED for _, c in unnamed):
                host.unregistered.add(o.key)
            else:
                host.silent.add(o.key)
                if TrackerClass.NOT_OBSERVED in classes and o.key in watches:
                    host.asked_again.add(o.key)
            if own and any(t.state in _ACTIVE for t in ts):
                host.active += 1
                # a message the owner marked "ignore" is an answer, too
                host.blank += all(c in _NO_ANSWER and not s.message for s, c in own)
    return out


_TROUBLE = {TrackerClass.TRACKER_PROBLEM, TrackerClass.UNKNOWN_ERROR}
_NO_ANSWER = {TrackerClass.BLANK, TrackerClass.NOT_OBSERVED}


def _just_started(h: _Host) -> bool:
    """Most torrents that should announce have no answer yet: the client was started a moment ago."""
    return 2 * h.blank > h.active


def _unhealthy(h: _Host, fresh: int) -> bool:
    w, p = len(h.working), len(h.problems)
    n = w + p + fresh
    if p >= PROBLEMS_MIN and 10 * (p + fresh) >= n:
        return True
    if p >= 2 and p + fresh >= 3 and n >= 5 and 5 * w < 4 * n:
        return True
    return w == 0 and p >= 1 and p + len(h.unregistered) >= 2


def _is_fresh(w: TrackerWatch | None, snapshot: ScanSnapshot, now: datetime | None) -> bool:
    """A torrent that turned unregistered may be a sign of an outage, unless that was settled while its tracker was
    fine: a long list of dead torrents must not make a tracker look broken for ever."""
    if w is None or snapshot.unregistered is None:
        return True
    if w.baseline is True:
        return False
    given = snapshot.unregistered
    settled = now is not None and w.scans >= given.min_scans and now - as_utc(w.since) >= given.min_age
    return w.paused is True or not settled


def _health(
    name: str,
    h: _Host,
    snapshot: ScanSnapshot,
    watches: Mapping[TorrentKey, TrackerWatch],
    now: datetime | None = None,
) -> TrackerHealth:
    now = now or max((as_utc(cs.fetched_at) for cs in snapshot.clients), default=None)
    fresh = sum(_is_fresh(watches.get(k), snapshot, now) for k in h.unregistered)
    healthy: bool | None = True
    if _unhealthy(h, fresh):
        healthy = False
    elif not (h.working or h.problems or h.unregistered) or _just_started(h):
        healthy = None
    return TrackerHealth(name, len(h.working), len(h.problems), len(h.unregistered), len(h.silent), healthy)


def tracker_health(observations: Sequence[TrackerObservation], snapshot: ScanSnapshot) -> list[TrackerHealth]:
    """U5b, one per tracker host, sorted. Uses the streaks in ``snapshot.unregistered`` when they are there (the ones
    stored by the previous run will do); without them every unregistered torrent counts as a new one."""
    watches = watches_by_key(snapshot)
    return [_health(n, h, snapshot, watches) for n, h in sorted(_hosts(observations, snapshot, watches).items())]


def _burst(starts: Sequence[tuple[datetime, TorrentKey]], total: int, now: datetime | None) -> set[TorrentKey]:
    """Torrents in a window that holds enough streak starts and whose newest start is recent; ``now`` None = of any
    age."""
    ordered = sorted(starts)
    times = [at for at, _ in ordered]
    held: set[TorrentKey] = set()
    for window, enough in (
        (BURST_WINDOW, lambda n: n >= BURST_MIN and n * BURST_SHARE >= total),
        (BURST_ALWAYS_WINDOW, lambda n: n >= BURST_ALWAYS),
    ):
        done = 0  # everything before this position is already held
        for i, first in enumerate(times):
            end = bisect_right(times, first + window)
            if enough(end - i) and (now is None or now < times[end - 1] + LONG):
                held.update(k for _, k in ordered[max(i, done) : end])
                done = end
    return held


def tracker_holds(snapshot: ScanSnapshot, now: datetime) -> list[TrackerHold]:
    """Outage guard (U5, U5b): trackers whose "unregistered" cannot be believed now, sorted by host. Released
    torrents still count towards the limits (a later one is held again) but are not listed, except for a tracker with
    problems: that hold cannot be released."""
    if snapshot.unregistered is None:
        return []
    return holds_from(snapshot, classify_trackers(snapshot, snapshot.unregistered.marks), now)


def holds_from(snapshot: ScanSnapshot, observations: Sequence[TrackerObservation], now: datetime) -> list[TrackerHold]:
    return [v.hold for v in _verdicts(snapshot, observations, now) if v.hold is not None]


def hold_progress(observations: Sequence[TrackerObservation], snapshot: ScanSnapshot, now: datetime) -> HoldProgress:
    """What the runner keeps until the next scan (U5)."""
    vs = _verdicts(snapshot, observations, now)
    holds = {v.host: v.goes_on for v in vs if v.goes_on is not None}
    still = {k for x in holds.values() for k in x.held}
    # held by another of its trackers as well: that one has not recovered
    return HoldProgress(
        holds,
        frozenset(k for v in vs for k in v.recovered) - still,
        frozenset(k for v in vs for k in v.let_go),
    )


@dataclass(slots=True)
class _Verdict:
    host: str
    hold: TrackerHold | None = None  # what is held now, for the decisions and the owner
    goes_on: OutageHold | None = None
    recovered: frozenset[TorrentKey] = frozenset()
    let_go: frozenset[TorrentKey] = frozenset()


def _verdicts(snapshot: ScanSnapshot, observations: Sequence[TrackerObservation], now: datetime) -> list[_Verdict]:
    now = require_aware(now, "now")
    given = snapshot.unregistered
    if given is None:
        return []
    watches = watches_by_key(snapshot)
    known = {name: _normalized(x) for name, x in given.holds.items()}
    hosts = _hosts(observations, snapshot, watches)
    read = {cs.client_id for cs in snapshot.clients}
    present = {o.key for o in observations}
    out: list[_Verdict] = []
    for name in sorted(hosts.keys() | known.keys()):
        h = hosts.get(name) or _Host()
        before = known.get(name)
        if before is not None:
            before = _go_on(before, h, watches, gone=lambda k: k[0] in read and k not in present)
        if h.said or before is not None:
            out.append(_verdict(name, h, before, snapshot, watches, now))
    return out


def _normalized(x: OutageHold) -> OutageHold:
    def key(k: tuple[int, str]) -> TorrentKey:
        return k[0], normalize_hash(k[1]) or ""

    return OutageHold({key(k): at for k, at in x.trouble.items()}, x.size, frozenset(map(key, x.held)))


def _go_on(
    x: OutageHold, h: _Host, watches: Mapping[TorrentKey, TrackerWatch], gone: Callable[[TorrentKey], bool]
) -> OutageHold | None:
    """The hold of the last scan, seen from this one. Only a torrent that works is evidence for the tracker; the others
    that need not be held any more leave ``held`` but stay in ``trouble``."""
    held = frozenset(k for k in x.held if not (k in h.working or gone(k) or _is_released(watches.get(k))))
    return OutageHold({k: at for k, at in x.trouble.items() if k not in h.working}, x.size, held) if held else None


def _kind(x: OutageHold) -> str | None:
    """Do the torrents that had trouble and have not worked since still look like an outage? However long ago."""
    if YOUNG_SHARE * len(x.trouble) >= x.size:
        return "share"
    return "burst" if _burst([(at, k) for k, at in x.trouble.items() if at is not None], x.size, None) else None


def _verdict(
    name: str,
    h: _Host,
    before: OutageHold | None,
    snapshot: ScanSnapshot,
    watches: Mapping[TorrentKey, TrackerWatch],
    now: datetime,
) -> _Verdict:
    out = _Verdict(name)
    starts = {k: _start(watches.get(k), now) for k in h.said}

    def hold(kind: str, keys: AbstractSet[TorrentKey], life: timedelta | None = None) -> TrackerHold | None:
        if not keys:
            return None
        newest = max(starts[k] for k in keys)
        until = None if life is None else newest + life
        return TrackerHold(name, kind, len(h.said), h.total, newest, until, tuple(sorted(keys)))

    healthy = _health(name, h, snapshot, watches, now).healthy
    if healthy is False or (healthy is None and _just_started(h)):
        out.hold, out.goes_on = hold("unhealthy", h.said), before  # nothing is decided about a share or burst hold
        return out
    days = snapshot.unregistered.hold_days if snapshot.unregistered is not None else None
    life = None if days is None else timedelta(days=days)
    if life is not None:  # the owner lets time decide, for each torrent on its own
        over = {k for k, at in starts.items() if now >= at + life}
        starts = {k: at for k, at in starts.items() if k not in over}
        if before is not None and before.held & over:
            out.let_go = before.held & over
            rest = before.held - over
            before = OutageHold(before.trouble, before.size, rest) if rest else None
    if before is not None and _kind(before) is None:  # enough of them work again
        out.recovered, before = before.held, None

    young = {k for k, at in starts.items() if now < at + LONG}
    found = _suspected(h, starts, young, before.held if before is not None else frozenset(), watches, now)
    free = {k for k in starts if _is_released(watches.get(k))}
    if found is not None:
        kind, held, trouble = found
        old = before or OutageHold({}, 0, frozenset())
        size = len(h.working) + len(h.problems) + len(trouble - h.problems)
        times = {k: None if k not in starts or _is_baseline(watches.get(k)) else starts[k] for k in trouble}
        now_held = old.held | (held - free)
        before = OutageHold({**old.trouble, **times}, max(size, old.size), now_held) if now_held else None
    elif before is not None:  # while it goes on, one that is reported now is no more believable
        kind = _kind(before) or "share"
        before = OutageHold(before.trouble, before.size, before.held | (young - free))
    if before is not None:
        out.hold, out.goes_on = hold(kind, before.held & starts.keys(), life), before
    return out


def _suspected(
    h: _Host,
    starts: Mapping[TorrentKey, datetime],
    young: set[TorrentKey],
    before: AbstractSet[TorrentKey],
    watches: Mapping[TorrentKey, TrackerWatch],
    now: datetime,
) -> tuple[str, set[TorrentKey], set[TorrentKey]] | None:
    """U5: does this scan look like an outage? Only what turned *lately* counts, so that real deletions trickling in
    over months never add up. (kind, torrents to hold, torrents that are the evidence)"""
    everything = set(starts)
    w, p = len(h.working), len(h.problems)
    if len(everything) >= 2 and w == 0:  # no torrent shows that the tracker answers properly
        return "share", everything, everything
    most = young | (before & starts.keys())
    if len(most) >= SHARE_MIN and len(most) >= w + p:
        return "share", everything, most
    # A tenth of the tracker's torrents, together with the ones that report errors. That is every deletion on a tracker
    # with up to ten torrents: the few others are little evidence, and none if there is no other.
    if young and YOUNG_SHARE * (len(young) + p) >= w + p + len(young):
        return "share", young, young | h.problems
    # not in one burst: they were known when we started to look
    burst = _burst([(at, k) for k, at in starts.items() if not _is_baseline(watches.get(k))], h.total, now)
    if burst:  # the others that turned lately are no more believable than those that make the burst
        return "burst", burst | young, burst
    return None


def _start(w: TrackerWatch | None, now: datetime) -> datetime:
    return now if w is None else as_utc(w.since)  # no streak stored yet: it starts in this run


def _is_baseline(w: TrackerWatch | None) -> bool:
    return w is not None and w.baseline is True


def _is_released(w: TrackerWatch | None) -> bool:
    return w is not None and w.guard_released is True


def watch_of(watches: Mapping[TorrentKey, TrackerWatch], key: TorrentKey, now: datetime) -> TrackerWatch:
    """The stored streak, or an empty one (never persistent) when the caller has none for this torrent."""
    return watches.get(key) or TrackerWatch(since=now, scans=0)


__all__ = [
    "classify_message",
    "classify_trackers",
    "hold_progress",
    "holds_from",
    "tracker_health",
    "tracker_holds",
    "watch_of",
    "watches_by_key",
]
