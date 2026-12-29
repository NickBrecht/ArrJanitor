"""SPEC 6.8: forced removal through the API, with the real engine. Everything is invented."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta

import pytest

from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import IntegrationError, ServiceUnreachableError
from arrjanitor.db import models

from .conftest import Harness
from .movies import Movies, old, xseed
from .test_advance import _excluded_by_label, _library_uses_it_again, _more_videos, movies, unregistered
from .test_real_engine import rh  # noqa: F401 - fixture
from .test_unregistered import age, put, says, tr


def preview(m: Movies, *hashes: str, expect: int = 200, **kw) -> dict:  # noqa: ANN003
    items = [{"id": m.cand(h)["id"], **kw} for h in hashes]
    r = m.h.post("/api/v1/candidates/force/preview", {"items": items})
    assert r.status_code == expect, r.text
    return r.json()


def confirm(m: Movies, token: str, expect: int = 202) -> dict:
    r = m.h.post("/api/v1/candidates/force", {"token": token})
    assert r.status_code == expect, r.text
    if expect != 202:
        return r.json()["error"]
    m.h.wait()
    return m.h.client.get(f"/api/v1/candidates/force/{r.json()['id']}").json()


# --------------------------------------------------------------------------------------------- the happy path


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_preview_confirm_done(rh: Harness, mode: str) -> None:  # noqa: F811
    m = movies(rh, 2, mode=mode)
    p = preview(m, old(0))
    (x,) = p["items"]
    assert [u["message"] for u in x["overrides"]] == ["seeded 5.7 of 14 days", "ratio 0.95 of 1"]
    assert (x["tracker_host"], x["delete_data"], x["hit_and_run"]) == ("tracker.example.org", True, True)
    assert x["data_message"] == "Its files are deleted from the disk." and x["blockers"] == []
    assert p["with_data"] == {"count": 1, "bytes": x["size_bytes"]} and p["torrent_only"]["count"] == 0
    assert "hit and run" in p["warnings"][0] and "cannot be undone" in p["warnings"][1]
    assert p["refused"] is None and p["evaluated_at"] and m.calls == [] and m.cand(old(0))["status"] == "waiting"

    out = confirm(m, p["token"])
    assert out["status"] == "done" and out["message"] == "1 of 1 torrent(s) removed.", out
    assert out["requested_by"] == "user:admin" and out["results"][0]["result"] == "ok"
    assert m.calls == [("remove", old(0), True)] and m.cand(old(0))["status"] == "done"
    entry = m.audit("force")[0]
    assert entry["actor"] == "user:admin" and entry["details"]["items"][0]["numbers"][0] == "seeded 5.7 of 14 days"
    forced = m.audit("action")[0]["details"]["forced"]
    assert forced["by"] == "user:admin" and forced["overridden"] == ["seed_time_not_met", "ratio_not_met"]
    assert "used already" in confirm(m, p["token"], 409)["message"]
    assert len(m.calls) == 1


def test_acts_on_nothing_else_and_does_not_postpone_the_scan(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.scheduler import compute_next_run

    m = movies(rh, 3, mode="auto")
    m.change(old(1), seeding_time=timedelta(days=20))  # automatic mode would remove this one in an ordinary run
    app = rh.client.app
    with app.state.sessionmaker() as db:
        before = compute_next_run(db, m.start)
    m.now += timedelta(minutes=5)
    assert confirm(m, preview(m, old(0))["token"])["status"] == "done"
    assert m.calls == [("remove", old(0), True)]
    with app.state.sessionmaker() as db:
        assert compute_next_run(db, m.start) == before


def test_ready_and_approved_ones_can_be_forced_too_and_an_advance_approval_ends(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.approve(old(0))
    assert confirm(m, preview(m, old(0))["token"])["status"] == "done"
    assert m.cand(old(0))["advance_approval"] is None
    m.later(20)
    assert m.tick() == 0 and len(m.calls) == 1


def test_keeping_the_data(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0), delete_data=False)
    assert p["with_data"]["count"] == 0 and p["items"][0]["data_message"] == "Its files stay, as you chose."
    assert p["items"][0]["bytes_freed"] == 0 and len(p["warnings"]) == 1
    confirm(m, p["token"])
    assert m.calls == [("remove", old(0), False)]


def test_the_limit_per_run_does_not_apply_but_fifty_is_the_most(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 51)
    rh.patch("/api/v1/settings", {"max_actions_per_run": 2})
    p = preview(m, *(old(n) for n in range(51)))
    assert p["token"] is None and "51 torrents; at most 50" in p["refused"]
    p = preview(m, *(old(n) for n in range(12)))
    assert confirm(m, p["token"])["message"] == "12 of 12 torrent(s) removed." and len(m.calls) == 12


# --------------------------------------------------------------------------------------------- what refuses it


def test_report_mode(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, mode="report")
    p = preview(m, old(0))
    assert p["token"] is None and p["refused"].startswith("Report only never removes")
    assert m.cand(old(0))["approval"]["can_force"] is False
    rh.set_mode("manual")
    token = preview(m, old(0))["token"]
    rh.set_mode("report")
    assert "Report only" in confirm(m, token, 409)["message"] and m.calls == []


def test_unknown_expired_and_missing(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    assert rh.post("/api/v1/candidates/force/preview", {"items": [{"id": 999}]}).status_code == 404
    assert "not known" in confirm(m, "x" * 32, 409)["message"]
    p = preview(m, old(0))
    assert rh.client.get("/api/v1/candidates/force/1").status_code == 404  # only a preview so far
    m.now += timedelta(minutes=11)
    assert "expired" in confirm(m, p["token"], 409)["message"] and m.calls == []
    assert rh.post("/api/v1/candidates/force/preview", {"items": []}).status_code == 422
    twice = {"items": [{"id": 1, "delete_data": False}, {"id": 1}]}
    assert rh.post("/api/v1/candidates/force/preview", twice).status_code == 422


def _skipped(m: Movies) -> None:
    m.verb(old(0), "skip")


def _excluded(m: Movies) -> None:
    m.verb(old(0), "exclude")


def _no_tracker(m: Movies) -> None:
    m.change(old(0), trackers=())


def _pause_rule(m: Movies) -> None:
    rule = m.h.client.get("/api/v1/rules").json()[0]
    assert m.h.patch(f"/api/v1/rules/{rule['id']}", {"action": "pause"}).status_code == 200


def _in_the_queue(m: Movies) -> None:
    m.h.world.arr_queue[m.iid] = [old(0)]


BLOCKERS = [_skipped, _excluded, _no_tracker, _excluded_by_label, _library_uses_it_again, _pause_rule, _in_the_queue]


@pytest.mark.parametrize("change", BLOCKERS)
def test_never_overridden(rh: Harness, change: Callable[[Movies], None]) -> None:  # noqa: F811
    """Shown in the preview after a scan, and found by the fresh scan when the preview was older."""
    m = movies(rh, 2)
    cid = m.cand(old(0))["id"]
    old_token = preview(m, old(0), old(1))["token"]
    change(m)
    r = m.h.post("/api/v1/candidates/force", {"token": old_token})
    if r.status_code == 202:
        rh.wait()
        out = rh.client.get(f"/api/v1/candidates/force/{r.json()['id']}").json()
        assert out["status"] == "refused" and out["message"].startswith("Nothing was removed."), out
        assert out["preview"]["token"] is None and out["preview"]["refused"]
        assert m.audit("force")[0]["result"] == "failed"
    else:
        assert r.status_code == 409 and r.json()["error"]["details"]["preview"]["token"] is None, r.text
    rh.scan()
    p = rh.post("/api/v1/candidates/force/preview", {"items": [{"id": cid}]}).json()
    assert p["token"] is None and p["items"][0]["blockers"] and "cannot be forced" in p["refused"], p
    assert m.calls == []


def _seeds_less(m: Movies) -> None:
    m.change(old(0), seeding_time=timedelta(days=1))


def _bigger(m: Movies) -> None:
    m.change(old(0), size_bytes=50_000_000)


def _another_sharer(m: Movies) -> None:
    put(m.h, m.cid, m.torrent(xseed(0), 0, 5.7, 0.95))
    m.h.patch("/api/v1/settings", {"clean_cross_seeds": True})


def _another_rule(m: Movies) -> None:
    body = {"name": "Strict", "tracker_patterns": ["tracker.example.org"], "min_seed_time_hours": 900, "priority": 1}
    assert m.h.post("/api/v1/rules", body).status_code == 201


@pytest.mark.parametrize("change", [_seeds_less, _bigger, _more_videos, _another_rule])
def test_worse_in_the_fresh_scan_is_refused_and_a_new_preview_works(
    rh: Harness,  # noqa: F811
    change: Callable[[Movies], None],
) -> None:
    m = movies(rh, 2)
    p = preview(m, old(0), old(1))
    change(m)
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and "Movie.0.old: " in out["message"], out
    assert m.calls == [] and m.cand(old(1))["status"] == "waiting"  # nothing at all, also not the other one
    again = out["preview"]
    assert again["token"] and again["token"] != p["token"] and len(again["items"]) == 2
    assert confirm(m, again["token"])["status"] == "done" and len(m.calls) == 2


def test_worse_already_in_a_later_scan_answers_at_once(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0))
    _seeds_less(m)
    rh.scan()
    err = confirm(m, p["token"], 409)
    assert "the situation has changed" in err["message"] and "further from meeting its rule" in err["message"]
    new = err["details"]["preview"]
    assert new["items"][0]["overrides"][0]["message"] == "seeded 1 of 14 days"
    assert confirm(m, new["token"])["status"] == "done"


def test_better_is_fine(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0))
    m.change(old(0), seeding_time=timedelta(days=30))
    assert confirm(m, p["token"])["status"] == "done"


def test_a_sharer_that_was_not_shown_keeps_the_data(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0))
    assert p["items"][0]["delete_data"]
    put(rh, m.cid, m.torrent(xseed(0), 0, 5.7, 0.95))
    out = confirm(m, p["token"])
    assert out["status"] == "done" and m.calls == [("remove", old(0), False)]


def test_only_the_hash_of_a_token_is_stored(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from arrjanitor.services import force

    m = movies(rh)
    p = preview(m, old(0))
    number, _, secret = p["token"].partition(".")
    with rh.client.app.state.sessionmaker() as db:
        row = db.query(models.ForceRequest).one()
        stored = [str(getattr(row, col.name)) for col in models.ForceRequest.__table__.columns]
        assert not any(secret in x for x in stored) and len(row.token_hash) == 64
        for wrong in (f"{number}.{'0' * 64}", secret, f"99.{secret}", row.token_hash, f"{number}.", f"-1.{secret}"):
            assert force.find(db, wrong) is None
    monkeypatch.setattr(force, "_KEY", b"another process")  # after a restart: still confirmable, never shown again
    with rh.client.app.state.sessionmaker() as db:
        assert force.token(db.query(models.ForceRequest).one()) is None
    assert confirm(m, p["token"])["status"] == "done"


def test_a_refused_preview_after_a_restart_asks_for_a_new_one(
    rh: Harness,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from arrjanitor.services import force

    m = movies(rh)
    p = preview(m, old(0))
    _seeds_less(m)
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and out["preview"]["token"]
    monkeypatch.setattr(force, "_KEY", b"another process")
    again = rh.client.get(f"/api/v1/candidates/force/{out['id']}").json()["preview"]
    assert again["token"] is None and "ask for a new one" in again["refused"]


def test_a_new_hit_and_run_warning_is_worse(rh: Harness) -> None:  # noqa: F811
    """The rule was met when the owner looked; now it is not."""
    m = movies(rh)
    rule = rh.client.get("/api/v1/rules").json()[0]
    rh.patch(f"/api/v1/rules/{rule['id']}", {"grace_hours": 24 * 90})
    m.change(old(0), seeding_time=timedelta(days=20))
    rh.scan()
    p = preview(m, old(0))
    assert p["items"][0]["hit_and_run"] is False and [u["code"] for u in p["items"][0]["overrides"]] == [
        "grace_not_elapsed"
    ]
    _seeds_less(m)
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and "hit and run" in out["message"] and m.calls == []
    assert out["preview"]["items"][0]["hit_and_run"] is True


@pytest.mark.parametrize("seeded", [1, 30])
def test_the_warning_for_unregistered_ones_ends_only_with_a_complete_wait(rh: Harness, seeded: int) -> None:  # noqa: F811
    m, t = unregistered(rh)
    m.change(t.hash, seeding_time=timedelta(days=seeded), ratio=0.1)
    rh.scan()
    risky = seeded < 14
    p = preview(m, t.hash)
    assert p["items"][0]["hit_and_run"] is risky and any("hit and run" in w for w in p["warnings"]) is risky
    age(rh)
    rh.scan()
    x = m.cand(t.hash)
    assert x["status"] == "pending_approval"
    assert preview(m, t.hash)["items"][0]["hit_and_run"] is False


def test_a_failed_source_removes_nothing(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0))
    rh.world.arr_fail[m.iid] = ServiceUnreachableError("tv")
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and "could not be read" in out["message"] and m.calls == []


@pytest.mark.parametrize("listing_no", [1, 2])  # while the sources are read, and in the last listing before it acts
def test_skipped_while_the_scan_runs(
    rh: Harness,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    listing_no: int,
) -> None:
    m = movies(rh, 2)
    p = preview(m, old(0), old(1))
    cid = m.cand(old(0))["id"]
    real, seen, count = type(m.client).list_torrents, [], []

    def listing(self):  # noqa: ANN001, ANN202
        count.append(1)
        if len(count) == listing_no:
            seen.append(rh.post(f"/api/v1/candidates/{cid}/skip").status_code)
        return real(self)

    monkeypatch.setattr(type(m.client), "list_torrents", listing)
    out = confirm(m, p["token"])
    assert seen == [200] and out["status"] == "refused" and m.calls == [], out
    assert m.cand(old(0))["status"] == "skipped"


def test_waits_for_the_current_run(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0))
    real, go = type(m.client).list_torrents, threading.Event()

    def slow(self):  # noqa: ANN001, ANN202
        assert go.wait(20)
        return real(self)

    monkeypatch.setattr(type(m.client), "list_torrents", slow)
    assert rh.post("/api/v1/runs", {"dry_run": False}).status_code == 202
    r = rh.post("/api/v1/candidates/force", {"token": p["token"]})
    assert r.status_code == 202 and r.json()["status"] == "queued" and r.json()["run_id"] is None, r.text
    go.set()
    for _ in range(3):
        rh.wait()
    out = rh.client.get(f"/api/v1/candidates/force/{r.json()['id']}").json()
    assert out["status"] == "done" and m.calls == [("remove", old(0), True)]


def test_a_restart_never_repeats_it(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    p = preview(m, old(0))
    with rh.client.app.state.sessionmaker() as db:
        db.query(models.ForceRequest).one().status = "queued"
        db.commit()
    m.runs.recover()
    out = rh.client.get("/api/v1/candidates/force/1").json()
    assert out["status"] == "failed" and "restarted" in out["message"]
    assert "used already" in confirm(m, p["token"], 409)["message"] and m.calls == []


def test_it_failed_in_the_client(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2)
    p = preview(m, old(0), old(1))
    m.client.fail_on = {old(0): IntegrationError("refused", service="deluge")}
    out = confirm(m, p["token"])
    assert out["status"] == "done" and out["message"] == "1 of 2 torrent(s) removed. 1 failed; see the results.", out
    assert {r["result"] for r in out["results"]} == {"ok", "failed"} and m.cand(old(0))["status"] == "failed"


# --------------------------------------------------------------------------------------------- groups


def test_one_member_of_a_group_or_all_of_them(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2, cross=1)
    rh.patch("/api/v1/settings", {"clean_cross_seeds": True})
    rh.scan()
    one = preview(m, old(0))
    (x,) = one["items"]
    assert not x["delete_data"] and [k["hash"] for k in x["not_included"]] == [xseed(0)]
    assert "other torrents share them" in x["data_message"] and "so that data is kept" in one["warnings"][-1]
    both = preview(m, old(0), whole_group=True)
    assert {(k["hash"], k["requested"], k["delete_data"]) for k in both["items"]} == {
        (old(0), True, True),
        (xseed(0), False, True),
    }
    assert len({k["group"] for k in both["items"]}) == 1 and both["items"][0]["group"]
    assert "1 torrent(s) that share the data are removed too." in both["warnings"]
    assert confirm(m, one["token"])["status"] == "done"
    assert m.calls == [("remove", old(0), False)]
    err = confirm(m, both["token"], 409)
    assert "changed" in err["message"] and len(m.calls) == 1


def test_the_whole_group_with_its_data(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1, cross=1)
    rh.patch("/api/v1/settings", {"clean_cross_seeds": True})
    rh.scan()
    assert confirm(m, preview(m, old(0), whole_group=True)["token"])["status"] == "done"
    assert {h for _, h, _ in m.calls} == {old(0), xseed(0)} and [d for *_, d in m.calls].count(True) >= 1


def test_a_skipped_member_blocks_the_whole_group(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1, cross=1)
    rh.patch("/api/v1/settings", {"clean_cross_seeds": True})
    rh.scan()
    m.verb(xseed(0), "skip")
    p = preview(m, old(0), whole_group=True)
    assert p["token"] is None and "You skipped it" in p["refused"]
    assert preview(m, old(0))["token"]


# --------------------------------------------------------------------------------------------- unregistered


def test_unregistered_before_the_wait_is_over(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    p = preview(m, t.hash)
    x = p["items"][0]
    assert [u["code"] for u in x["overrides"]] == ["unregistered_not_persistent"] * 2
    assert not x["hit_and_run"] and not x["delete_data"] and p["warnings"] == []
    p = preview(m, t.hash, delete_data=True)
    assert p["items"][0]["delete_data"] and p["with_data"]["count"] == 1
    assert confirm(m, p["token"])["status"] == "done" and m.calls == [("remove", t.hash, True)]


def test_deleting_kept_data_only_for_one_at_a_time_and_never_for_superseded(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    u = tr(2, m.cid, "a.example.org", "Unregistered torrent")
    put(rh, m.cid, u)
    rh.scan()
    err = preview(m, t.hash, u.hash, delete_data=True, expect=409)["error"]
    assert "one torrent at a time" in err["message"]


def test_unregistered_listed_again_is_refused(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    p = preview(m, t.hash)
    says(rh, m.cid, t, None)
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and "not a candidate any more" in out["message"] and m.calls == []


def test_unhealthy_tracker_cannot_be_forced(rh: Harness) -> None:  # noqa: F811
    m, t = unregistered(rh)
    p = preview(m, t.hash)
    bad = c.TrackerStatus("a.example.org", c.TrackerState.ERROR, "Connection timed out")
    for n in range(40):
        m.change(f"{9000 + n:040x}", tracker_status=(bad,))
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and m.calls == [], out
    p = preview(m, t.hash)
    assert p["token"] is None and "tracker" in p["refused"]


def test_nothing_forced_without_a_request(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 2)
    preview(m, old(0))
    for _ in range(3):
        rh.scan()
        m.tick()
    assert m.calls == []
