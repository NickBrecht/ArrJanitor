"""Prowlarr as a second opinion, the stateful part (SPEC 5.9): pairs, what is due, the daily limit, the searches, and
the stored evidence. How a torrent is looked for and what an answer means is the engine's.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import CandidateDecision, TorrentKey, TrackerObservation
from arrjanitor.contracts.errors import IntegrationError
from arrjanitor.contracts.prowlarr import (
    IndexerInfo,
    ListingCause,
    ListingCheck,
    ListingResult,
    ListingVerdict,
    ProwlarrClient,
    ProwlarrConfig,
    SearchStatus,
    SearchTarget,
    looks_cut_off,
)
from arrjanitor.db import models

DAY = timedelta(hours=24)
VALID = timedelta(days=7)  # how long an answer counts (P5)
AGAIN = timedelta(days=6)  # when a settled torrent is looked up again, before its answer runs out
KEEP = timedelta(days=30)
STEP_S = 120.0
SEARCH_MIN_S = 5.0  # with less time left no search is started
CONTROL_TRIES = 2
V, X = ListingVerdict, ListingCause
USED = ("confirmed", "proven")


def config(row: models.Prowlarr, *, url: str | None = None, api_key: str | None = None) -> ProwlarrConfig:
    return ProwlarrConfig(
        url=url or row.url,
        api_key=api_key if api_key is not None else row.api_key,
        timeout_s=row.timeout_s,
        verify_tls=row.verify_tls,
    )


def get(db: Session) -> models.Prowlarr | None:
    return db.get(models.Prowlarr, 1)


# ---------------------------------------------------------------------------------------------- pairs (P2)


def same_site(tracker_host: str, hosts: Iterable[str]) -> bool:
    """Same registrable domain, as far as that can be told without a list: the last two labels, or three when the last
    two are short ("co.uk"). Only for a suggestion."""

    def base(h: str) -> str:
        parts = h.lower().strip(".").split(".")
        n = 3 if len(parts) > 2 and len(parts[-1]) <= 2 and len(parts[-2]) <= 3 else 2
        return ".".join(parts[-n:])

    return any(base(tracker_host) == base(h) for h in hosts if "." in h)


def suggestion(tracker_host: str, indexers: Iterable[IndexerInfo]) -> IndexerInfo | None:
    found = [i for i in indexers if i.torrents and same_site(tracker_host, i.hosts)]
    return found[0] if len(found) == 1 else None


# ---------------------------------------------------------------------------------------------- evidence


def _check(r: models.ListingSearch) -> ListingCheck:
    result = ListingResult(V(r.verdict), X(r.cause) if r.cause else None, r.results, r.same_title, r.by_hash)
    return ListingCheck(r.at, result, r.indexer_name)


def rows_for(
    db: Session, since: Mapping[TorrentKey, datetime], *, limit: int | None = None
) -> dict[TorrentKey, list[models.ListingSearch]]:
    """The checks of each torrent since the start of its streak, oldest first."""
    if not since:
        return {}
    s = models.ListingSearch
    out: dict[TorrentKey, list[models.ListingSearch]] = {}
    for r in db.scalars(select(s).where(s.control.is_(False), s.at >= min(since.values())).order_by(s.at, s.id)):
        start = since.get((r.client_id, r.hash))
        if start is not None and r.at >= start:
            out.setdefault((r.client_id, r.hash), []).append(r)
    return {k: v[-limit:] for k, v in out.items()} if limit else out


def evidence(db: Session, since: Mapping[TorrentKey, datetime]) -> dict[TorrentKey, tuple[ListingCheck, ...]]:
    return {k: tuple(_check(r) for r in rows) for k, rows in rows_for(db, since).items()}


def contradicted(checks: Iterable[ListingCheck], now: datetime) -> bool:
    """P5: the latest real answer still counts and says that the site lists the torrent."""
    real = [x for x in checks if x.result.verdict is not V.NO_ANSWER and x.checked_at > now - VALID]
    return bool(real) and real[-1].result.verdict is V.LISTED


def contradicted_now(db: Session, cand: models.Candidate, now: datetime) -> bool:
    """For one candidate, also before the next run has drawn its conclusion from the last search."""
    if cand.kind != c.CandidateKind.UNREGISTERED.value or not cand.unregistered:
        return False
    row = get(db)
    if row is None or not row.enabled:
        return False
    key = (cand.client_id, cand.hash)
    rows = rows_for(db, {key: datetime.fromisoformat(cand.unregistered["since"])}).get(key, ())
    return contradicted((_check(r) for r in rows), now)


def next_check(checks: Iterable[ListingCheck], from_: datetime) -> datetime:
    """P3: when a torrent is looked up (again). ``from_``: the earliest time for the first check."""
    checks = tuple(checks)
    if not checks:
        return from_
    last = checks[-1].checked_at
    real = [x for x in checks if x.result.verdict is not V.NO_ANSWER]
    if real and real[-1] is checks[-1]:
        if real[-1].result.verdict is V.MAYBE_LISTED:
            return last + AGAIN
        run = []  # absent ones since the last other answer
        for x in reversed(real):
            if x.result.verdict is not V.ABSENT:
                break
            run.append(x.checked_at)
        if run and run[0] - run[-1] >= DAY:
            return last + AGAIN
    return last + DAY


def first_check_from(since: datetime, min_age: timedelta) -> datetime:
    return max(since, since + min_age - DAY)


# ---------------------------------------------------------------------------------------------- one run


@dataclass
class Work:
    """Everything a run needs to ask, read before; the searches happen without a database transaction."""

    # per tracker host: a tracker that shares an indexer with another one needs a control of its own, because either
    # could be paired with it by mistake
    due: dict[str, list[SearchTarget]] = field(default_factory=dict)  # most urgent first
    controls: dict[str, list[SearchTarget]] = field(default_factory=dict)
    indexer: dict[str, int] = field(default_factory=dict)  # tracker host -> indexer id
    # per indexer:
    left: dict[int, int] = field(default_factory=dict)  # searches left today
    counts: dict[int, dict[str, int]] = field(default_factory=dict)  # query -> most results it ever gave
    names: dict[int, str] = field(default_factory=dict)
    rows: list[models.ListingSearch] = field(default_factory=list)  # decided without asking
    waiting: int = 0

    def __bool__(self) -> bool:
        return bool(self.due or self.rows)


@dataclass
class Outcome:
    rows: list[models.ListingSearch] = field(default_factory=list)
    good_controls: dict[str, tuple[TorrentKey, bool]] = field(default_factory=dict)  # host -> (torrent, by hash)
    problems: dict[str, str] = field(default_factory=dict)  # by host
    error: str | None = None  # Prowlarr itself
    asked: bool = False


def _titles(snapshot: c.ScanSnapshot, wanted: Collection[str]) -> dict[str, str]:
    """Release title per info hash, from the arrs' grabs."""
    return {
        e.download_id: e.source_title
        for a in snapshot.arr
        for e in a.events
        if e.event_type is c.HistoryEventType.GRABBED and e.source_title and e.download_id in wanted
    }


