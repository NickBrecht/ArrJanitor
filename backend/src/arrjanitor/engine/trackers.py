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
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta

from arrjanitor.contracts.engine import TorrentKey, TrackerHold, TrackerObservation
from arrjanitor.contracts.models import (
    MessageMark,
    MessageMeaning,
    ScanSnapshot,
    TorrentInfo,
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


# ------------------------------------------------------------------------------------- outage guard

SHARE_MIN = 3  # torrents
BURST_WINDOW = timedelta(hours=24)
BURST_MIN = 10  # together with 5 % of the host's torrents
BURST_SHARE = 20  # 1 / 5 %
BURST_ALWAYS = 25  # whatever the share
BURST_HOLD = timedelta(days=7)


def _says_unregistered(host: str, o: TrackerObservation, watched: bool) -> bool:
    """``host`` calls this torrent unregistered now. A tracker that is just being asked again keeps its last answer
    while the streak runs, and a status without a host may be about any of the torrent's trackers."""
    classes = [c for s, c in o.statuses if _host(s.host) in (host, None)]
    if not classes or TrackerClass.OK in classes:
        return False
    return TrackerClass.UNREGISTERED in classes or (watched and TrackerClass.NOT_OBSERVED in classes)


def _burst(starts: Sequence[tuple[datetime, TorrentKey]], total: int, now: datetime) -> set[TorrentKey]:
    """Torrents in a 24 h window that holds enough streak starts and whose newest start is less than 7 days ago."""
    ordered = sorted(starts)
    times = [at for at, _ in ordered]
    held: set[TorrentKey] = set()
    done = 0  # everything before this position is already held
    for i, first in enumerate(times):
        end = bisect_right(times, first + BURST_WINDOW)
        n = end - i
        if n < BURST_MIN or (n < BURST_ALWAYS and n * BURST_SHARE < total):
            continue
        if now < times[end - 1] + BURST_HOLD:
            held.update(k for _, k in ordered[max(i, done) : end])
            done = end
    return held


def tracker_holds(snapshot: ScanSnapshot, now: datetime) -> list[TrackerHold]:
    """Outage guard (U5): trackers of which too many torrents are unregistered at once, sorted by host. Released
    torrents still count towards the limits (a later one is held again) but are not listed."""
    if snapshot.unregistered is None:
        return []
    return holds_from(snapshot, classify_trackers(snapshot, snapshot.unregistered.marks), now)


def holds_from(snapshot: ScanSnapshot, observations: Sequence[TrackerObservation], now: datetime) -> list[TrackerHold]:
    now = require_aware(now, "now")
    watches = watches_by_key(snapshot)
    hosts: dict[TorrentKey, set[str]] = defaultdict(set)
    for cs in snapshot.clients:
        for t in cs.torrents:
            hosts[(t.client_id, normalize_hash(t.hash) or "")].update(tracker_hosts(t.trackers))
    totals: dict[str, int] = defaultdict(int)
    said: dict[str, list[TrackerObservation]] = defaultdict(list)
    for o in observations:
        # a host the client names only in its status counts too: the guard must see every host that says so
        for host in hosts[o.key] | {h for h in (_host(s.host) for s, _ in o.statuses) if h}:
            totals[host] += 1
            if _says_unregistered(host, o, o.key in watches):
                said[host].append(o)

    out: list[TrackerHold] = []
    for host in sorted(said):
        now_unregistered, total = said[host], totals[host]
        starts = {o.key: _start(watches.get(o.key), now) for o in now_unregistered}
        fresh = [(starts[k], k) for k in starts if not _is_baseline(watches.get(k))]
        burst = _burst(fresh, total, now)
        n = len(now_unregistered)
        share = n >= SHARE_MIN and 2 * n >= total
        held = set(starts) if share else burst
        keys = tuple(sorted(k for k in held if not _is_released(watches.get(k))))
        if not keys:
            continue
        since = max(starts[k] for k in keys)
        until = None if share else max(starts[k] for k in burst) + BURST_HOLD
        out.append(TrackerHold(host, "share" if share else "burst", n, total, since, until, keys))
    return out


def _start(w: TrackerWatch | None, now: datetime) -> datetime:
    return now if w is None else as_utc(w.since)  # no streak stored yet: it starts in this run


def _is_baseline(w: TrackerWatch | None) -> bool:
    return w is not None and w.baseline is True


def _is_released(w: TrackerWatch | None) -> bool:
    return w is not None and w.guard_released is True


def watch_of(watches: Mapping[TorrentKey, TrackerWatch], key: TorrentKey, now: datetime) -> TrackerWatch:
    """The stored streak, or an empty one (never persistent) when the caller has none for this torrent."""
    return watches.get(key) or TrackerWatch(since=now, scans=0)


__all__ = ["classify_message", "classify_trackers", "holds_from", "tracker_holds", "watch_of", "watches_by_key"]
