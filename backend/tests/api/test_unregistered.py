"""SPEC 5.7 in the runner, database and API, with the real engine. Hosts, titles and hashes are invented."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor.contracts import models as c
from arrjanitor.db import models
from arrjanitor.services import unregistered as svc

from .conftest import Harness
from .fakes import torrent
from .test_real_engine import rh  # noqa: F401 - fixture
from .test_trusted_lists import db_of, superseded_movie

UNREG = "Unregistered torrent"
KEY = "0123456789abcdef0123456789abcdef"


def tr(n: int, cid: int, host: str, message: str | None = None, **kw: object) -> c.TorrentInfo:
    """``message`` None = announce worked; "" = blank."""
    state = c.TrackerState.WORKING if message is None else c.TrackerState.ERROR
    if message == "":
        state = c.TrackerState.NOT_CONTACTED
    h = f"{n:040x}"
    base = dict(
        client_id=cid,
        name=f"Item.{n}",
        size=1000 + n,
        content_path=f"/data/{h}",
        trackers=(f"https://{host}",),
        tracker_status=(c.TrackerStatus(host, state, message or ""),),
        tracker_count=1,
        files=(f"Item.{n}/v{n}.mkv",),
        file_sizes=(5_000_000 + n,),
    )
    return torrent(h, **{**base, **kw})


def put(h: Harness, cid: int, *ts: c.TorrentInfo) -> None:
    h.world.clients[cid].torrents.update({t.hash: t for t in ts})


def says(h: Harness, cid: int, t: c.TorrentInfo, message: str | None) -> None:
    state = c.TrackerState.WORKING if message is None else c.TrackerState.ERROR
    if message == "":
        state = c.TrackerState.NOT_CONTACTED
    st = (c.TrackerStatus(t.tracker_status[0].host, state, message or ""),)
    put(h, cid, dataclasses.replace(h.world.clients[cid].torrents[t.hash], tracker_status=st))


def company(h: Harness, cid: int, *hosts: str) -> None:
    """Working torrents next to the one under test: a tracker's only torrent is held for 8 days (U5)."""
    put(h, cid, *(tr(9000 + 100 * i + n, cid, host) for i, host in enumerate(hosts) for n in range(40)))


@pytest.fixture
def un(bare):  # noqa: ANN001, ANN201
    h, cid = bare
    company(h, cid, *(f"{x}.example.org" for x in ("a", "b", "c", "t1", "t2")))
    return bare


@pytest.fixture
def bare(rh: Harness):  # noqa: ANN201, F811
    _, cid = rh.add_sources()
    rh.scan()
    r = rh.patch(
        "/api/v1/settings", {"clean_unregistered": True, "unregistered_min_scans": 2, "unregistered_min_hours": 1}
    )
    assert r.status_code == 200, r.text
    return rh, cid


def age(h: Harness, hours: float = 2) -> None:
    """Shift every streak into the past."""
    d = timedelta(hours=hours)
    with db_of(h) as db:
        for w in db.query(models.UnregisteredWatch):
            w.since = w.since - d if w.since else None
            w.message_since = w.message_since - d if w.message_since else None
        db.commit()


def cand(h: Harness, t: c.TorrentInfo) -> dict:
    return next(x for x in h.candidates() if x["hash"] == t.hash)


def codes(x: dict) -> set[str]:
    return {r["code"] for r in x["reasons"]}


def ready(h: Harness, cid: int, *ts: c.TorrentInfo) -> None:
    put(h, cid, *ts)
    h.scan()
    age(h)
    h.scan()


def test_defaults_are_off() -> None:
    from arrjanitor.api.schemas import SETTINGS_DEFAULTS as D  # noqa: N811

    assert (D["clean_unregistered"], D["unregistered_min_scans"], D["unregistered_min_hours"]) == (False, 3, 48)


def test_off_passes_and_stores_nothing(rh: Harness) -> None:  # noqa: F811
    _, cid = rh.add_sources()
    rh.scan()
    put(rh, cid, tr(1, cid, "a.example.org", UNREG))
    rh.scan()
    assert rh.candidates() == []
    t = rh.client.get("/api/v1/torrents").json()["items"][0]
    assert t["tracker_status"] == [] and t["tracker_count"] is None
    assert rh.client.get("/api/v1/unregistered/messages").json() == []