def used_today(db: Session, now: datetime) -> dict[int, int]:
    s = models.ListingSearch
    q = select(s.indexer_id, func.sum(s.searches)).where(s.at > now - DAY).group_by(s.indexer_id)
    return {int(i): int(n or 0) for i, n in db.execute(q)}


def result_counts(db: Session) -> dict[int, dict[str, int]]:
    """Per indexer and query, the most results it gave (P4 "cut off")."""
    out: dict[int, dict[str, int]] = {}
    s = models.ListingSearch
    for idx, answers in db.execute(select(s.indexer_id, s.answers).where(s.searches > 0)):
        for query, n in answers or ():
            seen = out.setdefault(int(idx), {})
            seen[query] = max(int(n), seen.get(query, 0))
    return out


def _row(
    now: datetime,
    indexer: tuple[int, str],
    key: TorrentKey,
    result: ListingResult,
    *,
    control: bool,
    answers: list[tuple[str, int]] | None = None,
) -> models.ListingSearch:
    return models.ListingSearch(
        at=now,
        indexer_id=indexer[0],
        indexer_name=indexer[1],
        client_id=key[0],
        hash=key[1],
        control=control,
        searches=len(answers or ()),
        answers=[list(x) for x in answers or ()],
        verdict=result.verdict.value,
        cause=result.cause.value if result.cause else None,
        results=result.results,
        same_title=result.same_title,
        by_hash=result.by_hash,
    )


def no_answer(cause: ListingCause) -> ListingResult:
    return ListingResult(V.NO_ANSWER, cause, 0, 0, False)


