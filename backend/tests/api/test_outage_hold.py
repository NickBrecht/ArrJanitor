"""SPEC 5.7 U5 through the runner and the database: a hold does not end by time unless the owner wants it."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import pytest

from arrjanitor.config import EnvConfig
from arrjanitor.contracts import models as c
from arrjanitor.db import models

from .conftest import Harness
from .movies import Movies
from .test_advance import movies
from .test_real_engine import rh  # noqa: F401 - fixture
from .test_unregistered import UNREG, put, says, tr

HOST = "small.example.org"


def small(h: Harness, dead: int = 2, alive: int = 6, **settings) -> tuple[Movies, list[c.TorrentInfo]]:  # noqa: ANN003
    m = movies(h, 0)
    body = {"clean_unregistered": True, "unregistered_min_scans": 2, "unregistered_min_hours": 48, **settings}
    assert h.patch("/api/v1/settings", body).status_code == 200
    ts = [tr(n, m.cid, HOST) for n in range(1, dead + alive + 1)]
    put(h, m.cid, *ts)
    h.scan()
    for t in ts[:dead]:
        says(h, m.cid, t, UNREG)
    h.scan()
    return m, ts


def later(m: Movies, days: float) -> None:
    m.now += timedelta(days=days)
    m.h.scan()


def tracker(h: Harness) -> dict:
    return next(x for x in h.client.get("/api/v1/unregistered/trackers").json() if x["tracker_host"] == HOST)


def test_defaults_and_range(rh: Harness) -> None:  # noqa: F811
    s = rh.client.get("/api/v1/settings").json()
    assert (s["outage_hold_expires"], s["outage_hold_days"]) == (False, 14)
    for bad in (1, 366):
        assert rh.patch("/api/v1/settings", {"outage_hold_days": bad}).status_code == 422


def test_off_holds_for_a_year_until_it_is_released(rh: Harness) -> None:  # noqa: F811
    m, ts = small(rh)
    for _ in range(12):
        later(m, 30)
    x = m.cand(ts[0].hash)
    assert x["status"] == "waiting" and x["eligible_at"] is None and x["unregistered"]["scans"] > 10
    assert "or until you release the tracker" in x["reasons"][0]["message"]
    t = tracker(rh)
    assert (t["hold"], t["held"], t["until"], t["can_release"]) == ("share", 2, None, True)
    assert rh.post("/api/v1/unregistered/holds/release", {"tracker_host": HOST}).json() == {"released": 2}
    rh.scan()
    assert {m.cand(t.hash)["status"] for t in ts[:2]} == {"pending_approval"}
    assert m.calls == []


def test_on_lets_go_and_off_again_takes_nothing_back(rh: Harness) -> None:  # noqa: F811
    m, ts = small(rh, outage_hold_expires=True, outage_hold_days=14)
    later(m, 13.5)
    x = m.cand(ts[0].hash)
    assert x["status"] == "waiting" and tracker(rh)["until"] == x["eligible_at"] is not None
    later(m, 1)
    x = m.cand(ts[0].hash)
    assert x["status"] == "pending_approval" and x["unregistered"]["scans"] == 3, "its time goes on"
    rh.patch("/api/v1/settings", {"outage_hold_expires": False})
    later(m, 1)
    assert m.cand(ts[0].hash)["status"] == "pending_approval"


def test_the_first_run_with_two_days_then_off(rh: Harness) -> None:  # noqa: F811
    """The advice of the docs: what is dead already turns up after two days, and later ones are held."""
    m, ts = small(rh, outage_hold_expires=True, outage_hold_days=2)
    later(m, 2.1)
    assert {m.cand(t.hash)["status"] for t in ts[:2]} == {"pending_approval"}
    rh.patch("/api/v1/settings", {"outage_hold_expires": False, "outage_hold_days": 14})
    says(rh, m.cid, ts[5], UNREG)
    later(m, 0.1)
    for _ in range(3):
        later(m, 20)
    assert m.cand(ts[5].hash)["status"] == "waiting"
    assert {m.cand(t.hash)["status"] for t in ts[:2]} == {"pending_approval"}, "what was offered stays"


def test_the_others_work_again(rh: Harness) -> None:  # noqa: F811
    m, ts = small(rh, dead=6, alive=30)
    later(m, 40)
    assert tracker(rh)["held"] == 6
    for t in ts[1:6]:
        says(rh, m.cid, t, None)
    later(m, 0.1)
    x = m.cand(ts[0].hash)
    assert tracker(rh)["hold"] is None and x["status"] == "waiting" and x["unregistered"]["scans"] == 1
    later(m, 2.1)
    assert m.cand(ts[0].hash)["status"] == "pending_approval"


def test_one_that_leaves_and_new_ones_free_nobody(rh: Harness) -> None:  # noqa: F811
    m, ts = small(rh, dead=2, alive=18)
    assert tracker(rh)["held"] == 2
    del rh.world.clients[m.cid].torrents[ts[0].hash]
    put(rh, m.cid, *[tr(n, m.cid, HOST) for n in range(100, 200)])
    later(m, 20)
    later(m, 20)
    assert m.cand(ts[1].hash)["status"] == "waiting" and tracker(rh)["held"] == 1
    says(rh, m.cid, ts[1], None)
    later(m, 0.1)
    assert tracker(rh)["hold"] is None


def test_a_client_that_is_switched_off_for_a_while(rh: Harness) -> None:  # noqa: F811
    """Its torrents were not seen working meanwhile, so they are still held, and nothing is shown for the tracker."""
    m, ts = small(rh)
    path = f"/api/v1/download-clients/{m.cid}"
    for on in (False, True):
        assert rh.patch(path, {"enabled": on}).status_code == 200
        later(m, 10)
        later(m, 10)
        shown = [x["tracker_host"] for x in rh.client.get("/api/v1/unregistered/trackers").json()]
        assert (HOST in shown) is on
    assert tracker(rh)["held"] == 2 and m.cand(ts[0].hash)["status"] == "waiting"


@pytest.mark.parametrize("held", [True, False])
def test_upgrade_from_0012(env: EnvConfig, held: bool) -> None:
    from alembic import command

    from arrjanitor.db.session import alembic_config, make_engine, migrate

    eng = make_engine(env.db_path)
    command.upgrade(alembic_config(eng), "0012")
    code = "unregistered_tracker_hold" if held else "eligible"
    status = "waiting" if held else "pending_approval"
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "insert into download_client (id, name, kind, url, enabled, verify_tls, timeout_s, created_at, updated_at)"
            " values (1, 'd', 'deluge', 'http://127.0.0.1:1', 1, 1, 30, '2026-01-01', '2026-01-01')"
        )
        conn.exec_driver_sql(
            "insert into unregistered_watch (client_id, hash, since, scans, baseline, guard_released, paused,"
            " known_before, message_scans, message_baseline) values (1, 'aa', '2026-12-20', 9, 0, 0, 0, 1, 9, 0)"
        )
        conn.exec_driver_sql(
            "insert into torrent (client_id, hash, name, size_bytes, content_path, save_path, tracker_hosts, state,"
            " progress, tags, arr_instance_ids, superseded, headline_reason, reasons, cross_seed_parents,"
            " tracker_status, first_seen_at, last_seen_at)"
            " values (1, 'aa', 'x', 1, '', '', '[\"t.example.org\"]', 'seeding',"
            " 1, '[]', '[]', 0, 'x', '[]', '[]', '[]', '2026-01-01', '2026-01-01')"
        )
        conn.exec_driver_sql(
            "insert into tracker_host_state (tracker_host, working, problems, unregistered, silent, hold, held)"
            " values ('t.example.org', 30, 0, 1, 0, ?, ?)",
            ("share" if held else None, int(held)),
        )
        conn.exec_driver_sql(
            "insert into candidate (client_id, hash, name, size_bytes, reclaimable_bytes, status, decision, kind,"
            " superseded_at, delete_data, shares_data_with, instance_ids, media, reasons, created_at, updated_at)"
            " values (1, 'aa', 'x', 1, 0, ?, 'waiting', 'unregistered', '2026-01-01', 0, '[]', '[]', '[]', ?,"
            " '2026-01-01', '2026-01-01')",
            (status, f'[{{"code": "{code}", "message": "x"}}]'),
        )
    assert migrate(eng, backup_dir=env.backup_dir) == "0013"
    con = sqlite3.connect(env.db_path)
    assert con.execute("select since, scans from unregistered_watch").fetchone() == ("2026-12-20", 9)
    (state,) = con.execute("select hold_state from tracker_host_state").fetchone()
    want = {"size": 10, "held": [[1, "aa"]], "trouble": [[1, "aa", "2026-12-20T00:00:00+00:00"]]}
    assert (json.loads(state) if state else None) == (want if held else None)
    con.close()


def test_a_hold_from_before_the_upgrade_goes_on(rh: Harness) -> None:  # noqa: F811
    """Held since 13 days, which 2.1.0-rc.1 did for "most of its torrents"; the detection window is over."""
    m, ts = small(rh, dead=5, alive=4)
    later(m, 13)
    with rh.client.app.state.sessionmaker() as db:
        state = db.get(models.TrackerHostState, HOST).hold_state
        assert len(state["held"]) == len(state["trouble"]) == 5 and state["size"] == 9
    later(m, 5)
    assert {m.cand(t.hash)["status"] for t in ts[:5]} == {"waiting"}