def test_needs_scans_and_time_then_only_an_approval_acts_also_in_auto(un) -> None:  # noqa: ANN001
    h, cid = un
    h.set_mode("auto")
    t = tr(1, cid, "a.example.org", UNREG)
    put(h, cid, t, tr(2, cid, "a.example.org"))
    h.scan()
    x = cand(h, t)
    assert (x["kind"], x["status"], x["rule_id"], x["rule_name"]) == ("unregistered", "waiting", None, None)
    assert "unregistered_not_persistent" in codes(x) and x["unregistered"]["scans"] == 1
    h.scan()
    assert cand(h, t)["status"] == "waiting"  # two scans, but not an hour
    age(h)
    h.scan()
    h.scan(dry_run=True)
    x = cand(h, t)
    assert x["status"] == "pending_approval" and x["requires_approval"] and h.world.clients[cid].calls == []
    assert (x["planned_action"], x["unregistered"]["data_choice"]) == ("remove_keep_data", "keep")
    assert x["summary"].startswith("a.example.org says 'Unregistered torrent' since "), x["summary"]
    assert "waits for your approval to remove the torrent and keep its data, unless you choose" in x["summary"]
    dash = h.client.get("/api/v1/dashboard").json()
    assert dash["unregistered_pending"] == 1 and dash["unregistered_counts"]["pending_approval"] == 1
    assert [y["hash"] for y in h.candidates(kind="unregistered")] == [t.hash] and h.candidates(kind="superseded") == []
    assert h.post(f"/api/v1/candidates/{x['id']}/approve").status_code == 200
    h.wait()
    assert h.world.clients[cid].calls == [("remove", t.hash, {"delete_data": False})]
    assert cand(h, t)["status"] == "done"


def test_report_mode_lists_only(un) -> None:  # noqa: ANN001
    h, cid = un
    t = tr(1, cid, "a.example.org", UNREG)
    ready(h, cid, t)
    x = cand(h, t)
    assert x["status"] == "eligible" and h.post(f"/api/v1/candidates/{x['id']}/approve").status_code == 409
    h.set_mode("auto")
    assert cand(h, t)["status"] == "pending_approval"
    h.set_mode("report")
    assert cand(h, t)["status"] == "eligible"


def test_choice_to_delete_is_per_item_and_checked(un) -> None:  # noqa: ANN001
    h, cid = un
    h.set_mode("manual")
    t, shared = tr(1, cid, "a.example.org", UNREG), tr(2, cid, "b.example.org", UNREG)
    twin = tr(3, cid, "c.example.org", None, content_path=shared.content_path)
    ready(h, cid, t, shared, twin)
    x, y = cand(h, t), cand(h, shared)
    assert y["unregistered"]["data_choice"] == "keep_required"
    assert h.post(f"/api/v1/candidates/{y['id']}/approve", {"delete_data": True}).status_code == 409
    assert h.post(f"/api/v1/candidates/{x['id']}/approve", {"delete_data": True}).status_code == 200
    h.wait()
    assert h.world.clients[cid].calls == [("remove", t.hash, {"delete_data": True})]
    assert twin.hash not in {z["hash"] for z in h.candidates()}


