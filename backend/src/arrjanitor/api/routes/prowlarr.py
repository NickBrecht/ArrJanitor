"""Prowlarr and the pairing of trackers with its indexers (SPEC 5.9)."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from arrjanitor.contracts.engine import LISTING_CHECK
from arrjanitor.contracts.errors import IntegrationError
from arrjanitor.contracts.models import TrackerClass
from arrjanitor.contracts.prowlarr import IndexerInfo, ProwlarrClient, ProwlarrConfig
from arrjanitor.db import models
from arrjanitor.services import listings
from arrjanitor.services.audit import audit
from arrjanitor.services.runner import Integrations, last_seen_info
from arrjanitor.services.runner import safe_error as describe
from arrjanitor.services.urls import UrlError, same_origin

from ..deps import Principal, get_db, require_auth
from ..errors import ApiError, conflict, not_found
from ..schemas import (
    MASK,
    IndexerOut,
    PairIn,
    PairOut,
    PairState,
    PairTestOut,
    ProwlarrIn,
    ProwlarrOut,
    TestResultOut,
)
from .sources import _integrations, _real, _run_test, _secret_required, _url

router = APIRouter(prefix="/prowlarr", tags=["prowlarr"])
Auth = Annotated[Principal, Depends(require_auth)]
Db = Annotated[Session, Depends(get_db)]


def _out(r: models.Prowlarr) -> ProwlarrOut:
    keys = ("url", "enabled", "verify_tls", "timeout_s", "searches_per_day", "created_at", "updated_at", "last_ok_at")
    return ProwlarrOut(**{k: getattr(r, k) for k in keys}, api_key=MASK, last_error=r.last_error)


def _row(db: Session) -> models.Prowlarr:
    row = listings.get(db)
    if row is None:
        raise conflict("Prowlarr is not set up")
    return row


def _config(body: ProwlarrIn, db: Session) -> ProwlarrConfig:
    url, key, stored = _url(body.url), body.api_key, listings.get(db)
    if not _real(key):
        if stored is None or not same_origin(stored.url, url):
            raise _secret_required("api_key")
        key = stored.api_key
    return ProwlarrConfig(url=url, api_key=key, timeout_s=body.timeout_s, verify_tls=body.verify_tls)


def _client(integ: Integrations, cfg: ProwlarrConfig) -> ProwlarrClient:
    integ.check_target(cfg.url)
    if integ.make_prowlarr_client is None:
        raise NotImplementedError("Prowlarr client")
    return integ.make_prowlarr_client(cfg)


def _indexers(integ: Integrations, cfg: ProwlarrConfig) -> list[IndexerInfo]:
    client = None
    try:
        client = _client(integ, cfg)
        return client.indexers()
    except (IntegrationError, UrlError) as exc:
        raise conflict(f"Prowlarr did not answer: {describe(exc)}") from exc
    finally:
        if client is not None:
            client.close()


@router.get("", response_model=ProwlarrOut | None, summary="null when it is not set up")
def get_prowlarr(_: Auth, db: Db) -> ProwlarrOut | None:
    row = listings.get(db)
    return _out(row) if row is not None else None


@router.put("", response_model=ProwlarrOut)
def put_prowlarr(body: ProwlarrIn, p: Auth, db: Db) -> ProwlarrOut:
    cfg, row = _config(body, db), listings.get(db)
    new = row is None
    if row is None:
        row = models.Prowlarr(id=1)
        db.add(row)
    elif not same_origin(row.url, cfg.url):  # another Prowlarr: its indexer numbers mean something else
        db.execute(delete(models.IndexerPair))
        db.execute(delete(models.ListingSearch))
    row.url, row.api_key, row.last_error = cfg.url, cfg.api_key, None
    for k in ("enabled", "verify_tls", "timeout_s", "searches_per_day"):
        setattr(row, k, getattr(body, k))
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message="Prowlarr added" if new else "Prowlarr updated",
        details={"entity": "prowlarr", "id": 1, "fields": sorted(body.model_fields_set)},
    )
    return _out(row)


@router.delete("", status_code=204, summary="Also forgets the pairs and every search")
def delete_prowlarr(p: Auth, db: Db) -> None:
    db.delete(_row(db))
    db.execute(delete(models.IndexerPair))
    db.execute(delete(models.ListingSearch))
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message="Prowlarr removed",
        details={"entity": "prowlarr", "id": 1},
    )


@router.post("/test", response_model=TestResultOut, summary="Test unsaved settings; api_key MASK uses the stored key")
def test_prowlarr(body: ProwlarrIn, request: Request, _: Auth, db: Db) -> TestResultOut:
    cfg = _config(body, db)
    return _run_test(lambda: _client(_integrations(request), cfg))


@router.get("/indexers", response_model=list[IndexerOut], summary="Asks Prowlarr now; 409 when it does not answer")
def list_indexers(request: Request, _: Auth, db: Db) -> list[IndexerOut]:
    cfg = listings.config(_row(db))
    used = listings.used_today(db, request.app.state.runs.clock())
    db.commit()  # nothing stays open while Prowlarr is asked
    return [
        IndexerOut(
            id=i.id,
            name=i.name,
            enabled=i.enabled,
            healthy=i.healthy,
            problem=i.problem,
            hosts=list(i.hosts),
            searches_24h=used.get(i.id, 0),
        )
        for i in _indexers(_integrations(request), cfg)
        if i.torrents
    ]


def _hosts(db: Session) -> Counter[str]:
    return Counter(h for hosts in db.scalars(select(models.Torrent.tracker_hosts)) for h in set(hosts or ()))


def _keys(db: Session) -> dict[str, set[tuple[int, str]]]:
    out: dict[str, set[tuple[int, str]]] = {}
    t = models.Torrent
    for cid, h, hosts in db.execute(select(t.client_id, t.hash, t.tracker_hosts)):
        for host in hosts or ():
            out.setdefault(host, set()).add((cid, h))
    return out


def _pair(
    host: str,
    n: int,
    p: models.IndexerPair | None,
    hint: IndexerInfo | None = None,
    state: listings.ControlState | None = None,
) -> PairOut:
    state = state or listings.ControlState()
    if p is None:
        return PairOut(
            tracker_host=host,
            torrents=n,
            indexer_id=hint.id if hint else None,
            indexer_name=hint.name if hint else None,
            state=PairState.SUGGESTED if hint else PairState.NONE,
        )
    return PairOut(
        tracker_host=host,
        torrents=n,
        indexer_id=p.indexer_id,
        indexer_name=p.indexer_name,
        state=PairState(p.state),
        problem=p.problem,
        last_checked_at=p.last_checked_at,
        cannot_check=state.cannot_check,
        failing_since=state.failing_since,
    )


@router.get("/pairs", response_model=list[PairOut], summary="One entry per tracker of the current torrents")
def list_pairs(request: Request, _: Auth, db: Db) -> list[PairOut]:
    """Most torrents first. Without an answer from Prowlarr there are no suggestions."""
    cfg = listings.config(_row(db))
    hosts, rows = _hosts(db), {p.tracker_host: p for p in db.scalars(select(models.IndexerPair))}
    keys = _keys(db)
    states = {h: listings.control_state(db, p.indexer_id, keys.get(h, ())) for h, p in rows.items() if p.indexer_id}
    db.commit()
    indexers: list[IndexerInfo] = []
    if any(h not in rows for h in hosts):
        try:
            indexers = _indexers(_integrations(request), cfg)
        except ApiError:
            pass  # the page still shows what is stored; /indexers says what is wrong
    return [
        _pair(h, n, rows.get(h), None if h in rows else listings.suggestion(h, indexers), states.get(h))
        for h, n in sorted(hosts.items(), key=lambda x: (-x[1], x[0]))
    ]


def _choose(request: Request, db: Session, host: str, indexer_id: int) -> tuple[Counter[str], IndexerInfo]:
    hosts, cfg = _hosts(db), listings.config(_row(db))
    if host not in hosts:
        raise not_found("tracker")
    db.commit()
    info = next((i for i in _indexers(_integrations(request), cfg) if i.id == indexer_id and i.torrents), None)
    if info is None:
        raise not_found("indexer")
    return hosts, info


def _save(db: Session, host: str, info: IndexerInfo, state: PairState) -> models.IndexerPair:
    row = db.get(models.IndexerPair, host)
    if row is None:
        row = models.IndexerPair(tracker_host=host, state=state.value)
        db.add(row)
    if row.indexer_id != info.id:
        row.control_client_id = row.control_hash = row.problem = row.last_checked_at = None
        row.state = state.value
    elif row.state != PairState.PROVEN.value:
        row.state = state.value
    row.indexer_id, row.indexer_name = info.id, info.name
    return row


def _note(db: Session, p: Principal, host: str, text: str) -> None:
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"tracker {host}: {text}",
        details={"entity": "indexer_pair", "tracker_host": host},
    )


@router.put("/pairs/{tracker_host}", response_model=PairOut)
def put_pair(tracker_host: str, body: PairIn, request: Request, p: Auth, db: Db) -> PairOut:
    host = tracker_host.lower()
    if body.indexer_id is None:
        _row(db)
        hosts = _hosts(db)
        if host not in hosts:
            raise not_found("tracker")
        row = db.get(models.IndexerPair, host) or models.IndexerPair(tracker_host=host, state=PairState.NONE.value)
        db.add(row)
        row.indexer_id = row.indexer_name = row.control_client_id = row.control_hash = row.problem = None
        row.state = PairState.NONE.value
        _note(db, p, host, "no indexer")
        return _pair(host, hosts[host], row)
    hosts, info = _choose(request, db, host, body.indexer_id)
    row = _save(db, host, info, PairState.CONFIRMED)
    _note(db, p, host, f"paired with indexer '{info.name}'")
    return _pair(host, hosts[host], row)


def _living(db: Session, host: str) -> list[Any]:
    """Torrents of this tracker to look for: complete, and working as far as their state was read."""
    out = []
    for t in db.scalars(select(models.Torrent).where(models.Torrent.progress >= 1.0)):
        said = {s.get("tracker_class") for s in t.tracker_status or ()}
        if host in (t.tracker_hosts or ()) and said <= {TrackerClass.OK.value}:
            out.append(t)
    return sorted(out, key=lambda t: (not t.arr_instance_ids, -(t.completed_at.timestamp() if t.completed_at else 0)))


@router.post("/pairs/{tracker_host}/test", response_model=PairTestOut)
def test_pair(tracker_host: str, body: PairIn, request: Request, p: Auth, db: Db) -> PairTestOut:
    """Looks for a working torrent of this tracker on the indexer. Found by its hash: the pair becomes "proven"."""
    if body.indexer_id is None:
        raise conflict("choose an indexer first")
    host, runs = tracker_host.lower(), request.app.state.runs
    if LISTING_CHECK not in getattr(runs.engine, "CAPABILITIES", frozenset()):
        raise conflict("this version cannot search yet")
    row = _row(db)
    now = runs.clock()
    left = row.searches_per_day - listings.used_today(db, now).get(body.indexer_id, 0)
    if left <= 0:
        raise conflict("the daily number of searches on this indexer is used up; try again tomorrow or raise it")
    _, info = _choose(request, db, host, body.indexer_id)
    pool = _living(db, host)[: listings.CONTROL_POOL]
    found = (runs.engine.search_target(last_seen_info(t.client_id, t), None) for t in pool)
    keys = frozenset(_keys(db).get(host, ()))
    state = listings.control_state(db, info.id, keys)
    known = {t.hash for t in pool if t.arr_instance_ids}
    targets = listings.choose_controls((t for t in found if t is not None), state, None, known)
    if not targets:
        raise conflict("there is no working torrent of this tracker with a title to look for")
    cfg = listings.config(_row(db))
    counts = listings.result_counts(db).get(info.id, {})
    db.commit()
    work = listings.Work(
        due={host: targets[:1]},
        controls={host: targets},
        indexer={host: info.id},
        states={host: state},
        torrents={host: keys},
        left={info.id: left},
        counts={info.id: counts},
        names={info.id: info.name},
    )
    if not runs.searching.acquire(blocking=False):
        raise conflict("another test is going on")
    try:
        if runs.running_run_id is not None:  # nothing is searched between reading the sources and acting
            raise conflict("a scan is running; try again when it is finished")
        client = _client(_integrations(request), cfg)
        try:
            out = listings.ask(client, runs.engine, work, now, step_s=60.0, control_only=True)
        finally:
            client.close()
    finally:
        runs.searching.release()
    good = out.good_controls.get(host)
    if good is not None:
        _save(db, host, info, PairState.CONFIRMED if not good[1] else PairState.PROVEN)
        db.flush()
    listings.store(db, work, out, None, now)
    db.commit()
    if good is None:
        why = out.error or out.problems.get(host)
        last = out.rows[-1] if out.rows else None
        if why is None and last is not None:
            why = listings.message(listings._check(last))
        return PairTestOut(ok=False, by_hash=False, message=f"Not found. {why or ''}".strip())
    _note(db, p, host, f"found on indexer '{info.name}'")
    how = "by its info hash, so the pair is certain" if good[1] else "by size or name; this indexer shows no hashes"
    name = next(t.name for t in targets if t.key == good[0])
    return PairTestOut(ok=True, by_hash=good[1], message=f"{name} was found {how}.")