def prepare(
    db: Session,
    engine: Any,
    snapshot: c.ScanSnapshot,
    decisions: Iterable[CandidateDecision],
    observations: Iterable[TrackerObservation],
    held: Collection[TorrentKey],
    skip: Collection[TorrentKey],
    now: datetime,
) -> Work:
    """P3. ``held``: torrents of trackers not known to be healthy; ``skip``: skipped, excluded or finished ones."""
    un = snapshot.unregistered
    row = get(db)
    assert un is not None and row is not None
    torrents = {(t.client_id, t.hash): t for cs in snapshot.clients for t in cs.torrents}
    todo: list[tuple[datetime, TorrentKey, str | None]] = []
    for d in decisions:
        key, ua = d.assessment.key, d.assessment.unregistered
        w = un.watches.get(key)
        if ua is None or w is None or key in held or key in skip or not ua.all_trackers or w.paused:
            continue
        if d.status is c.DecisionStatus.KEEP or w.scans < un.min_scans:
            continue
        if d.kind is c.CandidateKind.SUPERSEDED and d.status is c.DecisionStatus.ELIGIBLE:
            continue
        checks = un.listings.get(key, ())
        if now >= next_check(checks, first_check_from(w.since, un.min_age)):
            todo.append((checks[-1].checked_at if checks else datetime.min.replace(tzinfo=now.tzinfo), key, ua.host))
    work = Work()
    if not todo:
        return work
    pairs = {p.tracker_host: p for p in db.scalars(select(models.IndexerPair))}
    alive = [o.key for o in observations if o.overall is c.TrackerClass.OK and torrents[o.key].is_complete]
    by_host: dict[str, list[TorrentKey]] = {}
    for key in alive:
        for h in c.tracker_hosts(torrents[key].trackers):
            by_host.setdefault(h, []).append(key)
    titles = _titles(snapshot, {k[1] for _, k, _ in todo} | {k[1] for k in alive})
    used, counts = used_today(db, now), result_counts(db)

    def target(key: TorrentKey) -> SearchTarget | None:
        return engine.search_target(torrents[key], titles.get(key[1]))

    for _, key, host in sorted(todo, key=lambda x: (x[0], x[1])):
        pair = pairs.get(host or "")
        if pair is None or pair.state not in USED or pair.indexer_id is None:
            work.rows.append(_row(now, (0, ""), key, no_answer(X.NO_INDEXER), control=False))
            continue
        idx = pair.indexer_id
        work.names[idx] = pair.indexer_name or ""
        t = target(key)
        if t is None:
            work.rows.append(_row(now, (idx, work.names[idx]), key, no_answer(X.NO_TITLE), control=False))
            continue
        assert host is not None
        if host not in work.due:
            work.indexer[host] = idx
            work.left[idx] = row.searches_per_day - used.get(idx, 0)
            work.counts[idx] = counts.get(idx, {})
            last = (pair.control_client_id, pair.control_hash)
            # the last good one first, then those with a title from an arr, then the newest: odd names are rare there
            pool = sorted(
                by_host.get(host, ()),
                key=lambda k: (
                    k != last,
                    k[1] not in titles,
                    -(torrents[k].completed_at or datetime.min.replace(tzinfo=now.tzinfo)).timestamp()
                    if torrents[k].completed_at
                    else 0,
                    k,
                ),
            )
            found = (target(k) for k in pool[:50])
            work.controls[host] = [x for x in found if x is not None][:CONTROL_TRIES]
        work.due.setdefault(host, []).append(t)
    return work


def ask(
    client: ProwlarrClient,
    engine: Any,
    work: Work,
    now: datetime,
    *,
    step_s: float = STEP_S,
    control_only: bool = False,
    clock: Callable[[], float] = time.monotonic,
) -> Outcome:
    """The searches of one run (P3, P4). Never raises for anything Prowlarr does. What the time or the daily limit does
    not allow stays due and is not recorded."""
    out = Outcome(rows=list(work.rows))
    end = clock() + step_s
    if not work.due:
        return out
    try:
        indexers = {i.id: i for i in client.indexers()}
    except IntegrationError as exc:
        out.error = str(exc)[:300]
        return out
    out.asked = True
    left = dict(work.left)

    def search(idx: int, t: SearchTarget) -> tuple[ListingResult | None, list[tuple[str, int]]]:
        """None: the time of the step ran out during the search, so it says nothing."""
        sent: list[tuple[str, int]] = []
        result: ListingResult | None = None
        for query in (t.query, t.narrow_query):
            rest = end - clock()
            if query is None or (sent and (left[idx] <= 0 or rest < SEARCH_MIN_S)):
                break
            answer = client.search(idx, query, timeout_s=rest)
            left[idx] -= 1
            n, seen = len(answer.results), work.counts.setdefault(idx, {})
            sent.append((query, n))
            if answer.status is SearchStatus.OK:
                # not compared with the same query: a day later it gives the same number again
                if looks_cut_off(n, max((k for q, k in seen.items() if q != query), default=None)):
                    answer = dataclasses.replace(answer, complete=False)
                seen[query] = max(n, seen.get(query, 0))
            elif answer.status is SearchStatus.FAILED:
                if clock() >= end:
                    return result, sent
                out.error = answer.error or "Prowlarr did not answer"
            result = engine.judge_search(t, answer, True)
            if result.cause is not X.CUT_OFF:
                break
        return result, sent

    def over() -> bool:
        return out.error is not None or end - clock() < SEARCH_MIN_S

    for host, targets in work.due.items():
        if over():
            break
        idx = work.indexer[host]
        info = indexers.get(idx)
        name = (idx, info.name if info is not None else work.names[idx])
        stop: ListingCause | None = None
        if info is None or not info.torrents:
            stop, out.problems[host] = X.NO_INDEXER, "the indexer no longer exists in Prowlarr"
        elif not info.enabled or not info.healthy:
            stop = X.INDEXER_DOWN
            out.problems[host] = info.problem or "the indexer is switched off in Prowlarr"
        elif left[idx] < 2 and not control_only:
            continue  # a control alone would be wasted
        elif not work.controls[host]:
            stop = X.NO_CONTROL
        if stop is None:
            good = False
            for t in work.controls[host]:
                if left[idx] <= 0 or over():
                    break
                result, sent = search(idx, t)
                if result is None:
                    return _cut_short(out, now, name, t.key, sent)
                out.rows.append(_row(now, name, t.key, result, control=True, answers=sent))
                if result.verdict in (V.LISTED, V.MAYBE_LISTED):
                    good = True
                    out.good_controls[host] = (t.key, result.verdict is V.LISTED)
                    break
                if result.cause in (X.LIMIT, X.INDEXER_DOWN, X.FAILED):
                    stop = result.cause
                    break
            if out.error is not None or (not good and stop is None and over()):
                break  # the second control was not reached
            if not good:
                stop = stop or X.CONTROL_FAILED
                if stop is X.CONTROL_FAILED:
                    out.problems[host] = "a working torrent of this tracker was not found on the indexer"
                elif stop is X.INDEXER_DOWN:
                    out.problems[host] = "the indexer did not answer"
        if control_only or stop is X.LIMIT:
            continue  # LIMIT: tomorrow again
        for t in targets:
            if stop is not None:
                out.rows.append(_row(now, name, t.key, no_answer(stop), control=False))
                continue
            if left[idx] <= 0 or over():
                break
            result, sent = search(idx, t)
            if result is None:
                return _cut_short(out, now, name, t.key, sent)
            if result.cause is X.LIMIT:
                break
            out.rows.append(_row(now, name, t.key, result, control=False, answers=sent))
            if result.cause in (X.INDEXER_DOWN, X.FAILED):
                break
    return out


