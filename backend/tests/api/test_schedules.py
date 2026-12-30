"""SPEC 7.1: the recheck looks and never acts; one full scan a day; both together over time. With the real engine."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import datetime, timedelta

import pytest

from arrjanitor.api.schemas import RunTrigger
from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError
from arrjanitor.db import models
from arrjanitor.scheduler import compute_next_recheck, compute_next_run, daily_tick, interval_tick

from .conftest import Harness
from .movies import Movies, old
from .test_advance import movies
from .test_prowlarr import HOST
from .test_prowlarr import setup as prowlarr
from .test_real_engine import rh  # noqa: F401 - fixture
from .test_unregistered import UNREG, put, says, tr


def recheck(m: Movies) -> dict:
    m.runs.start(RunTrigger.RECHECK)
    m.h.wait()
    run = m.h.client.get("/api/v1/runs").json()["items"][0]
    assert run["trigger"] == "recheck", run
    return run


@pytest.fixture
def no_arr(rh: Harness, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201, F811
    """Fails when a recheck asks an arr."""

    def arm() -> None:
        def no(cfg):  # noqa: ANN001, ANN202
            raise AssertionError("a recheck asks no arr")

        monkeypatch.setattr(rh.client.app.state.integrations, "make_arr_client", no)

    return arm


@pytest.mark.parametrize("mode", ["report", "manual", "auto"])
def test_a_recheck_changes_nothing_in_a_client(rh: Harness, no_arr, mode: str) -> None:  # noqa: ANN001, F811
    m = movies(rh, 3, mode="manual")
    m.approve(old(0))
    for n in range(3):
        m.change(old(n), seeding_time=timedelta(days=30))
    rh.set_mode(mode)
    no_arr()
    run = recheck(m)
    assert run["status"] == "succeeded" and m.calls == []
    want = {"report": "eligible", "manual": "pending_approval", "auto": "eligible"}[mode]
    assert m.cand(old(1))["status"] == want, "ready, as far as can be told"
    x = m.cand(old(0))
    if mode == "manual":
        assert x["status"] == "approved" and x["advance_approval"], "the daily run carries it out"
    recheck(m)
    assert m.calls == []


def test_numbers_and_seeders_are_updated(rh: Harness, no_arr) -> None:  # noqa: ANN001, F811
    m = movies(rh, 1)
    no_arr()
    m.change(old(0), seeding_time=timedelta(days=9), ratio=0.5, seeders=2)
    recheck(m)
    x = m.cand(old(0))
    assert (x["seeders"], x["ratio"]) == (2, 0.5) and x["unmet"][0]["message"] == "seeded 9 of 14 days"
    assert x["media"] and x["media"][0]["status"] == "replaced", "what the arrs said stays"
    t = rh.client.get("/api/v1/torrents", params={"hash": old(0)}).json()["items"][0]
    assert t["headline_reason"] == "superseded" and t["seeders"] == 2


def test_no_new_candidate_and_no_torrent_added_since(rh: Harness, no_arr) -> None:  # noqa: ANN001, F811
    m = movies(rh, 1)
    ref = m.ref(5)
    m.events += [m.ev(990, c.HistoryEventType.GRABBED, m.now, ref, "ee" * 20)]
    m.publish()
    put(rh, m.cid, dataclasses.replace(m.torrent("ee" * 20, 5, 1, 1), name="Added.Later"))
    no_arr()
    recheck(m)
    assert len(rh.candidates()) == 1
    assert rh.client.get("/api/v1/torrents", params={"q": "Added"}).json()["total"] == 0


def test_a_torrent_that_left_and_one_that_came_back(rh: Harness, no_arr) -> None:  # noqa: ANN001, F811
    m = movies(rh, 1, cross=1)
    gone = m.client.torrents.pop(old(0))
    no_arr()
    recheck(m)
    assert m.cand(old(0))["status"] == "gone"
    m.client.torrents[old(0)] = gone
    recheck(m)
    assert m.cand(old(0))["status"] == "gone", "evaluated afresh by the next full scan"


@pytest.mark.parametrize("broken", ["down", "empty"])
def test_a_client_that_cannot_be_read_concludes_nothing(rh: Harness, no_arr, broken: str) -> None:  # noqa: ANN001, F811
    m = movies(rh, 5)
    m.approve(old(0))
    before = [m.cand(old(n)) for n in range(5)]
    kept = dict(m.client.torrents)
    if broken == "down":
        rh.world.client_fail[m.cid] = ServiceUnreachableError("deluge")
    else:
        m.client.torrents.clear()
    no_arr()
    assert recheck(m)["status"] == "partial"
    m.client.torrents.update(kept)
    rh.world.client_fail.clear()
    after = [m.cand(old(n)) for n in range(5)]
    keys = ("status", "advance_approval", "reasons")
    assert [[x[k] for k in keys] for x in after] == [[x[k] for k in keys] for x in before]


def test_after_a_restart_it_only_observes(rh: Harness, no_arr) -> None:  # noqa: ANN001, F811
    m = movies(rh, 1)
    m.approve(old(0))
    m.runs._library = None
    m.change(old(0), seeding_time=timedelta(days=30), seeders=9)
    no_arr()
    assert recheck(m)["status"] == "succeeded"
    x = m.cand(old(0))
    assert x["status"] == "waiting" and x["advance_approval"]
    assert rh.client.get("/api/v1/torrents", params={"hash": old(0)}).json()["items"][0]["seeders"] == 9


def test_changed_connections_make_the_last_scan_useless(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1)
    assert m.runs._library is not None
    r = rh.patch(f"/api/v1/instances/{m.iid}", {"url": "http://127.0.0.2:18989", "api_key": "other-key"})
    assert r.status_code == 200, r.text
    m.change(old(0), seeding_time=timedelta(days=30))
    recheck(m)
    assert m.cand(old(0))["status"] == "waiting"


# --------------------------------------------------------------------------------------------- unregistered (S2)


def test_a_recheck_starts_and_counts_the_streak_and_a_full_scan_offers(rh: Harness, no_arr) -> None:  # noqa: ANN001, F811
    m, site, dead = prowlarr(rh)
    site.listed.discard(dead.hash)
    put(rh, m.cid, *(tr(400 + n, m.cid, HOST) for n in range(80)))  # so that two dead ones are not many
    rh.scan()
    late = next(t for t in m.client.torrents.values() if t.tracker_status[0].state is c.TrackerState.WORKING)
    says(rh, m.cid, late, UNREG)  # a known torrent turns
    real = rh.client.app.state.integrations.make_arr_client
    no_arr()
    for _ in range(17):
        m.now += timedelta(hours=3)
        recheck(m)
    assert late.hash not in [x["hash"] for x in rh.candidates()], "a candidate only in a full scan"
    x = m.cand(dead.hash)
    assert x["status"] == "waiting" and x["reasons"][0]["code"] == "awaits_full_scan" and x["unregistered"]["scans"] > 3
    stats = rh.client.get("/api/v1/runs").json()["items"][0]["stats"]
    statuses = [k["status"] for k in rh.candidates()]
    assert (stats["eligible"], stats["waiting"], stats["unregistered"]) == (0, 1, 1) and statuses == ["waiting"]
    assert x["auto_removal"]["ready"] is False and "next full scan" in x["summary"], x["summary"]
    assert [k["verdict"] for k in x["listing"]["checks"]] == ["absent", "absent"], "Prowlarr is asked in a recheck, too"
    rh.client.app.state.integrations.make_arr_client = real
    rh.scan()
    x = m.cand(dead.hash)
    assert x["status"] == "pending_approval" and x["auto_removal"]["ready"] is True
    since = datetime.fromisoformat(m.cand(late.hash)["unregistered"]["since"])
    assert m.now - since == timedelta(hours=48), "counted from the recheck that saw it first"
    recheck(m)
    assert m.cand(dead.hash)["status"] == "pending_approval", "what was offered stays offered"


def test_listed_again_in_a_recheck(rh: Harness, no_arr) -> None:  # noqa: ANN001, F811
    m, _, dead = prowlarr(rh)
    m.approve(dead.hash)
    says(rh, m.cid, dead, None)
    no_arr()
    recheck(m)
    x = m.cand(dead.hash)
    assert x["status"] == "not_superseded" and x["approval_revoked"]["cause"] == "no_longer_candidate"


# --------------------------------------------------------------------------------------------- the clock (S3, S4)


def simulate(m: Movies, hours: float, step_min: int = 15) -> list[tuple[str, datetime]]:
    """Runs the scheduler over time. Every run that started, with its time."""
    end, seen = m.now + timedelta(hours=hours), _runs(m)
    out = []
    while m.now < end:
        m.now += timedelta(minutes=step_min)
        for tick in (daily_tick, interval_tick):
            tick(m.runs, m.start - timedelta(days=1))
            m.h.wait()
        for run in _runs(m)[len(seen) :]:
            out.append((run[0], run[1]))
        seen = _runs(m)
    return out


def _runs(m: Movies) -> list[tuple[str, datetime]]:
    with m.h.client.app.state.sessionmaker() as db:
        return [(r.trigger, r.started_at) for r in db.query(models.Run).order_by(models.Run.id)]


def schedule(h: Harness, **kw) -> None:  # noqa: ANN003
    r = h.patch("/api/v1/settings", {"full_scan_daily": True, "recheck_enabled": True, **kw})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("tz", ["UTC", "Europe/Zurich", "America/New_York"])
def test_two_days(rh: Harness, monkeypatch: pytest.MonkeyPatch, tz: str) -> None:  # noqa: F811
    monkeypatch.setenv("TZ", tz)
    m = movies(rh, 1)
    schedule(rh)
    got = simulate(m, 48)
    full = [at for trigger, at in got if trigger == "daily_check"]
    assert len(full) == 2 and {t for t, _ in got} == {"daily_check", "recheck"}
    from arrjanitor.services import daily

    assert {at.astimezone(daily.zone()).hour for at in full} == {4}
    gaps = {(b - a).total_seconds() / 3600 for (_, a), (_, b) in zip(got, got[1:], strict=False)}
    assert max(gaps) <= 3.01, "never longer than three hours without a look"
    assert m.calls == []


def test_one_run_finds_decides_and_removes(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2)
    schedule(rh)
    m.approve(old(0))
    for n in range(2):
        m.change(old(n), seeding_time=timedelta(days=30))
    rh.set_mode("auto")
    got = simulate(m, 24)
    assert [t for t, _ in got].count("daily_check") == 1
    assert {h for _, h, _ in m.calls} == {old(0), old(1)}
    dash = rh.client.get("/api/v1/dashboard").json()
    assert dash["last_full_scan"]["trigger"] == "daily_check" and dash["last_recheck"]["trigger"] == "recheck"


def test_without_the_daily_check_approvals_in_advance_wait(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1)
    m.approve(old(0))
    schedule(rh, daily_check_enabled=False)
    m.change(old(0), seeding_time=timedelta(days=30))
    got = simulate(m, 24)
    assert "daily_check" in [t for t, _ in got] and m.calls == []


def test_missed_days_run_once_and_a_failed_source_is_tried_again(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1)
    schedule(rh, recheck_enabled=False)
    m.now += timedelta(days=4)
    assert [t for t, _ in simulate(m, 1)] == ["daily_check"]
    rh.world.arr_fail[m.iid] = ServiceUnreachableError("tv")
    m.at_clock(3, 45)
    got = simulate(m, 4)
    assert [t for t, _ in got] == ["daily_check"] * 3
    rh.world.arr_fail.clear()


def test_by_interval_as_before_and_rechecks_do_not_postpone_it(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1)
    schedule(rh, full_scan_daily=False, scan_interval_minutes=600)
    got = simulate(m, 41)
    scans = [at for t, at in got if t == "scheduled"]
    assert len(scans) == 4 and all(b - a <= timedelta(hours=10.5) for a, b in zip(scans, scans[1:], strict=False))
    assert [t for t, _ in got].count("recheck") >= 9 and "daily_check" not in [t for t, _ in got]


def test_switched_off(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1)
    schedule(rh, scheduler_enabled=False, recheck_enabled=False)
    assert simulate(m, 48, 60) == []
    m.approve(old(0))
    assert [t for t, _ in simulate(m, 24, 60)] == ["daily_check"], "the check of 6.7 as before"


def test_next_times(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1)
    schedule(rh)
    with rh.client.app.state.sessionmaker() as db:
        full = compute_next_run(db, m.start - timedelta(days=1), m.now)
        look = compute_next_recheck(db, m.start - timedelta(days=1))
    assert full is not None and full.hour == 4 and timedelta(0) < full - m.now <= timedelta(days=1)
    assert look is not None and look - m.now == timedelta(hours=3)
    assert rh.patch("/api/v1/settings", {"recheck_interval_minutes": 5}).status_code == 422


def test_the_first_full_scan_does_not_wait_for_the_night(rh: Harness) -> None:  # noqa: F811
    rh.add_sources()
    with rh.client.app.state.sessionmaker() as db:
        start = rh.client.app.state.started_at
        assert compute_next_run(db, start) == start + timedelta(seconds=60)
        assert compute_next_recheck(db, start) is None


def test_upgrade_keeps_the_interval_and_new_installations_get_both(env, rh: Harness) -> None:  # noqa: ANN001, F811
    from arrjanitor.db.session import make_engine, make_sessionmaker, migrate
    from arrjanitor.services.bootstrap import get_settings, seed_defaults

    s = rh.client.get("/api/v1/settings").json()
    assert s["full_scan_daily"] is True and s["recheck_enabled"] is True and s["recheck_interval_minutes"] == 180
    path = env.db_path.with_name("older.db")
    eng = make_engine(path)
    migrate(eng, backup_dir=env.backup_dir)
    con = sqlite3.connect(path)
    con.execute("insert into settings (key, value, updated_at) values ('scan_interval_minutes', '600', '2026-01-01')")
    con.commit()
    con.close()
    with make_sessionmaker(eng)() as db:
        seed_defaults(db)
        got = get_settings(db)
    assert (got["scan_interval_minutes"], got["full_scan_daily"], got["recheck_enabled"]) == (600, False, False)


@pytest.mark.parametrize("remembers", [True, False])
def test_the_numbers_of_a_recheck_agree_with_the_list(rh: Harness, no_arr, remembers: bool) -> None:  # noqa: ANN001, F811
    m, _, _ = prowlarr(rh, unregistered_min_hours=3)
    put(rh, m.cid, *(tr(400 + n, m.cid, HOST) for n in range(80)))
    rh.scan()
    m.now += timedelta(hours=4)
    rh.scan()  # the first one is offered
    late = [t for t in m.client.torrents.values() if t.tracker_status[0].state is c.TrackerState.WORKING][-3:]
    for t in late:
        says(rh, m.cid, t, UNREG)
    rh.scan()  # three more on the list, waiting
    if not remembers:
        m.runs._library = None
    no_arr()
    for _ in range(2):
        m.now += timedelta(hours=3)
        stats = recheck(m)["stats"]
    got = [x["status"] for x in rh.candidates()]
    assert (stats["eligible"], stats["waiting"]) == (got.count("pending_approval"), got.count("waiting")) == (1, 3)
    assert stats["unregistered"] == 4
