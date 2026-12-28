"""SPEC 4.6, 6.4c, 6.6 and 7: which lists are trusted, what vanished torrents protect, reappearance, confirmation."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor.api.schemas import ClientListHoldReason as Why
from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError
from arrjanitor.db import models
from arrjanitor.services import client_lists
from arrjanitor.services.client_lists import ListNotTrustedError, judge

from .conftest import Harness
from .fakes import torrent
from .test_real_engine import NEW_HASH, OLD_HASH, ev, rh  # noqa: F401 - fixture

NOW = datetime.now(UTC)


def hs(*ns: int) -> frozenset[str]:
    return frozenset(f"{n:040x}" for n in ns)


@pytest.mark.parametrize(
    ("known", "listed", "accepted", "outcome"),
    [
        (0, 0, None, "ok"),  # first contact
        (0, 5, None, "ok"),
        (1, 0, None, Why.EMPTY),
        (5, 3, None, "ok"),  # a small client may lose 2 of 5
        (10, 1, None, "ok"),
        (11, 1, None, Why.DROPPED),
        (100, 91, None, "ok"),
        (100, 90, None, Why.DROPPED),
        (3600, 3241, None, "ok"),
        (3600, 3240, None, Why.DROPPED),
        (3600, 0, None, Why.EMPTY),
        (3600, 100, 100, "accepted"),
        (3600, 92, 100, "accepted"),
        (3600, 90, 100, Why.DROPPED),
        (3600, 0, 100, Why.EMPTY),
        (3600, 0, 0, "accepted"),
        (3600, 3600, 100, "ok"),  # recovered: the acceptance is not needed
    ],
)
def test_judge(known: int, listed: int, accepted: int | None, outcome: object) -> None:
    k, li = hs(*range(1, known + 1)), hs(*range(1, listed + 1))
    if isinstance(outcome, Why):
        with pytest.raises(ListNotTrustedError) as e:
            judge(k, li, accepted)
        assert e.value.reason is outcome and (e.value.known, e.value.listed) == (known, listed)
    else:
        assert judge(k, li, accepted).accepted is (outcome == "accepted")


def test_judge_compares_hashes_not_counts() -> None:
    with pytest.raises(ListNotTrustedError):
        judge(hs(*range(1, 51)), hs(*range(26, 76)))  # still 50, but 25 are other torrents
    with pytest.raises(ListNotTrustedError):
        judge(hs(1, 2, 3), hs(4, 5, 6))  # none of 3 known ones
    assert not judge(hs(1, 2), hs(3)).accepted


def db_of(h: Harness):  # noqa: ANN201
    return h.client.app.state.sessionmaker()


def fill(h: Harness, cid: int, n: int) -> None:
    h.world.clients[cid].torrents = {f"{i:040x}": torrent(f"{i:040x}", client_id=cid) for i in range(1, n + 1)}


def client_json(h: Harness, cid: int) -> dict:
    return h.client.get(f"/api/v1/download-clients/{cid}").json()


def test_hold_accept_and_recover(h: Harness) -> None:
    _, cid = h.add_sources()
    h.scan()
    fill(h, cid, 40)
    h.engine.decisions = {f"{1:040x}": c.DecisionStatus.ELIGIBLE}
    assert h.scan()["status"] == "succeeded"
    before = h.candidates()
    h.set_mode("auto")
    fill(h, cid, 12)
    for _ in range(2):
        run = h.scan()
        assert run["status"] == "partial" and run["failures"][0]["code"] == "list_dropped"
    assert [x["status"] for x in h.candidates()] == [before[0]["status"]] and h.world.clients[cid].calls == []
    assert h.client.get("/api/v1/torrents").json()["total"] == 40  # rows untouched
    hold = client_json(h, cid)["list_hold"]
    assert (hold["known"], hold["listed"], hold["missing"], hold["can_accept"]) == (40, 12, 28, True)
    assert h.client.get("/api/v1/dashboard").json()["client_list_holds"][0]["client_id"] == cid
    audits = h.client.get("/api/v1/audit", params={"event": "client_list_held"}).json()
    assert audits["total"] == 1  # once, not once per run
    url = f"/api/v1/download-clients/{cid}/accept-list"
    assert h.post(url, {"listed": 11}).status_code == 409
    r = h.post(url, {"listed": 12})
    assert r.status_code == 200 and r.json()["list_hold"]["accepted"] is True
    assert h.client.get("/api/v1/audit", params={"event": "client_list_accepted"}).json()["total"] == 1
    run = h.scan()
    assert run["status"] == "succeeded" and run["stats"]["actions_ok"] == 1
    assert client_json(h, cid)["list_hold"] is None
    with db_of(h) as db:  # the owner said they are gone: nothing is held back for a day
        assert db.query(models.VanishedTorrent).count() == 0
    assert h.post(url, {"listed": 12}).status_code == 409


def test_unstable_list_is_not_acted_on_and_cannot_be_accepted(h: Harness) -> None:
    _, cid = h.add_sources()
    h.scan()
    fill(h, cid, 5)
    h.engine.decisions = {f"{1:040x}": c.DecisionStatus.ELIGIBLE}
    h.set_mode("auto")
    fc, n = h.world.clients[cid], [5]
    real = fc.list_torrents

    def growing() -> list[c.TorrentInfo]:
        n[0] += 1
        fill(h, cid, n[0])
        return real()

    fc.list_torrents = growing
    run = h.scan()
    assert run["status"] == "partial" and run["failures"][0]["code"] == "list_unstable" and fc.calls == []
    hold = client_json(h, cid)["list_hold"]
    assert hold["reason"] == "list_unstable" and hold["can_accept"] is False
    assert h.post(f"/api/v1/download-clients/{cid}/accept-list", {"listed": hold["listed"]}).status_code == 409
    fc.list_torrents = real
    assert h.scan()["stats"]["actions_ok"] == 1 and client_json(h, cid)["list_hold"] is None


def test_waits_between_lists_only_when_something_is_done(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_lists, "SETTLE_S", 5.0)
    monkeypatch.setattr(client_lists, "SETTLE_MISSING_S", 30.0)
    waits: list[float] = []
    h.client.app.state.runs.sleep = waits.append
    _, cid = h.add_sources()
    h.scan()
    fill(h, cid, 5)
    h.engine.decisions = {f"{1:040x}": c.DecisionStatus.ELIGIBLE}
    h.scan()
    h.scan(dry_run=True)
    assert waits == []
    h.set_mode("auto")
    h.scan()
    assert [round(w) for w in waits] == [5]
    waits.clear()
    fc = h.world.clients[cid]
    del fc.torrents[f"{5:040x}"]
    h.engine.decisions = {f"{2:040x}": c.DecisionStatus.ELIGIBLE}
    h.scan()
    assert [round(w) for w in waits] == [30]


def test_daemon_identity_none_is_unknown_and_a_change_is_held(h: Harness) -> None:
    _, cid = h.add_sources()
    h.scan()
    fc = h.world.clients[cid]
    fill(h, cid, 5)
    for name, status in (("a:1", "succeeded"), (None, "succeeded"), ("a:1", "succeeded"), ("b:1", "partial")):
        fc.daemon_identity = lambda name=name: name
        assert h.scan()["status"] == status, name
    hold = client_json(h, cid)["list_hold"]
    assert hold["reason"] == "daemon_changed" and "b:1" not in str(hold)
    assert h.post(f"/api/v1/download-clients/{cid}/accept-list", {"listed": 5}).status_code == 200
    assert h.scan()["status"] == "succeeded" and h.scan()["status"] == "succeeded"
    fc.daemon_identity = lambda: "c:1"
    assert h.scan()["status"] == "partial"  # the acceptance was for b:1 and is used up


# ---------------------------------------------------------------------------- vanished sharers, real engine

XSEED = "0c" * 20
GI = (c.HistoryEventType.GRABBED, c.HistoryEventType.IMPORTED)


def superseded_movie(rh: Harness, cross_seed: bool = True) -> int:  # noqa: F811
    """An upgraded movie that passes every rule, and a cross-seed in the same folder."""
    iid, cid = rh.add_sources()
    movie = c.MediaRef(iid, c.MediaType.MOVIE, 7)
    old, new = NOW - timedelta(days=60), NOW - timedelta(days=30)
    rh.world.arr_events[iid] = [
        ev(1, GI[0], old, movie, OLD_HASH),
        ev(2, GI[1], old, movie, OLD_HASH, imported_file_id=91, imported_path="/m/a/old.mkv"),
        ev(3, GI[0], new, movie, NEW_HASH),
        ev(4, GI[1], new, movie, NEW_HASH, imported_file_id=92, imported_path="/m/a/new.mkv", source_title="A.2160p"),
    ]
    rh.world.arr_library[iid] = {movie: c.LibraryItem(movie, "A (2024)", c.MediaFile(92, "/m/a/new.mkv", 10, new))}
    kw = dict(client_id=cid, name="A.1080p", size=5000, save_path="/d", content_path="/d/A.1080p", completed_at=old)
    files = dict(files=("A.1080p/a.mkv",), file_sizes=(5_000_000,))
    rh.world.torrents[cid] = [
        torrent(OLD_HASH, **kw, **files, seeding_time=timedelta(days=59)),
        torrent(NEW_HASH, client_id=cid, name="A.2160p", files=("A.2160p/b.mkv",), file_sizes=(9_000_000,)),
    ] + ([torrent(XSEED, **kw, **files)] if cross_seed else [])
    return cid


def test_missing_cross_seed_never_turns_into_a_data_delete(rh: Harness) -> None:  # noqa: F811
    """Permanent regression (SPEC 6.4c): listed -> data kept; missing from the list -> must not delete the data."""
    cid = superseded_movie(rh)
    rh.scan()
    fc = rh.world.clients[cid]
    cand = rh.candidates()[0]
    assert (cand["planned_action"], cand["delete_data"]) == ("remove_keep_data", False)
    xseed = fc.torrents.pop(XSEED)
    rh.set_mode("auto")
    rh.scan()
    cand = rh.candidates()[0]
    assert cand["status"] == "waiting" and fc.calls == [], cand
    assert [r["code"] for r in cand["reasons"]][0] == "vanished_sharer" or "vanished_sharer" in str(cand["reasons"])
    assert [v["hash"] for v in cand["shares_data_with_vanished"]] == [XSEED]
    assert "has the same data" in cand["summary"], cand["summary"]
    fc.torrents[XSEED] = xseed  # it was only a short list
    rh.scan()
    assert fc.calls == [("remove", OLD_HASH, {"delete_data": False})]


def test_vanished_hold_ends_and_withdraws_an_approval(rh: Harness) -> None:  # noqa: F811
    cid = superseded_movie(rh)
    rh.set_mode("manual")
    rh.scan()
    fc = rh.world.clients[cid]
    cand = rh.candidates()[0]
    with db_of(rh) as db:  # approved, but not executed yet
        row = db.get(models.Candidate, cand["id"])
        row.status, row.decided_by = "approved", "user:admin"
        db.commit()
    del fc.torrents[XSEED]
    rh.scan()
    cand = rh.candidates()[0]
    assert cand["status"] == "waiting" and cand["decided_by"] is None and fc.calls == []
    assert cand["approval_revoked"]["cause"] == "vanished_sharer" and cand["approval_revoked"]["to_action"] is None
    assert any("Your approval was withdrawn" in r["message"] for r in cand["reasons"])
    assert "your approval was withdrawn" in cand["summary"]
    rh.scan()  # still explained in later scans
    assert "your approval was withdrawn" in rh.candidates()[0]["summary"]
    with db_of(rh) as db:
        db.query(models.VanishedTorrent).one().vanished_at = NOW - timedelta(hours=25)
        db.commit()
    rh.scan()
    cand = rh.candidates()[0]
    assert (cand["status"], cand["delete_data"], cand["shares_data_with_vanished"]) == ("pending_approval", True, [])


def test_cross_seed_added_while_the_scan_runs_protects_its_data(rh: Harness) -> None:  # noqa: F811
    cid = superseded_movie(rh, cross_seed=False)
    rh.scan()
    fc = rh.world.clients[cid]
    assert rh.candidates()[0]["delete_data"] is True
    rh.set_mode("auto")
    real, calls = fc.list_torrents, [0]

    def late() -> list[c.TorrentInfo]:
        calls[0] += 1
        if calls[0] == 2:
            fc.torrents[XSEED] = dataclasses.replace(fc.torrents[OLD_HASH], hash=XSEED)
        return real()

    fc.list_torrents = late
    rh.scan()
    assert fc.calls == [("remove", OLD_HASH, {"delete_data": False})]


# ------------------------------------------------------------------------------- reappearance, confirmation

A, B = "aa" * 20, "bb" * 20


def test_gone_torrent_that_returns_is_evaluated_afresh(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent(A, client_id=cid), torrent(B, client_id=cid)]
    h.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    h.set_mode("manual")
    h.scan()
    cid_ = h.candidates()[0]["id"]
    with db_of(h) as db:
        row = db.get(models.Candidate, cid_)
        row.status, row.decided_by, row.owner_delete_data = "approved", "user:admin", True
        db.commit()
    fc = h.world.clients[cid]
    a = fc.torrents.pop(A)
    h.scan()
    assert h.candidates()[0]["status"] == "gone"
    fc.torrents[A] = a
    h.scan()
    cand = h.candidates()[0]
    assert cand["status"] == "pending_approval" and cand["decided_by"] is None and fc.calls == []
    assert cand["reappeared_at"] is not None
    snap = h.engine.snapshots[-1]
    assert list(snap.reappeared) == [(cid, A)]
    first = snap.reappeared[(cid, A)]
    h.scan()  # the engine keeps getting the time of the return, not of the scan
    assert h.engine.snapshots[-1].reappeared[(cid, A)] == first


def test_returning_torrent_needs_one_more_scan_even_with_grace_0(rh: Harness) -> None:  # noqa: F811
    cid = superseded_movie(rh, cross_seed=False)
    rule = next(r for r in rh.client.get("/api/v1/rules").json() if r["is_default"])
    assert rh.patch(f"/api/v1/rules/{rule['id']}", {"grace_hours": 0}).status_code == 200
    rh.scan()
    fc = rh.world.clients[cid]
    t = fc.torrents.pop(OLD_HASH)
    rh.scan()
    assert rh.candidates()[0]["status"] == "gone"
    fc.torrents[OLD_HASH] = t
    rh.set_mode("auto")
    rh.scan()
    assert rh.candidates()[0]["status"] == "waiting" and fc.calls == []
    rh.scan()
    assert fc.calls == [("remove", OLD_HASH, {"delete_data": True})]


def test_removal_the_client_ignores_is_failed(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent(A, client_id=cid), torrent(B, client_id=cid)]
    h.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    h.scan()
    h.world.clients[cid].ignore_remove = {A}
    h.set_mode("auto")
    run = h.scan()
    assert (run["stats"]["actions_failed"], run["stats"]["actions_ok"], run["stats"]["bytes_freed"]) == (1, 0, 0)
    cand = h.candidates()[0]
    assert cand["status"] == "failed" and "still lists" in cand["result_message"] and "still lists" in cand["summary"]


@pytest.mark.parametrize("later", ["gone", "listed"])
def test_unconfirmed_removal_is_settled_later(h: Harness, later: str) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent(A, client_id=cid), torrent(B, client_id=cid)]
    h.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    h.scan()
    fc = h.world.clients[cid]
    if later == "listed":
        fc.ignore_remove = {A}
    real, real_remove = fc.list_torrents, fc.remove

    def down() -> list[c.TorrentInfo]:
        raise ServiceUnreachableError("no answer")

    def remove(*a: object, **k: object) -> None:
        real_remove(*a, **k)
        fc.list_torrents = down

    fc.remove = remove
    h.set_mode("auto")
    run = h.scan()
    assert run["stats"]["removals_unconfirmed"] == 1 and run["stats"]["bytes_freed"] == 0
    cand = h.candidates()[0]
    assert cand["status"] == "done" and cand["removal_confirmed"] is False
    assert "not confirmed by the client yet" in cand["summary"]
    fc.list_torrents, fc.remove = real, real_remove
    h.set_mode("report")
    h.scan()
    cand = h.candidates()[0]
    freed = h.client.get("/api/v1/dashboard").json()["freed_bytes_total"]
    if later == "gone":
        assert (cand["status"], cand["removal_confirmed"], freed) == ("done", True, 1000)
    else:
        assert cand["status"] != "done" and freed == 0


@pytest.mark.parametrize("fault", ["ignored", "unreadable"])
def test_group_stops_when_a_removal_is_not_confirmed(h: Harness, fault: str) -> None:
    """The scripted engine stops a group only for scripted failures, so this drives the real executor."""
    from arrjanitor.engine import execute

    h.engine.execute = lambda plan, adapters, **k: execute(plan, adapters, **k)
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent(A, client_id=cid), torrent(B, client_id=cid), torrent("cc" * 20, client_id=cid)]
    h.engine.decisions = {A: c.DecisionStatus.ELIGIBLE, B: c.DecisionStatus.ELIGIBLE}
    h.engine.groups = {A: "g", B: "g"}
    h.scan()
    fc = h.world.clients[cid]
    if fault == "ignored":
        fc.ignore_remove = {A}
    else:
        real_remove = fc.remove

        def remove(*a: object, **k: object) -> None:
            real_remove(*a, **k)
            fc.fail_with = ServiceUnreachableError("no answer")

        fc.remove = remove
    h.set_mode("auto")
    run = h.scan()
    assert [x[1] for x in fc.calls] == [A], "the second member must not be touched"
    assert run["stats"]["groups_aborted"] == 1 and run["stats"]["actions_ok"] == 0


# --------------------------------------------------------------------- the owner during a run that waits


@pytest.mark.parametrize("during", ["skip", "exclude", "report", "nothing"])
def test_decisions_made_while_the_run_waits_are_respected(
    h: Harness, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    """The wait between two lists must neither block the app nor outrun the owner."""
    monkeypatch.setattr(client_lists, "SETTLE_S", 5.0)
    monkeypatch.setattr(client_lists, "CONFIRM_PAUSE_S", 2.0)
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent(A, client_id=cid), torrent(B, client_id=cid)]
    h.engine.decisions = {A: c.DecisionStatus.ELIGIBLE, B: c.DecisionStatus.ELIGIBLE}
    h.scan()
    h.set_mode("auto")
    first = next(x for x in h.candidates() if x["hash"] == A)
    done: list[int] = []

    def act(_: float) -> None:  # runs in the worker thread, where the real pause would be
        if done:
            return
        done.append(1)
        if during == "report":
            assert h.patch("/api/v1/settings", {"mode": "report"}).status_code == 200
        elif during != "nothing":
            assert h.post(f"/api/v1/candidates/{first['id']}/{during}").status_code == 200

    h.client.app.state.runs.sleep = act
    h.scan()
    removed = sorted(x[1] for x in h.world.clients[cid].calls)
    assert done and removed == {"skip": [B], "exclude": [B], "report": [], "nothing": [A, B]}[during]
    if during in ("skip", "exclude"):
        status = next(x["status"] for x in h.candidates() if x["hash"] == A)
        assert status == {"skip": "skipped", "exclude": "excluded"}[during]
