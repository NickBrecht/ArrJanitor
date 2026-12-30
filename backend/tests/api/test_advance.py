"""SPEC 6.7: approving in advance and the daily check, with the real engine. Everything is invented."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError
from arrjanitor.db import models
from arrjanitor.services import daily

from .conftest import Harness
from .movies import Movies, new, old, xseed
from .test_real_engine import rh  # noqa: F401 - fixture
from .test_unregistered import UNREG, age, company, put, says, tr


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "UTC")


def movies(h: Harness, count: int = 1, mode: str = "manual", **kw) -> Movies:  # noqa: ANN003
    m = Movies(h, count, **kw)
    env = h.client.app.state.env
    h.client.app.state.env = env.model_copy(update={"scheduler": True})  # forecasts as if the loop ran
    # as an installation from before 2.1: full scans by interval, the daily check only for approvals (test_schedules.py
    # has the others)
    assert h.patch("/api/v1/settings", {"full_scan_daily": False, "recheck_enabled": False}).status_code == 200
    h.set_mode(mode)
    h.scan()
    m.tick()  # the first poll after the upgrade stores the clock
    return m


# --------------------------------------------------------------------------------------------- the happy path


def test_approved_early_and_removed_by_the_check_after_it_is_ready(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    x = m.cand(old(0))
    assert x["status"] == "waiting" and x["advance_approval"] is None
    assert [u["message"] for u in x["unmet"]] == ["seeded 5.7 of 14 days", "ratio 0.95 of 1"]
    info = x["approval"]
    assert (info["can_approve_now"], info["can_approve_in_advance"], info["can_force"]) == (False, True, True)
    assert info["ready_at"] == x["eligible_at"] and "approve it in advance" in info["message"]

    out = m.approve(old(0))
    x = out["candidate"]
    a = x["advance_approval"]
    assert out["apply_run_id"] is None and x["status"] == "waiting"
    assert (a["approved_by"], a["action"], a["delete_data"]) == ("user:admin", "remove_with_data", True)
    expected, ready = datetime.fromisoformat(a["expected_removal_at"]), datetime.fromisoformat(a["ready_at"])
    assert expected.hour == 4 and ready <= expected < ready + timedelta(days=1)
    assert "approved in advance, the daily check removes it on" in x["summary"]
    assert x["approval"]["can_approve_in_advance"] is False

    for _ in range(3):  # not ready: the check runs, removes nothing, and keeps the approval
        m.later(1)
        m.tick()
    assert m.calls == [] and m.cand(old(0))["advance_approval"] is not None

    m.later(6)
    m.at_clock(12)
    rh.scan()  # ready now, but an ordinary scan never carries it out
    x = m.cand(old(0))
    assert x["status"] == "approved" and "awaits_daily_check" in str(x["reasons"]) and m.calls == []
    assert x["summary"].endswith("UTC.") or "the daily check removes it on" in x["summary"]
    rh.scan()
    rh.client.app.state.runs.request_apply()
    rh.wait()
    assert m.calls == []

    n = m.checks()
    m.at_clock(3, 59)
    assert m.tick() == n + 1  # catches up the check of the day that later() jumped over
    assert m.calls == [("remove", old(0), True)]
    x = m.cand(old(0))
    assert x["status"] == "done" and x["advance_approval"] is None and x["approval"] is None
    assert m.audit("daily_check")[0]["message"] == "daily check: 1 removed, 0 approved in advance are left."
    act = m.audit("action")[0]["details"]
    assert act["approved_in_advance"]["by"] == "user:admin"
    dash = rh.client.get("/api/v1/dashboard").json()["daily_check"]
    assert dash["last_result"] == "1 removed, 0 approved in advance are left." and dash["message"] == ""


def test_without_approvals_no_run_and_no_read(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    reads = len(rh.world.seen_client_configs)
    for _ in range(5):
        m.later(1)
        assert m.tick() == 0
    assert len(rh.world.seen_client_configs) == reads


def test_ready_and_approved_again_acts_at_once(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    m.later(9)
    rh.scan()
    assert m.cand(old(0))["approval"]["can_approve_now"] is True
    out = m.approve(old(0))
    assert out["apply_run_id"] is not None and out["candidate"]["advance_approval"] is None
    rh.wait()
    assert m.calls == [("remove", old(0), True)] and m.checks() == 0


def test_flag_changes_nothing_for_a_ready_one_and_is_needed_for_a_waiting_one(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2)
    r = rh.post(f"/api/v1/candidates/{m.cand(old(0))['id']}/approve")
    assert r.status_code == 409 and r.json()["error"]["details"]["status"] == "waiting", r.text
    m.change(old(1), seeding_time=timedelta(days=20))
    rh.scan()
    assert m.approve(old(1))["apply_run_id"] is not None
    rh.wait()
    assert m.calls == [("remove", old(1), True)]


# --------------------------------------------------------------------------------------------- what refuses it


def test_refused_in_report_mode_in_automatic_mode_and_without_the_check(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, mode="report")
    assert "Report only never removes" in m.cand(old(0))["approval"]["message"]
    m.approve(old(0), 409)
    rh.set_mode("auto")
    assert "Automatic mode removes it by itself" in m.cand(old(0))["approval"]["message"]
    m.approve(old(0), 409)
    rh.set_mode("manual")
    rh.patch("/api/v1/settings", {"daily_check_enabled": False})
    info = m.cand(old(0))["approval"]
    assert info["can_approve_in_advance"] is False and "Turn on the daily check" in info["message"]
    m.approve(old(0), 409)


def test_without_a_tracker(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.change(old(0), trackers=())
    rh.scan()
    info = m.cand(old(0))["approval"]
    assert not info["can_approve_in_advance"] and not info["can_force"] and "remove it by hand" in info["message"]
    m.approve(old(0), 409)


# --------------------------------------------------------------------------------------------- V4: when it ends


def _library_uses_it_again(m: Movies) -> None:
    ref = m.ref(0)
    m.events += [m.ev(900, c.HistoryEventType.IMPORTED, m.now, ref, old(0), imported_file_id=3000, imported_path="/x")]
    m.library[ref] = c.LibraryItem(ref, "Movie 0", c.MediaFile(3000, "/x", 9, m.now))
    m.publish()


def _excluded_by_label(m: Movies) -> None:
    assert m.h.post("/api/v1/exclusions", {"kind": "label", "value": "keepme"}).status_code == 201
    m.change(old(0), category="keepme")


def _more_videos(m: Movies) -> None:
    t = m.client.torrents[old(0)]
    m.change(old(0), files=(*t.files, "Movie.0.old/bonus.mkv"), file_sizes=(*t.file_sizes, 5_000_000), size_bytes=9)


def _more_destructive(m: Movies) -> None:
    rule = m.h.client.get("/api/v1/rules").json()[0]
    m.h.patch(f"/api/v1/rules/{rule['id']}", {"action": "remove_with_data"})


@pytest.mark.parametrize(
    ("cause", "change"),
    [
        ("no_longer_candidate", _library_uses_it_again),
        ("kept", _excluded_by_label),
        ("more_unaccounted_files", _more_videos),
        ("more_destructive", _more_destructive),
    ],
)
def test_withdrawn(rh: Harness, cause: str, change: Callable[[Movies], None]) -> None:  # noqa: F811
    m = movies(rh)
    if cause == "more_destructive":
        rule = rh.client.get("/api/v1/rules").json()[0]
        assert rh.patch(f"/api/v1/rules/{rule['id']}", {"action": "remove_keep_data"}).status_code == 200
        rh.scan()
    m.approve(old(0))
    change(m)
    m.later(10)
    m.tick()
    assert m.calls == []
    entry = m.audit("approval_withdrawn")
    assert len(entry) == 1 and entry[0]["details"]["cause"] == cause, entry
    x = rh.client.get(f"/api/v1/candidates/{entry[0]['details'].get('candidate_id') or 1}").json()
    assert x["advance_approval"] is None and x["approval_revoked"]["cause"] == cause
    assert x["approval_revoked"]["in_advance"] and x["approval_revoked"]["message"].startswith("Your approval in adva")
    if cause in ("more_destructive", "more_unaccounted_files"):
        assert x["status"] == "pending_approval" and "again, because" in x["summary"], x["summary"]
    m.later(2)
    m.tick()
    assert m.calls == [] and len(m.audit("approval_withdrawn")) == 1


def test_withdrawn_when_it_left_and_came_back(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    gone = m.client.torrents.pop(old(0))
    for _ in range(4):
        m.later(0.5)
        rh.scan()
    m.client.torrents[old(0)] = dataclasses.replace(gone, seeding_time=timedelta(days=30))
    rh.scan()
    m.later(6)
    m.tick()
    assert m.calls == []
    assert [e["details"]["cause"] for e in m.audit("approval_withdrawn")] == ["returned"]


def test_a_later_date_does_not_end_it(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    first = m.approve(old(0))["candidate"]["advance_approval"]
    rule = rh.client.get("/api/v1/rules").json()[0]
    rh.patch(f"/api/v1/rules/{rule['id']}", {"min_seed_time_hours": 24 * 20})
    rh.scan()
    a = m.cand(old(0))["advance_approval"]
    assert a["ready_at_when_approved"] == first["ready_at"] and a["ready_at"] > first["ready_at"]
    assert a["expected_removal_at"] > first["expected_removal_at"]
    m.change(old(0), seeding_time=timedelta(0))  # the seeding clock started again
    m.later(9)
    m.tick()
    assert m.calls == [] and m.cand(old(0))["advance_approval"] and m.audit("approval_withdrawn") == []
    m.later(12)
    m.tick()
    assert m.calls == [("remove", old(0), True)]


def test_a_sharer_that_vanishes_only_delays_it_until_the_hold_is_over(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1, cross=1)
    assert m.approve(old(0))["candidate"]["advance_approval"]["delete_data"] is False
    gone = m.client.torrents.pop(xseed(0))
    m.later(0.1)
    rh.scan()
    x = m.cand(old(0))
    assert "vanished_sharer" in str(x["reasons"]) and x["advance_approval"] and x["delete_data"]
    m.client.torrents[xseed(0)] = gone  # back within the hold: as if nothing had happened
    rh.scan()
    assert m.cand(old(0))["advance_approval"] and not m.cand(old(0))["delete_data"]
    m.client.torrents.pop(xseed(0))
    m.later(0.1)
    rh.scan()
    m.later(10)
    m.tick()
    assert m.calls == [] and m.audit("approval_withdrawn")[0]["details"]["cause"] == "more_destructive"


def test_less_destructive_is_covered(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    rule = rh.client.get("/api/v1/rules").json()[0]
    rh.patch(f"/api/v1/rules/{rule['id']}", {"action": "remove_keep_data"})
    m.later(10)
    m.tick()
    assert m.calls == [("remove", old(0), False)]


# --------------------------------------------------------------------------------------------- unregistered


def unregistered(h: Harness, hosts: tuple[str, ...] = ("a.example.org",)) -> tuple[Movies, c.TorrentInfo]:
    m = movies(h, 0)
    company(h, m.cid, *hosts)
    r = h.patch(
        "/api/v1/settings", {"clean_unregistered": True, "unregistered_min_scans": 2, "unregistered_min_hours": 1}
    )
    assert r.status_code == 200
    t = tr(1, m.cid, hosts[0], UNREG)
    put(h, m.cid, t)
    h.scan()
    return m, t


def test_unregistered_in_advance_with_a_data_choice(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    x = m.cand(t.hash)
    assert x["status"] == "waiting" and [u["message"] for u in x["unmet"]] == [
        "reported for 0 of 1 hour",
        "reported in 1 of 2 scans",
    ]
    a = m.approve(t.hash, delete_data=True)["candidate"]["advance_approval"]
    assert a["delete_data"] is True and a["action"] == "remove_with_data"
    age(rh)
    m.later(1)
    m.tick()
    assert m.calls == [("remove", t.hash, True)]


def test_unregistered_a_silent_client_does_not_end_it(rh: Harness) -> None:  # noqa: F811
    """A restarted client shows no answers for a while: only the waiting time starts again."""
    m, t = unregistered(rh)
    m.approve(t.hash)
    says(rh, m.cid, t, "")
    m.later(0.1)
    rh.scan()
    x = m.cand(t.hash)
    assert x["status"] == "waiting" and x["advance_approval"] and "unregistered_not_confirmed" in str(x["reasons"])
    assert x["approval"]["can_force"] is False and m.audit("approval_withdrawn") == []
    assert "approved in advance" in x["summary"]
    says(rh, m.cid, t, UNREG)
    rh.scan()
    age(rh)
    m.later(1)
    m.tick()
    assert m.calls == [("remove", t.hash, False)]
    u = tr(2, m.cid, "a.example.org", UNREG)
    put(rh, m.cid, u)
    rh.scan()
    m.approve(u.hash)
    says(rh, m.cid, u, "")
    rh.scan()
    assert m.verb(u.hash, "cancel")["candidate"]["advance_approval"] is None
    rh.scan()
    assert m.cand(u.hash)["status"] == "not_superseded"


def test_unregistered_listed_again_ends_it(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    m.approve(t.hash)
    says(rh, m.cid, t, None)
    age(rh)
    m.later(1)
    m.tick()
    assert m.calls == [] and m.audit("approval_withdrawn")[0]["details"]["cause"] == "no_longer_candidate"


def test_unregistered_unhealthy_tracker_ends_it_and_refuses_a_new_one(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    m.approve(t.hash)
    for n in range(40):  # everything on that host fails to connect
        x = m.client.torrents[f"{9000 + n:040x}"]
        bad = c.TrackerStatus("a.example.org", c.TrackerState.ERROR, "Connection timed out")
        m.change(x.hash, tracker_status=(bad,))
    m.later(0.1)
    rh.scan()
    assert "unregistered_tracker_unhealthy" in str(m.cand(t.hash)["reasons"])
    assert m.audit("approval_withdrawn")[0]["details"]["cause"] == "tracker_unhealthy"
    assert "Its tracker has problems" in m.cand(t.hash)["approval"]["message"]
    m.approve(t.hash, 409)


def test_automatic_mode_removes_unregistered_ones_approved_in_advance(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    rh.set_mode("auto")
    m.approve(t.hash)
    age(rh)
    rh.scan()
    assert m.cand(t.hash)["status"] == "approved" and m.calls == []
    m.later(1)
    m.tick()
    assert m.calls == [("remove", t.hash, False)]


# --------------------------------------------------------------------------------------------- V5: taking it back


def test_cancel_single_and_bulk(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 3)
    ids = [m.cand(old(n))["id"] for n in range(3)]
    bulk = {"verb": "approve", "ids": ids, "in_advance": True}
    seen = rh.post("/api/v1/candidates/bulk", {**bulk, "preview": True}).json()
    assert seen["approve_totals"]["in_advance"]["count"] == 3 and m.cand(old(0))["advance_approval"] is None
    assert seen["approve_totals"]["with_data"]["count"] == 3
    r = rh.post("/api/v1/candidates/bulk", {"verb": "approve", "ids": ids}).json()
    assert r["updated"] == [] and len(r["errors"]) == 3
    done = rh.post("/api/v1/candidates/bulk", bulk).json()
    assert done["updated"] == ids and done["apply_run_id"] is None
    assert len(rh.candidates(advance="true")) == 3 and rh.candidates(advance="false") == []
    x = m.verb(old(0), "cancel")["candidate"]
    assert x["status"] == "waiting" and x["advance_approval"] is None and x["decided_by"] is None
    m.verb(old(0), "cancel", 409)
    r = rh.post("/api/v1/candidates/bulk", {"verb": "cancel", "ids": ids[1:]})
    assert r.json()["updated"] == ids[1:], r.text
    m.later(10)
    assert m.tick() == 0 and m.calls == []


@pytest.mark.parametrize(
    ("verb", "status"), [("cancel", "pending_approval"), ("skip", "skipped"), ("exclude", "excluded")]
)
def test_ready_ones_taken_back(rh: Harness, verb: str, status: str) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    m.later(9)
    rh.scan()
    x = m.verb(old(0), verb)["candidate"]
    assert (x["status"], x["advance_approval"]) == (status, None) and "awaits_daily_check" not in str(x["reasons"])
    m.later(1)
    m.tick()
    assert m.calls == []


def test_mode_changes(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2)
    m.approve(old(0))
    m.later(9)
    rh.scan()
    m.approve(old(0))  # ready: an ordinary approval, carried out
    rh.wait()
    assert m.calls == [("remove", old(0), True)]
    m.change(old(1), seeding_time=timedelta(days=1))
    rh.scan()
    m.approve(old(1))
    rh.set_mode("report")
    x = m.cand(old(1))
    assert x["advance_approval"] is None and x["decided_by"] is None and x["status"] == "waiting"
    assert "1 approval(s) in advance ended" in m.audit("approval_withdrawn")[0]["message"]
    rh.set_mode("manual")
    assert m.cand(old(1))["advance_approval"] is None  # not back by itself
    m.later(20)
    m.tick()
    assert len(m.calls) == 1


@pytest.mark.parametrize("listing_no", [1, 2])  # while the sources are read, and in the last listing before it acts
def test_taken_back_while_the_check_scans(
    rh: Harness,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    listing_no: int,
) -> None:
    m = movies(rh)
    m.approve(old(0))
    m.later(10)
    real, seen = type(m.client).list_torrents, []

    def listing(self):  # noqa: ANN001, ANN202
        seen.append(1)
        if len(seen) == listing_no:
            with rh.client.app.state.sessionmaker() as db:
                row = db.query(models.Candidate).filter(models.Candidate.hash == old(0)).one()
                row.advance_approval = None
                db.commit()
        return real(self)

    monkeypatch.setattr(type(m.client), "list_torrents", listing)
    m.tick()
    assert len(seen) >= listing_no and m.calls == [] and m.cand(old(0))["status"] == "pending_approval"


# --------------------------------------------------------------------------------------------- groups


def test_a_group_goes_only_when_every_member_is_approved(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1, cross=1)
    rh.patch("/api/v1/settings", {"clean_cross_seeds": True})
    rh.scan()
    x = m.approve(old(0))["candidate"]
    assert [w["hash"] for w in x["advance_approval"]["waits_for"]] == [xseed(0)]
    assert x["advance_approval"]["expected_removal_at"] is None and "still" not in x["summary"]
    assert "1 torrent sharing its data needs your approval" in x["summary"]
    m.later(10)
    m.tick()
    assert m.calls == [] and m.cand(old(0))["status"] == "approved"
    rh.set_mode("manual")
    m.verb(xseed(0), "approve")  # an ordinary approval of the other: the group still belongs to the daily check
    assert m.calls == []
    assert m.cand(old(0))["advance_approval"]["waits_for"] == []
    m.later(1)
    m.tick()
    assert sorted(m.calls) == sorted([("remove", xseed(0), False), ("remove", old(0), True)]) or {
        x[1] for x in m.calls
    } == {old(0), xseed(0)}


# --------------------------------------------------------------------------------------------- the clock


def test_missed_days_run_once(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    m.later(5)  # the app was off for five days
    assert m.tick() == 1
    assert m.tick() == 1
    m.later(1)
    assert m.tick() == 2


def test_not_in_the_first_minute_after_a_start(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.scheduler import daily_tick

    m = movies(rh)
    m.approve(old(0))
    m.later(1)
    daily_tick(m.runs, m.now)
    rh.wait()
    assert m.checks() == 0
    m.now += timedelta(seconds=61)
    assert m.tick() == 1


def test_an_unreadable_source_is_tried_three_times(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    m.later(10)
    rh.world.arr_fail[m.iid] = ServiceUnreachableError("tv")
    assert m.tick() == 1
    assert "could not be read" in m.audit("daily_check")[0]["message"] and m.calls == []
    assert m.cand(old(0))["advance_approval"] is not None
    assert m.tick() == 1
    m.now += timedelta(minutes=31)
    assert m.tick() == 2
    m.now += timedelta(minutes=31)
    assert m.tick() == 3
    m.now += timedelta(minutes=31)
    assert m.tick() == 3
    rh.world.arr_fail.clear()
    m.later(1)
    assert m.tick() == 4 and m.calls == [("remove", old(0), True)]


def test_the_limit_takes_the_rest_on_the_next_day_and_says_so(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 5)
    rh.patch("/api/v1/settings", {"max_actions_per_run": 2})
    for n in range(5):
        m.approve(old(n))
    m.at_clock(12)
    m.tick()
    m.later(9, seed=True)
    m.tick()  # the first two
    rh.scan()
    assert [x[1] for x in m.calls] == [old(0), old(1)]
    d = rh.client.get("/api/v1/dashboard").json()["daily_check"]
    assert (d["approved_waiting"], d["approved_ready"], d["due_next"], d["runs_next"]) == (0, 3, 3, 2)
    assert "removes 2 of 3 due" in d["message"] and "Rules > Global safety" in d["message"]
    days = [m.cand(old(n))["advance_approval"]["expected_removal_at"][:10] for n in (2, 3, 4)]
    assert days[0] == days[1] < days[2] == d["last_removal_at"][:10]
    assert m.tick() == m.checks() and len(m.calls) == 2  # not again in the same night
    m.later(1)
    m.tick()
    assert len(m.calls) == 4
    m.later(1)
    m.tick()
    assert [x[1] for x in m.calls] == [old(n) for n in range(5)]


def test_another_time_counts_from_now_on(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    m.at_clock(12)
    m.tick()
    m.now += timedelta(hours=8)  # 20:00
    n = m.checks()
    assert rh.patch("/api/v1/settings", {"daily_check_time": "19:00"}).status_code == 200
    assert m.tick() == n  # not for 19:00 today
    m.now += timedelta(days=1)
    assert m.tick() == n + 1
    assert rh.patch("/api/v1/settings", {"daily_check_time": "24:00"}).status_code == 422


def test_a_later_time_on_the_same_day_is_a_second_check_with_its_own_limit(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 3)
    rh.patch("/api/v1/settings", {"max_actions_per_run": 1})
    for n in range(3):
        m.approve(old(n))
    m.later(9)
    m.at_clock(4, 1)
    m.tick()
    first = m.checks()
    assert len(m.calls) == 1 and m.tick() == first
    assert rh.patch("/api/v1/settings", {"daily_check_time": "22:00"}).status_code == 200
    assert m.tick() == first  # not before the new time
    m.at_clock(22, 1)
    assert m.tick() == first + 1 and len(m.calls) == 2
    assert m.tick() == first + 1


def test_bulk_merges_an_id_named_twice(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    i = m.cand(old(0))["id"]
    for verb in ("approve", "cancel"):
        body = {"verb": verb, "ids": [i, i], "in_advance": verb == "approve"}
        r = rh.post("/api/v1/candidates/bulk", body).json()
        assert r["updated"] == [i] and r["errors"] == []


def test_off_runs_nothing(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    rh.patch("/api/v1/settings", {"daily_check_enabled": False})
    m.later(10)
    assert m.tick() == 0 and m.calls == []
    x = m.cand(old(0))
    assert x["advance_approval"]["expected_removal_at"] is None
    d = rh.client.get("/api/v1/dashboard").json()["daily_check"]
    assert d["next_at"] is None and "the daily check is off" in d["message"]


def test_daylight_saving_time() -> None:
    tz = ZoneInfo("Europe/Zurich")
    # 28 March 2027: 02:00 -> 03:00. 02:30 does not exist and becomes 03:30
    assert daily.due_on(datetime(2027, 3, 28).date(), "02:30", tz).astimezone(tz).strftime("%H:%M") == "03:30"
    # 31 October 2027: 03:00 -> 02:00. 02:30 exists twice; the first one counts
    assert daily.due_on(datetime(2027, 10, 31).date(), "02:30", tz) == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)
    for at in ("02:30", "02:00", "03:00", "04:00", "00:00", "23:59"):
        for start in (datetime(2027, 3, 26, tzinfo=UTC), datetime(2027, 10, 29, tzinfo=UTC)):
            now, handled, days = start, daily.latest_due(start, at, tz), []
            while now < start + timedelta(days=5):  # a poll every 5 minutes, as the scheduler does
                now += timedelta(minutes=5)
                due = daily.latest_due(now, at, tz)
                if due > handled:
                    handled = due
                    days.append(due.astimezone(tz).date())
            assert len(days) >= 4 and len(days) == len(set(days)) and (days[-1] - days[0]).days == len(days) - 1, (
                at,
                days,
            )
            assert daily.next_due(now, at, tz) > now >= daily.latest_due(now, at, tz)


def test_unknown_time_zone_is_utc(monkeypatch: pytest.MonkeyPatch, rh: Harness) -> None:  # noqa: F811
    monkeypatch.setenv("TZ", "Nowhere/Land")
    assert daily.timezone_name() == "UTC"
    monkeypatch.setenv("TZ", "America/New_York")
    assert rh.client.get("/api/v1/system/status").json()["timezone"] == "America/New_York"


def test_new_files_never_touched(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 3)
    for n in range(3):
        m.approve(old(n))
    m.later(20)
    m.tick()
    assert {x[1] for x in m.calls} == {old(0), old(1), old(2)} and new(0) in m.client.torrents