def _cut_short(
    out: Outcome, now: datetime, name: tuple[int, str], key: TorrentKey, sent: list[tuple[str, int]]
) -> Outcome:
    """The step was over in the middle of a search. It counts for the daily limit, and the torrent stays due: the row is
    kept as a control, which is never evidence."""
    out.rows.append(_row(now, name, key, no_answer(X.FAILED), control=True, answers=sent))
    return out


def store(db: Session, work: Work, out: Outcome, run_id: int | None, now: datetime) -> None:
    """Right after the searches, whatever becomes of the run: they were sent. The caller commits."""
    for r in out.rows:
        r.run_id = run_id
    db.add_all(out.rows)
    row = get(db)
    if row is not None:
        if out.error is not None:
            row.last_error = out.error
        elif out.asked:
            row.last_ok_at, row.last_error = now, None
    for p in db.scalars(select(models.IndexerPair)):
        host = p.tracker_host
        if p.indexer_id is None or work.indexer.get(host) != p.indexer_id:
            continue  # not asked, or paired anew while the searches ran
        if host in out.good_controls:
            key, by_hash = out.good_controls[host]
            p.control_client_id, p.control_hash = key
            p.problem, p.last_checked_at = None, now
            if by_hash:
                p.state = "proven"
        elif host in out.problems:
            p.problem, p.last_checked_at = out.problems[host], now
    db.execute(delete(models.ListingSearch).where(models.ListingSearch.at < now - KEEP))


# ---------------------------------------------------------------------------------------------- in words


_CAUSE = {
    X.INDEXER_DOWN: "the indexer did not answer",
    X.FAILED: "Prowlarr did not answer",
    X.LIMIT: "the daily number of searches was used up",
    X.CUT_OFF: "the answer may be incomplete, because it was cut off or the indexer hides torrents",
    X.EMPTY: "the site showed nothing for this title",
    X.CONTROL_FAILED: "a working torrent of this tracker was not found either, so the search proves nothing",
    X.NO_CONTROL: "there is no working torrent of this tracker to compare with",
    X.NO_TITLE: "its name holds no title to search for",
    X.NO_INDEXER: "its tracker is not paired with an indexer",
}


def message(check: ListingCheck) -> str:
    r = check.result
    if r.verdict is V.LISTED:
        return "The tracker's site still lists this torrent, although the tracker says it is gone."
    if r.verdict is V.MAYBE_LISTED:
        return "The tracker's site lists something with the same size or name. It may be this torrent or a new upload."
    if r.verdict is V.ABSENT:
        return (
            f"The tracker's site shows {r.same_title} other release(s) of this title, not this one. That supports what "
            "the tracker says, but does not prove it."
        )
    return f"No answer: {_CAUSE[r.cause] if r.cause else 'unknown'}."