def test_delete_choice_is_refused_for_superseded(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aa" * 20, client_id=cid)]
    h.engine.decisions = {"aa" * 20: c.DecisionStatus.ELIGIBLE}
    h.set_mode("manual")
    h.scan()
    i = h.candidates()[0]["id"]
    assert h.post(f"/api/v1/candidates/{i}/approve", {"delete_data": True}).status_code == 409


def test_bulk_approve_with_preview(un) -> None:  # noqa: ANN001
    h, cid = un
    superseded_like = [tr(n, cid, f"t{n}.example.org", UNREG) for n in (1, 2)]
    h.set_mode("auto")
    ready(h, cid, *superseded_like)
    ids = [cand(h, t)["id"] for t in superseded_like]
    body = {"ids": [*ids, 9999], "verb": "approve"}
    r = h.post("/api/v1/candidates/bulk", {**body, "preview": True}).json()
    assert r["preview"] and r["updated"] == ids and [e["id"] for e in r["errors"]] == [9999]
    assert r["approve_totals"] == {
        "torrent_only": {"count": 2, "bytes": 1001 + 1002},
        "with_data": {"count": 0, "bytes": 0},
        "in_advance": {"count": 0, "bytes": 0},
    }
    assert r["apply_run_id"] is None and {x["status"] for x in h.candidates()} == {"pending_approval"}
    r2 = h.post("/api/v1/candidates/bulk", body).json()
    h.wait()
    assert r2["approve_totals"] == r["approve_totals"]
    assert sorted(h.world.clients[cid].calls) == [("remove", t.hash, {"delete_data": False}) for t in superseded_like]
    assert h.post("/api/v1/candidates/bulk", {**body, "delete_data": True}).status_code == 422


def test_marks(un) -> None:  # noqa: ANN001
    h, cid = un
    odd = "Other: repacked with more subtitles"
    t = tr(1, cid, "a.example.org", odd)
    down = tr(2, cid, "b.example.org", "skipping tracker announce (unreachable)")
    put(h, cid, t, down)
    h.scan()
    age(h)
    h.scan()
    assert h.candidates() == []
    msgs = h.client.get("/api/v1/unregistered/messages").json()
    assert [(m["message"], m["tracker_class"], m["can_mark_removed"], m["torrents"]) for m in msgs] == [
        (odd, "unknown_error", True, 1),
        ("skipping tracker announce (unreachable)", "tracker_problem", False, 1),
    ]
    url = "/api/v1/unregistered/marks"
    assert h.post(url, {"message": msgs[1]["message"], "meaning": "removed"}).status_code == 409
    mark = h.post(url, {"message": odd, "tracker_host": "a.example.org", "meaning": "removed"})
    assert mark.status_code == 201
    h.scan()
    x = cand(h, t)
    # the message was there for 2 h and 3 scans already: marking it is not a tracker event (U4)
    assert x["status"] == "eligible" and x["unregistered"]["scans"] == 3, x
    r = h.post(url, {"message": odd.upper(), "tracker_host": "a.example.org", "meaning": "ignore"})
    assert r.json()["id"] == mark.json()["id"] and len(h.client.get(url).json()) == 1
    h.scan()
    assert cand(h, t)["status"] == "not_superseded"
    assert h.delete(f"{url}/{mark.json()['id']}").status_code == 204 and h.client.get(url).json() == []


@pytest.mark.parametrize(
    ("message", "scans"), [(None, 1), ("", 1), ("Connection timed out", 1), ("Trumped: see <url>", 3)]
)
def test_what_ends_a_streak(un, message: str | None, scans: int) -> None:  # noqa: ANN001
    h, cid = un
    t = tr(1, cid, "a.example.org", UNREG)
    ready(h, cid, t)
    says(h, cid, t, message)
    h.scan()
    says(h, cid, t, UNREG)
    h.scan()
    assert cand(h, t)["unregistered"]["scans"] == (scans if scans == 1 else 4)


def test_updating_and_unread_keep_a_streak_but_do_not_act(un) -> None:  # noqa: ANN001
    h, cid = un
    t = tr(1, cid, "a.example.org", UNREG)
    ready(h, cid, t)
    upd = (c.TrackerStatus("a.example.org", c.TrackerState.UPDATING),)
    put(h, cid, dataclasses.replace(t, tracker_status=upd))
    h.scan()
    x = cand(h, t)
    assert x["status"] == "waiting" and "unregistered_not_confirmed" in codes(x)
    put(h, cid, t)
    h.scan()
    assert cand(h, t)["status"] == "eligible" and cand(h, t)["unregistered"]["scans"] == 3


# (host, torrents, messages that make some of them unregistered): shape of a real library, names invented
ODD1, ODD2 = "Other: repacked with more subtitles", "Superseded by a better source"
DISTRIBUTION = [
    ("a.example.org", 660, [UNREG] * 8),
    ("b.example.org", 660, [UNREG] * 23 + [ODD1] * 5 + [ODD2] * 2),
    ("c.example.org", 113, [UNREG]),
    ("d.example.org", 250, [UNREG]),
    ("e.example.org", 1825, [UNREG]),
]


def test_ordinary_first_use_is_never_held(bare) -> None:  # noqa: ANN001
    """U5 permanent test: turning the setting on, marking two wordings at once, and a client restart."""
    h, cid = bare
    ts, n = [], 0
    for host, total, messages in DISTRIBUTION:
        for i in range(total):
            n += 1
            ts.append(tr(n, cid, host, messages[i] if i < len(messages) else None))
    bad = [t for t in ts if t.tracker_status[0].message]
    put(h, cid, *ts)

    def held() -> list:
        run = h.client.get("/api/v1/runs").json()["items"][0]
        assert run["status"] == "succeeded", run
        xs = [x for x in h.candidates(page_size=500) if "unregistered_tracker_hold" in codes(x)]
        return run["stats"]["tracker_holds"] + xs

    h.scan()
    assert held() == [] and h.client.get("/api/v1/candidates").json()["total"] == 34
    for m in (ODD1, ODD2):
        assert h.post("/api/v1/unregistered/marks", {"message": m, "meaning": "removed"}).status_code == 201
    h.scan()
    assert held() == [] and h.client.get("/api/v1/candidates").json()["total"] == 41
    for t in ts:  # the client restarts: no tracker has been asked yet
        says(h, cid, t, "")
    h.scan()
    put(h, cid, *ts)
    h.scan()
    assert held() == []
    age(h)
    h.scan()
    assert (
        held() == [] and h.client.get("/api/v1/dashboard").json()["unregistered_counts"]["eligible"] == len(bad) == 41
    )


def test_a_burst_is_held_and_can_be_released(bare) -> None:  # noqa: ANN001
    h, cid = bare
    ts = [tr(n, cid, "a.example.org") for n in range(1, 201)]
    put(h, cid, *ts)
    h.scan()
    for t in ts[:12]:
        says(h, cid, t, UNREG)
    h.scan()
    age(h)
    run = h.scan()
    (hold,) = run["stats"]["tracker_holds"]
    assert (hold["tracker_host"], hold["kind"], hold["held"], hold["total"]) == ("a.example.org", "burst", 12, 200)
    assert h.client.get("/api/v1/dashboard").json()["tracker_holds"] == [hold]
    x = cand(h, ts[0])
    assert x["status"] == "waiting" and "many torrents of this tracker" in x["summary"]
    url = "/api/v1/unregistered/holds/release"
    assert h.post(url, {"tracker_host": "b.example.org"}).status_code == 404
    before = trackers(h)["a.example.org"]
    assert (before["released"], before["can_release"]) == (False, True)
    assert h.post(url, {"tracker_host": "a.example.org"}).json() == {"released": 12}
    after = trackers(h)["a.example.org"]  # until the next scan the hold is shown as released, also after a reload
    assert after == {**before, "released": True, "can_release": False}
    (d,) = h.client.get("/api/v1/dashboard").json()["tracker_holds"]
    assert (d["released"], d["can_release"], d["held"]) == (True, False, 12)
    assert h.post(url, {"tracker_host": "a.example.org"}).status_code == 404
    assert h.scan()["stats"]["tracker_holds"] == [] and cand(h, ts[0])["status"] == "eligible"
    assert (trackers(h)["a.example.org"]["hold"], trackers(h)["a.example.org"]["released"]) == (None, False)


def test_burst_counts_for_a_client_that_only_reports_errors(bare) -> None:  # noqa: ANN001
    """qBittorrent answers () for a torrent without errors: that is a reading, so later errors are news."""
    h, cid = bare
    ts = [tr(n, cid, "a.example.org", tracker_status=()) for n in range(1, 101)]
    put(h, cid, *ts)
    h.scan()
    put(h, cid, *(tr(n, cid, "a.example.org", UNREG) for n in range(1, 13)))
    assert len(h.scan()["stats"]["tracker_holds"]) == 1


def test_fetches_only_what_the_listing_left_open(bare) -> None:  # noqa: ANN001
    h, cid = bare
    fc = h.world.clients[cid]
    t, ok = tr(1, cid, "a.example.org", UNREG), tr(2, cid, "a.example.org")
    put(h, cid, t, ok)
    real = fc.list_torrents
    fc.list_torrents = lambda: [dataclasses.replace(x, tracker_status=None) if x.hash == t.hash else x for x in real()]
    h.scan()
    assert fc.tracker_calls == [(t.hash,)] and cand(h, t)["unregistered"]["message"] == UNREG


def test_superseded_wins_when_eligible_and_an_approval_does_not_change_kind(rh: Harness) -> None:  # noqa: F811
    cid = superseded_movie(rh, cross_seed=False)
    rh.scan()
    old = rh.world.clients[cid].torrents["0a" * 20]
    st = (c.TrackerStatus("tracker.example.org", c.TrackerState.ERROR, UNREG),)
    put(
        rh, cid, dataclasses.replace(old, tracker_status=st, tracker_count=1, trackers=("https://tracker.example.org",))
    )
    company(rh, cid, "tracker.example.org")
    rh.patch("/api/v1/settings", {"clean_unregistered": True, "unregistered_min_scans": 2, "unregistered_min_hours": 1})
    rh.set_mode("manual")
    rh.scan()
    age(rh)
    rh.scan()
    x = rh.candidates()[0]
    assert (x["kind"], x["requires_approval"], x["status"]) == ("superseded", False, "pending_approval")
    with db_of(rh) as db:  # approved as superseded ...
        db.get(models.Candidate, x["id"]).status = "approved"
        db.commit()
    rule = next(r for r in rh.client.get("/api/v1/rules").json() if r["is_default"])
    rh.patch(f"/api/v1/rules/{rule['id']}", {"min_seed_time_hours": 9000, "min_ratio": 50})
    rh.scan()  # ... its rule changed, so only the unregistered path is ready: that needs its own approval
    x = rh.candidates()[0]
    assert (x["kind"], x["status"]) == ("unregistered", "pending_approval"), x["reasons"]
    assert rh.world.clients[cid].calls == []


def test_turning_it_off_forgets_trackers_and_closes_candidates(un) -> None:  # noqa: ANN001
    h, cid = un
    t = tr(1, cid, "a.example.org", UNREG)
    ready(h, cid, t)
    h.patch("/api/v1/settings", {"clean_unregistered": False})
    with db_of(h) as db:
        assert db.query(models.UnregisteredWatch).count() == 0
        assert all(x.tracker_status == [] for x in db.query(models.Torrent))
    h.scan()
    assert cand(h, t)["status"] == "not_superseded"


def test_partial_runs_do_not_count(un) -> None:  # noqa: ANN001
    h, cid = un
    t = tr(1, cid, "a.example.org", UNREG)
    put(h, cid, t)
    h.scan()
    from arrjanitor.contracts.errors import ServiceUnreachableError

    h.world.arr_fail[1] = ServiceUnreachableError("down")
    h.scan()
    h.world.arr_fail.clear()
    h.scan()
    assert cand(h, t)["unregistered"]["scans"] == 2


def test_nothing_secret_is_stored_even_if_an_adapter_forgets(un) -> None:  # noqa: ANN001
    """Messages are sanitised by the adapter; marks come from the API and are sanitised there."""
    h, _ = un
    raw = f"Gone: https://t.example.org/{KEY}/announce passkey {KEY[:7]}"
    r = h.post("/api/v1/unregistered/marks", {"message": raw, "meaning": "removed"})
    assert KEY[:7] not in json.dumps(h.client.get("/api/v1/unregistered/marks").json()) + r.text
    assert KEY[:7] not in json.dumps(h.client.get("/api/v1/audit").json())


# ------------------------------------------------------------------------------------------ streak arithmetic

T = datetime(2026, 12, 1, tzinfo=UTC)
C = c.TrackerClass


def ob(cls: c.TrackerClass, msg: str = "m"):  # noqa: ANN201
    from arrjanitor.contracts.engine import TrackerObservation

    return TrackerObservation((1, "a"), cls, ((c.TrackerStatus("h", c.TrackerState.ERROR, msg), cls),))


def run_steps(*seen: tuple[c.TrackerClass, str], read_before: bool) -> svc.Watch | None:
    w = None
    for i, (cls, msg) in enumerate(seen):
        w = svc.step(w, ob(cls, msg), T + timedelta(hours=i), read_before=read_before or i > 0)
    return w


def test_baseline_means_not_news() -> None:
    u, blank, bad = (C.UNREGISTERED, "x"), (C.BLANK, ""), (C.TRACKER_PROBLEM, "timeout")
    assert run_steps(u, read_before=False).baseline is True  # first look at it
    assert run_steps(u, read_before=True).baseline is False  # it was fine before: news
    assert run_steps(u, blank, u, read_before=True).baseline is True  # a restarted client says it again
    assert run_steps(u, bad, u, read_before=True).baseline is True
    assert run_steps(u, (C.OK, ""), u, read_before=True).baseline is False  # it worked in between
    assert run_steps(blank, read_before=True) is None


def test_marked_later_counts_from_when_the_message_was_first_seen() -> None:
    w = run_steps((C.UNKNOWN_ERROR, "x"), (C.UNKNOWN_ERROR, "x"), (C.UNREGISTERED, "x"), read_before=True)
    assert (w.since, w.scans, w.baseline) == (T, 3, False)
    w = run_steps((C.UNKNOWN_ERROR, "y"), (C.UNREGISTERED, "x"), read_before=True)
    assert (w.since, w.scans) == (T + timedelta(hours=1), 1)


# --------------------------------------------------------------- approval in every mode, kinds, reopening (runner)


def both(h: Harness, cid: int, **decision: object) -> None:
    """Scripted engine: one superseded torrent, decided with the given fields."""
    h.world.torrents[cid] = [torrent("aa" * 20, client_id=cid), torrent("bb" * 20, client_id=cid)]
    h.engine.decisions = {"aa" * 20: c.DecisionStatus.ELIGIBLE}
    h.engine.extra = {"aa" * 20: decision}


def honour_requires_approval(h: Harness) -> None:
    from arrjanitor.engine import plan

    h.engine.plan = plan


def test_unaccounted_files_need_an_approval_in_automatic_mode(h: Harness) -> None:
    honour_requires_approval(h)
    _, cid = h.add_sources()
    both(h, cid, requires_approval=True)
    h.engine.assess_extra = {"aa" * 20: {"unaccounted_files": 2}}
    h.set_mode("auto")
    h.scan()
    x = h.candidates()[0]
    assert (x["kind"], x["status"], x["requires_approval"]) == ("superseded", "pending_approval", True)
    assert x["unaccounted_files"] == 2 and "2 video files in it match no import, so check it first" in x["summary"]
    assert h.world.clients[cid].calls == []
    assert h.post(f"/api/v1/candidates/{x['id']}/approve").status_code == 200
    h.wait()
    assert h.world.clients[cid].calls == [("remove", "aa" * 20, {"delete_data": True})]


def test_done_pause_reopens_for_an_unregistered_torrent_only(h: Harness) -> None:
    honour_requires_approval(h)
    _, cid = h.add_sources()
    both(h, cid)
    h.engine.action = c.RuleAction.PAUSE
    h.set_mode("auto")
    h.scan()
    h.scan()
    assert h.candidates()[0]["status"] == "done"
    assert [x[0] for x in h.world.clients[cid].calls] == ["pause"]
    h.engine.extra = {
        "aa" * 20: {
            "kind": c.CandidateKind.UNREGISTERED,
            "requires_approval": True,
            "action": c.RuleAction.REMOVE_KEEP_DATA,
            "delete_data": False,
        }
    }
    h.scan()
    x = h.candidates()[0]
    assert (x["status"], x["kind"], x["executed_at"]) == ("pending_approval", "unregistered", None)


def test_messages_count_a_torrent_once_over_all_trackers(un) -> None:  # noqa: ANN001
    h, cid = un
    two = tuple(c.TrackerStatus(f"{x}.example.org", c.TrackerState.ERROR, "Odd thing") for x in "ab")
    put(h, cid, tr(1, cid, "a.example.org", tracker_status=two, tracker_count=2))
    h.scan()
    msgs = h.client.get("/api/v1/unregistered/messages").json()
    assert [(m["torrents"], m["torrents_all_trackers"]) for m in msgs] == [(1, 1), (1, 1)]


# ----------------------------------------------------------------------------- a tracker with problems (U5b)

TIMEOUT = "Connection timed out"


def trackers(h: Harness) -> dict[str, dict]:
    return {t["tracker_host"]: t for t in h.client.get("/api/v1/unregistered/trackers").json()}


def events(h: Harness) -> list[tuple[str, str, str]]:
    r = h.client.get("/api/v1/audit", params={"event": ["tracker_hold_started", "tracker_hold_ended"]}).json()["items"]
    return [(a["event"], a["details"]["tracker_host"], a["details"]["kind"]) for a in reversed(r)]


def test_problems_pause_the_clock_and_it_starts_again(bare) -> None:  # noqa: ANN001
    h, cid = bare
    ts = [tr(n, cid, "a.example.org") for n in range(1, 41)]
    other = [tr(n, cid, "b.example.org") for n in range(41, 61)]
    put(h, cid, *ts, *other)
    h.scan()
    for t in (ts[0], other[0]):
        says(h, cid, t, UNREG)
    h.scan()
    for t in ts[10:20]:
        says(h, cid, t, TIMEOUT)
    age(h)
    h.scan()
    x = cand(h, ts[0])
    assert x["status"] == "waiting" and "unregistered_tracker_unhealthy" in codes(x), x
    assert "this tracker has problems" in x["summary"]
    assert cand(h, other[0])["status"] == "eligible"  # the other tracker is fine
    a = trackers(h)["a.example.org"]
    want = {"torrents": 40, "working": 29, "problems": 10, "unregistered": 1, "silent": 0, "healthy": False}
    assert {k: a[k] for k in want} == want and (a["hold"], a["held"], a["can_release"]) == ("unhealthy", 1, False)
    assert a["since"] is not None and trackers(h)["b.example.org"]["hold"] is None
    r = h.post("/api/v1/unregistered/holds/release", {"tracker_host": "a.example.org"})
    assert r.status_code == 409
    age(h, 100)
    h.scan()
    h.scan()
    assert cand(h, ts[0])["unregistered"]["scans"] == 1, "scans during the problems do not count"
    for t in ts[10:20]:
        says(h, cid, t, None)
    h.scan()
    x = cand(h, ts[0])
    assert x["status"] == "waiting" and x["unregistered"]["scans"] == 1 and "not_persistent" in str(codes(x))
    assert events(h) == [
        ("tracker_hold_started", "a.example.org", "unhealthy"),
        ("tracker_hold_ended", "a.example.org", "unhealthy"),
    ]
    age(h)
    h.scan()
    assert cand(h, ts[0])["status"] == "eligible"


@pytest.mark.parametrize("how", ["next_scan", "between_scan_and_removal", "listing_without_states"])
def test_approval_is_withdrawn_when_the_tracker_breaks(bare, how: str) -> None:  # noqa: ANN001
    h, cid = bare
    ts = [tr(n, cid, "a.example.org") for n in range(1, 41)]
    put(h, cid, *ts)
    h.scan()
    says(h, cid, ts[0], UNREG)
    h.scan()
    age(h)
    h.set_mode("auto")
    h.patch("/api/v1/settings", {"max_actions_per_run": 0})
    h.scan()
    x = cand(h, ts[0])
    assert h.post(f"/api/v1/candidates/{x['id']}/approve").status_code == 200
    h.wait()
    assert cand(h, ts[0])["status"] == "approved"
    h.patch("/api/v1/settings", {"max_actions_per_run": 10})
    fc = h.world.clients[cid]

    def breaks() -> None:
        for t in ts[10:30]:
            says(h, cid, t, TIMEOUT)

    if how == "next_scan":
        breaks()
    else:
        real, n = fc.list_torrents, [0]

        def listing() -> list[c.TorrentInfo]:
            n[0] += 1
            if n[0] == 2:
                breaks()
            out = real()
            if how == "listing_without_states":  # like qBittorrent: the states have to be asked for
                out = [dataclasses.replace(t, tracker_status=None) for t in out]
            return out

        fc.list_torrents = listing
    h.scan()
    x = cand(h, ts[0])
    assert fc.calls == [] and x["status"] == "waiting" and x["decided_by"] is None, x
    assert x["approval_revoked"]["cause"] == "tracker_hold"
    assert "your approval was withdrawn" in x["summary"] and "Your approval was withdrawn" in str(x["reasons"])


def test_turning_off_forgets_tracker_hosts(bare) -> None:  # noqa: ANN001
    h, cid = bare
    put(h, cid, tr(1, cid, "a.example.org"))
    h.scan()
    assert list(trackers(h)) == ["a.example.org"]
    h.patch("/api/v1/settings", {"clean_unregistered": False})
    assert trackers(h) == {}


def test_pause_and_restart_arithmetic() -> None:
    def go(*seen: tuple[c.TrackerClass, str, bool]) -> svc.Watch | None:
        w = None
        for i, (cls, msg, sick) in enumerate(seen):
            w = svc.step(w, ob(cls, msg), T + timedelta(hours=i), read_before=True, sick=sick)
        return w

    u, unknown = C.UNREGISTERED, C.UNKNOWN_ERROR
    w = go((u, "x", False), (u, "x", True), (u, "x", True))
    assert (w.since, w.scans, w.paused) == (T, 1, True)
    w = go((u, "x", False), (u, "x", True), (u, "x", False), (u, "x", False))
    assert (w.since, w.scans, w.paused, w.baseline) == (T + timedelta(hours=2), 2, False, False)
    # a message shown during the problems and marked afterwards does not bring its time along either
    w = go((unknown, "x", True), (unknown, "x", True), (u, "x", False))
    assert (w.since, w.scans) == (T + timedelta(hours=2), 1)
    # a release given for a burst ends with the next problems
    w = go((u, "x", False))
    settled = svc.step(w, ob(u, "x"), T, read_before=True, sick=True, settled=True)
    assert settled.baseline and svc.step(settled, ob(u, "x"), T, read_before=True).baseline, "old news stays old news"
    w = dataclasses.replace(w, guard_released=True)
    assert svc.step(w, ob(u, "x"), T, read_before=True, sick=True).guard_released is False


def test_the_only_torrent_of_a_tracker_waits_or_needs_a_release(bare) -> None:  # noqa: ANN001
    h, cid = bare
    t = tr(1, cid, "lone.example.org", UNREG)
    ready(h, cid, t)
    assert "unregistered_tracker_hold" in codes(cand(h, t))
    assert h.post("/api/v1/unregistered/holds/release", {"tracker_host": "lone.example.org"}).json() == {"released": 1}
    h.scan()
    assert cand(h, t)["status"] == "eligible"


def test_a_hold_that_ends_early_starts_the_clock_again(bare) -> None:  # noqa: ANN001
    """The others came back, so what the tracker said was wrong: the last ones to come back must not be offered."""
    h, cid = bare
    ts = [tr(n, cid, "a.example.org") for n in range(1, 101)]
    put(h, cid, *ts)
    h.scan()
    for t in ts[:30]:
        says(h, cid, t, UNREG)
    h.scan()
    age(h, 30)
    h.scan()
    assert cand(h, ts[0])["status"] == "waiting" and trackers(h)["a.example.org"]["hold"] in ("burst", "share")
    for t in ts[1:30]:
        says(h, cid, t, None)
    h.scan()
    x = cand(h, ts[0])
    assert x["status"] == "waiting" and x["unregistered"]["scans"] == 1, x
    age(h, 3)
    h.scan()
    assert cand(h, ts[0])["status"] == "eligible"


def test_a_released_torrent_keeps_its_time_when_the_hold_ends() -> None:
    w = svc.Watch(since=T, scans=5, guard_released=True, known_before=True, message_key="h|x", message_since=T)
    now = T + timedelta(hours=9)
    assert svc.step(w, ob(C.UNREGISTERED, "x"), now, read_before=True, again=True).since == T
    w = dataclasses.replace(w, guard_released=False)
    assert svc.step(w, ob(C.UNREGISTERED, "x"), now, read_before=True, again=True).since == now
