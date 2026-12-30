"""SPEC 5.9 and 5.10 in runner, database and API, with the real engine and a fake Prowlarr. Everything is invented."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import LISTING_CHECK
from arrjanitor.contracts.errors import ServiceUnreachableError
from arrjanitor.contracts.prowlarr import IndexerInfo, ProwlarrConfig, SearchAnswer, SearchResult, SearchStatus
from arrjanitor.contracts.testing import FakeProwlarrClient
from arrjanitor.db import models

from .conftest import Harness
from .movies import Movies
from .test_advance import movies
from .test_real_engine import rh  # noqa: F401 - fixture
from .test_unregistered import UNREG, put, says, tr

HOST, IDX = "a.example.org", 7
NAMES = {"dead": "Harbor.City.2019.1080p.WEB-GRP", "alive": "Cedar.Falls.2020.1080p.WEB-GRP"}

pytestmark = pytest.mark.skipif(LISTING_CHECK not in engine.CAPABILITIES, reason="the engine does not have it yet")


def ok(*results: SearchResult, complete: bool = True) -> SearchAnswer:
    return SearchAnswer(SearchStatus.OK, tuple(results), complete)


class Site:
    """What the tracker's site shows. ``listed``: torrents of ours by hash; other releases of every title besides."""

    def __init__(self, m: Movies) -> None:
        self.m = m
        self.listed: set[str] = set()
        self.others = 3
        self.hashes = True
        self.override: dict[str, SearchAnswer] = {}  # by word in the query
        fake = FakeProwlarrClient(ProwlarrConfig("http://127.0.0.1:9", "k"), indexers=[self.indexer()])
        fake.search = self.search  # type: ignore[method-assign]
        self.fake = m.h.world.prowlarr = fake
        self.queries: list[str] = []
        self.timeouts: list[float | None] = []

    @staticmethod
    def indexer(**kw) -> IndexerInfo:  # noqa: ANN003
        base = dict(id=IDX, name="Site A", enabled=True, torrents=True, hosts=("example.org",), healthy=True)
        return IndexerInfo(**{**base, **kw})

    def search(self, indexer_id: int, query: str, *, limit: int = 100, timeout_s: float | None = None) -> SearchAnswer:
        self.timeouts.append(timeout_s)
        self.queries.append(query)
        if self.fake.fail_with is not None:
            return SearchAnswer(SearchStatus.FAILED, error="down")
        for word, answer in self.override.items():
            if word in query.lower():
                return answer
        title = query.split(" 20")[0]
        mine = [t for t in self.m.client.torrents.values() if t.hash in self.listed]
        mine = [t for t in mine if title.lower() in t.name.replace(".", " ").lower()]
        year = query.split()[-1]
        rows = [SearchResult(t.name, t.size_bytes, t.hash if self.hashes else None) for t in mine]
        for n in range(self.others):
            h = f"{0xF000 + n:040x}" if self.hashes else None
            rows.append(SearchResult(f"{title} {year} 720p OTHER{n}", 99_000_000 + n, h))
        return ok(*rows)


def connect(h: Harness, **kw) -> None:  # noqa: ANN003
    body = {"url": "http://127.0.0.1:9696", "api_key": "k1", **kw}
    assert h.client.put("/api/v1/prowlarr", json=body, headers=h.csrf).status_code == 200


def setup(h: Harness, **settings) -> tuple[Movies, Site, c.TorrentInfo]:  # noqa: ANN003
    """One dead torrent next to 12 working ones of the same tracker, Prowlarr set up and paired."""
    m = movies(h, 0)
    alive = [
        tr(100 + n, m.cid, HOST, name=NAMES["alive"] if n == 0 else f"Quiet.Lake.{2000 + n}.1080p.WEB-GRP")
        for n in range(12)
    ]
    put(h, m.cid, *alive)
    r = h.patch(
        "/api/v1/settings",
        {
            "clean_unregistered": True,
            "unregistered_min_scans": 2,
            "unregistered_min_hours": 48,
            "unregistered_auto": "show_only",
            **settings,
        },
    )
    assert r.status_code == 200, r.text
    site = Site(m)
    site.listed = {t.hash for t in alive}
    connect(h)
    h.scan()
    pair = h.client.put(f"/api/v1/prowlarr/pairs/{HOST}", json={"indexer_id": IDX}, headers=h.csrf)
    assert pair.status_code == 200 and pair.json()["state"] == "confirmed", pair.text
    dead = tr(1, m.cid, HOST, UNREG, name=NAMES["dead"])
    put(h, m.cid, dead)
    h.scan()
    return m, site, dead


def after(m: Movies, hours: float) -> None:
    """Two scans: Prowlarr is asked at the end of the first one, and the second one draws the conclusion."""
    m.now += timedelta(hours=hours)
    m.h.scan()
    m.h.scan()


def test_nothing_is_searched_before_it_is_due_and_never_without_prowlarr(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    assert site.queries == []
    after(m, 23)
    assert site.queries == []
    after(m, 2)  # 25 h: within a day of the 48 h
    assert len(site.queries) == 2, "one control, one torrent"
    x = m.cand(dead.hash)
    assert x["status"] == "waiting" and x["listing"]["checks"][0]["verdict"] == "absent"
    assert "does not prove it" in x["listing"]["checks"][0]["message"] and not x["listing"]["contradicts"]
    after(m, 1)
    assert len(site.queries) == 2, "once a day"
    connect(rh, enabled=False)
    after(m, 30)
    assert len(site.queries) == 2
    assert m.cand(dead.hash)["status"] == "pending_approval"
    assert "listing_absent" not in str(m.cand(dead.hash)["reasons"])


def test_absent_twice_a_day_apart_is_shown_and_removes_nothing(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    rh.set_mode("auto")
    after(m, 25)
    x = m.cand(dead.hash)["auto_removal"]
    assert x["ready"] is False and "would not remove it" in x["message"], x
    assert len(x["confirmed_at"]) == 1 and "UTC" not in str([x["message"], x["reasons"]]), "the UI shows local time"
    after(m, 24.5)
    x = m.cand(dead.hash)
    assert x["status"] == "pending_approval" and x["auto_removal"]["ready"] is True, x["auto_removal"]
    assert "Nothing is removed yet" in x["auto_removal"]["message"] and x["auto_removal"]["since"]
    assert len(m.audit("would_remove")) == 1
    times = [datetime.fromisoformat(t) for t in x["auto_removal"]["confirmed_at"]]
    assert len(times) == 2 and times[1] - times[0] >= timedelta(hours=24)
    dash = rh.client.get("/api/v1/dashboard").json()
    assert (dash["would_remove"], dash["would_remove_not_yet"], dash["would_remove_wrong"]) == (1, 0, 0)
    assert dash["last_run"]["stats"]["would_remove"] == 1 and dash["prowlarr_error"] is None
    assert [y["hash"] for y in rh.candidates(would_remove="true")] == [dead.hash]
    n = len(site.queries)
    after(m, 24 * 5)
    assert len(site.queries) == n, "settled: again only after six days"
    after(m, 25)
    assert len(site.queries) == n + 2
    m.tick()
    assert m.calls == [] and len(m.audit("would_remove")) == 1


def test_found_holds_it_and_ends_an_approval(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    m.approve(dead.hash)
    site.listed.add(dead.hash)
    after(m, 25)
    x = m.cand(dead.hash)
    assert x["status"] == "waiting" and x["listing"]["contradicts"] is True and x["advance_approval"] is None
    assert x["approval_revoked"]["cause"] == "still_listed" and "site still lists it" in x["approval"]["message"]
    m.approve(dead.hash, 409)
    assert "tracker's own site still lists it" in x["summary"] and x["eligible_at"] is None
    assert "the tracker's own site still lists it" in [u["message"] for u in x["unmet"]]
    assert "seeding" not in str([x["unmet"], x["summary"], x["reasons"]])
    assert m.audit("listing_contradiction")[0]["details"]["listed"] is True
    after(m, 40)
    assert m.cand(dead.hash)["status"] == "waiting", "the time is over, but tracker and site disagree"
    p = rh.post("/api/v1/candidates/force/preview", {"items": [{"id": x["id"]}]}).json()
    assert p["token"] and "unregistered_still_listed" in [o["code"] for o in p["items"][0]["overrides"]]
    site.listed.discard(dead.hash)
    after(m, 25)
    assert m.cand(dead.hash)["status"] == "pending_approval"
    assert [e["details"]["listed"] for e in m.audit("listing_contradiction")] == [False, True]
    assert m.calls == []


@pytest.mark.parametrize("problem", ["down", "unhealthy", "control", "cut", "empty", "gone"])
def test_no_answer_leaves_everything_as_without_prowlarr(rh: Harness, problem: str) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    if problem == "down":
        site.fake.fail_with = ServiceUnreachableError("prowlarr")
    elif problem == "unhealthy":
        site.fake._indexers = [site.indexer(healthy=False, problem="switched off after errors")]
    elif problem == "gone":
        site.fake._indexers = []
    elif problem == "control":
        site.listed.clear()
    elif problem == "cut":
        site.override["harbor"] = ok(*(SearchResult("Harbor City 2019 X", 5, f"{0xD000 + n:040x}") for n in range(50)))
    else:
        site.override["harbor"] = ok()
    after(m, 25)
    after(m, 25)
    run = rh.client.get("/api/v1/dashboard").json()["last_run"]
    assert run["status"] == "succeeded" and run["failures"] == []
    x = m.cand(dead.hash)
    assert x["status"] == "pending_approval" and x["auto_removal"]["ready"] is False
    if problem == "down":
        assert run["stats"]["prowlarr_error"] and rh.client.get("/api/v1/prowlarr").json()["last_error"]
        assert rh.client.get("/api/v1/dashboard").json()["prowlarr_error"]
    else:
        cause = {"unhealthy": "indexer_down", "control": "control_failed", "cut": "cut_off", "empty": "empty"}
        assert x["listing"]["checks"][0]["cause"] == cause.get(problem, "no_indexer"), x["listing"]
    out = rh.post(f"/api/v1/candidates/{x['id']}/approve", {})
    assert out.status_code == 200
    rh.wait()
    assert m.calls == [("remove", dead.hash, False)]


def test_a_cut_off_answer_is_narrowed_once(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    real = m.runs.engine.search_target

    class Engine:
        def __getattr__(self, name: str):  # noqa: ANN204
            return getattr(real_engine, name)

        def search_target(self, t, title=None):  # noqa: ANN001, ANN202
            x = real(t, title)
            return dataclasses.replace(x, narrow_query=f"{x.query} 1080p") if x is not None else None

    real_engine, m.runs.engine = m.runs.engine, Engine()
    full = [SearchResult("Harbor City 2019 X", 5, f"{0xD000 + n:040x}") for n in range(194)]
    site.override = {"harbor city 2019 1080p": ok(*full[:3]), "harbor": ok(*full)}
    after(m, 25)
    assert site.queries[-1].endswith("1080p") and len(site.queries) == 3
    assert m.cand(dead.hash)["listing"]["checks"][0]["verdict"] == "absent"
    used = rh.client.get("/api/v1/prowlarr/indexers").json()[0]["searches_24h"]
    assert used == 3, "every search counts"


def test_the_daily_limit(rh: Harness) -> None:  # noqa: F811
    m, site, _ = setup(rh)
    more = [tr(20 + n, m.cid, HOST, UNREG, name=f"Stone.Bridge.{1990 + n}.1080p.WEB-GRP") for n in range(2)]
    put(rh, m.cid, *(tr(300 + n, m.cid, HOST) for n in range(60)), *more)
    connect(rh, searches_per_day=3)
    rh.scan()
    after(m, 26)
    assert len(site.queries) == 3, "a control and two of three"
    after(m, 5)
    assert len(site.queries) == 3
    after(m, 20)
    assert len(site.queries) == 6
    assert any("Stone" in q.title() or "Harbor" in q.title() for q in site.queries[4:])


def test_time_limit_of_the_step(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.services import listings

    m, site, dead = setup(rh)
    t = m.runs.engine.search_target(dead, None)
    site.listed.add(dead.hash)
    now = [0.0]
    real = site.search

    def slow(*args, **kw) -> SearchAnswer:  # noqa: ANN002, ANN003
        answer = real(*args, **kw)
        now[0] += min(50, kw["timeout_s"])
        return answer if kw["timeout_s"] >= 50 else SearchAnswer(SearchStatus.FAILED, error="timed out")

    site.fake.search = slow  # type: ignore[method-assign]
    work = listings.Work({HOST: [t] * 5}, {HOST: [t]}, {HOST: IDX}, {IDX: 10}, {}, {IDX: "x"})
    out = listings.ask(site.fake, m.runs.engine, work, m.now, clock=lambda: now[0])
    assert site.timeouts == [120, 70, 20] and now[0] == 120
    assert out.error is None, "our own limit is no fault of Prowlarr"
    assert [(r.control, r.verdict) for r in out.rows] == [(True, "listed"), (False, "listed"), (True, "no_answer")]
    assert sum(r.searches for r in out.rows) == 3, "all three count for the day"


def test_the_same_answer_on_two_days_counts_twice(rh: Harness) -> None:  # noqa: F811
    """The answer is the longest list of this indexer so far. Repeating it must not look like a full page."""
    m, site, dead = setup(rh)
    site.others = 13
    after(m, 25)
    assert m.cand(dead.hash)["listing"]["checks"][0]["verdict"] == "absent"
    after(m, 24.5)
    x = m.cand(dead.hash)
    assert [k["verdict"] for k in x["listing"]["checks"]] == ["absent", "absent"] and x["auto_removal"]["ready"]


def test_as_many_as_another_query_gave_looks_cut_off(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    other = tr(2, m.cid, HOST, UNREG, name="Stone.Bridge.1990.1080p.WEB-GRP")
    put(rh, m.cid, other)
    rh.scan()
    for word in ("harbor", "stone"):
        site.override[word] = ok(*(SearchResult(f"{word} X", 5, f"{0xD000 + n:040x}") for n in range(40)))
    after(m, 26)
    assert len(site.queries) == 4, "40 for one title, and 40 again for the next: asked once more"
    assert site.queries[3].startswith(site.queries[2])


def test_each_tracker_has_its_own_control(rh: Harness) -> None:  # noqa: F811
    """Two trackers on one indexer, the second one by mistake: none of its torrents is on that site."""
    m, site, dead = setup(rh)
    host = "wrong.example.net"
    alive = [tr(700 + n, m.cid, host, name=f"Far.Hill.{1950 + n}.1080p.WEB-GRP") for n in range(12)]
    lost = tr(800, m.cid, host, UNREG, name="Stone.Bridge.1990.1080p.WEB-GRP")
    put(rh, m.cid, *alive)
    rh.scan()
    put(rh, m.cid, lost)
    rh.scan()
    r = rh.client.put(f"/api/v1/prowlarr/pairs/{host}", json={"indexer_id": IDX}, headers=rh.csrf)
    assert r.status_code == 200
    after(m, 26)
    assert m.cand(dead.hash)["listing"]["checks"][0]["verdict"] == "absent"
    assert m.cand(lost.hash)["listing"]["checks"][0]["cause"] == "control_failed"
    pairs = {p["tracker_host"]: p for p in rh.client.get("/api/v1/prowlarr/pairs").json()}
    assert pairs[HOST]["problem"] is None and pairs[HOST]["state"] == "proven" and pairs[host]["problem"]
    assert pairs[host]["state"] == "confirmed"


def test_pairs_and_their_test(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 0)
    put(rh, m.cid, *(tr(100 + n, m.cid, HOST, name=f"Quiet.Lake.{2000 + n}.1080p.WEB-GRP") for n in range(3)))
    put(rh, m.cid, tr(200, m.cid, "other.example.net"))
    assert rh.client.get("/api/v1/prowlarr").json() is None
    assert rh.client.get("/api/v1/prowlarr/pairs").status_code == 409
    site = Site(m)
    body = {"url": "http://127.0.0.1:9696", "api_key": "k1"}
    assert rh.client.put("/api/v1/prowlarr", json=body, headers=rh.csrf).json()["api_key"] == "********"
    rh.scan()
    pairs = rh.client.get("/api/v1/prowlarr/pairs").json()
    assert [(p["tracker_host"], p["state"], p["indexer_id"]) for p in pairs] == [
        (HOST, "suggested", IDX),
        ("other.example.net", "none", None),
    ]
    out = rh.post(f"/api/v1/prowlarr/pairs/{HOST}/test", {"indexer_id": IDX}).json()
    assert out["ok"] is False and rh.client.get("/api/v1/prowlarr/pairs").json()[0]["state"] == "suggested", out
    site.listed = set(m.client.torrents)
    out = rh.post(f"/api/v1/prowlarr/pairs/{HOST}/test", {"indexer_id": IDX}).json()
    assert out["ok"] and out["by_hash"] and "info hash" in out["message"]
    pair = rh.client.get("/api/v1/prowlarr/pairs").json()[0]
    assert pair["state"] == "proven" and pair["problem"] is None and pair["last_checked_at"]
    put_ = lambda h, i: rh.client.put(f"/api/v1/prowlarr/pairs/{h}", json={"indexer_id": i}, headers=rh.csrf)  # noqa: E731
    assert put_(HOST, IDX).json()["state"] == "proven", "confirming does not take the proof away"
    assert put_(HOST, None).json()["state"] == "none" and put_(HOST, 99).status_code == 404
    assert put_("nowhere.example.org", IDX).status_code == 404
    # another Prowlarr: the numbers of its indexers mean something else
    bad = {**body, "url": "http://127.0.0.2:9696", "api_key": "********"}
    assert rh.client.put("/api/v1/prowlarr", json=bad, headers=rh.csrf).status_code == 422
    assert rh.client.put("/api/v1/prowlarr", json={**bad, "api_key": "k2"}, headers=rh.csrf).status_code == 200
    with rh.client.app.state.sessionmaker() as db:
        assert db.query(models.IndexerPair).count() == 0 == db.query(models.ListingSearch).count()
    assert rh.delete("/api/v1/prowlarr").status_code == 204 and rh.client.get("/api/v1/prowlarr").json() is None


def record(h: Harness, **params) -> dict:  # noqa: ANN003
    return h.client.get("/api/v1/unregistered/would-remove", params=params).json()


def test_the_record_of_show_only(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    after(m, 25)
    after(m, 25)
    r = record(rh)
    (x,) = r["items"]
    assert (r["total"], r["wrong"], x["outcome"], x["name"]) == (1, 0, "still_deleted", NAMES["dead"])
    assert len(x["evidence"]) == 2 and x["evidence"][0]["same_title"] == 3 and x["candidate_id"]
    says(rh, m.cid, dead, "")  # the client restarted: no news
    after(m, 1)
    assert record(rh)["items"][0]["outcome"] == "still_deleted"
    says(rh, m.cid, dead, None)
    after(m, 1)
    r = record(rh)
    assert r["wrong"] == 1 and r["items"][0]["outcome"] == "working_again" and "wrong" in r["items"][0]["message"]
    assert rh.client.get("/api/v1/dashboard").json()["would_remove_wrong"] == 1
    assert m.audit("would_remove")[0]["result"] == "failed"
    del m.client.torrents[dead.hash]  # later it leaves: that it was wrong stays
    after(m, 1)
    after(m, 24 * 89)
    assert record(rh)["items"][0]["outcome"] == "working_again"
    assert record(rh, outcome="removed")["items"] == [] and record(rh, outcome="removed")["wrong"] == 1


@pytest.mark.parametrize("how", ["removed", "left_client", "listed_again"])
def test_other_outcomes(rh: Harness, how: str) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    after(m, 25)
    after(m, 25)
    if how == "removed":
        m.verb(dead.hash, "approve")
        assert m.calls == [("remove", dead.hash, False)]
        after(m, 1)
    elif how == "left_client":
        del m.client.torrents[dead.hash]
        after(m, 1)
    else:
        site.listed.add(dead.hash)
        after(m, 24 * 6 + 1)
    assert record(rh)["items"][0]["outcome"] == how
    assert record(rh)["totals"][how] == 1


def test_an_approval_right_after_the_search_uses_its_result(rh: Harness) -> None:  # noqa: F811
    """Found at the end of a scan that had offered the torrent before: the list offers it, the removal does not."""
    m, site, dead = setup(rh, unregistered_min_hours=1)
    site.listed.add(dead.hash)
    m.now += timedelta(hours=25)
    rh.scan()
    x = m.cand(dead.hash)
    assert x["status"] == "pending_approval" and x["listing"]["contradicts"] is True, "shown at once"
    assert x["eligible_at"] is None and x["approval"]["ready_at"] is None and not x["approval"]["can_approve_now"]
    for body in ({}, {"in_advance": True}):
        r = rh.post(f"/api/v1/candidates/{x['id']}/approve", body)
        assert r.status_code == 409 and "its own site still lists it" in r.json()["error"]["message"], r.text
    bulk = rh.post("/api/v1/candidates/bulk", {"verb": "approve", "ids": [x["id"]]}).json()
    assert bulk["updated"] == [] and "still lists it" in bulk["errors"][0]["message"] and bulk["apply_run_id"] is None
    rh.wait()
    assert m.calls == [] and m.cand(dead.hash)["status"] == "pending_approval"
    m.verb(dead.hash, "skip")  # everything else stays possible


def test_an_approval_from_before_the_contradiction_removes_nothing(rh: Harness) -> None:  # noqa: F811
    """Approved, and stopped by the limit; then the site turns out to list it."""
    m, site, dead = setup(rh, unregistered_min_hours=1, max_actions_per_run=0)
    m.now += timedelta(hours=2)
    rh.scan()
    m.verb(dead.hash, "approve")
    assert m.cand(dead.hash)["status"] == "approved"
    site.listed.add(dead.hash)
    after(m, 25)
    rh.patch("/api/v1/settings", {"max_actions_per_run": 10})
    rh.scan()
    x = m.cand(dead.hash)
    assert m.calls == [] and x["status"] == "waiting" and x["approval_revoked"]["cause"] == "still_listed"


def test_switched_off_shows_nothing(rh: Harness) -> None:  # noqa: F811
    m, _, dead = setup(rh, unregistered_auto="off")
    after(m, 25)
    after(m, 25)
    x = m.cand(dead.hash)
    assert x["auto_removal"] is None and x["listing"]["checks"] and record(rh)["total"] == 0
    assert rh.patch("/api/v1/settings", {"unregistered_auto": "on"}).status_code == 422


# --------------------------------------------------------------------------------------------- the control search


def controls(h: Harness) -> list[tuple[str, bool]]:
    """(name, found) of every control search, oldest first."""
    with h.client.app.state.sessionmaker() as db:
        names = {t.hash: t.name for t in db.query(models.Torrent)}
        rows = db.query(models.ListingSearch).filter(models.ListingSearch.control.is_(True))
        return [
            (names[r.hash], r.verdict in ("listed", "maybe_listed")) for r in rows.order_by(models.ListingSearch.id)
        ]


def test_a_failed_control_is_followed_by_other_torrents(rh: Harness) -> None:  # noqa: F811
    """The site shows one of twelve working torrents, and not one of the newest two."""
    m, site, dead = setup(rh)
    shown = next(t for t in m.client.torrents.values() if t.name.startswith("Quiet.Lake.2007"))
    site.listed = {shown.hash}
    for _ in range(12):
        after(m, 24.5)
        if m.cand(dead.hash)["listing"]["checks"][0]["verdict"] == "absent":
            break
    tried = [n for n, _ in controls(rh)]
    assert len(tried) == len(set(tried)), "none twice before all were tried"
    assert controls(rh)[-1] == (shown.name, True) and len(tried) <= 12
    after(m, 24.5)
    assert controls(rh)[-1] == (shown.name, True) and len(controls(rh)) == len(tried) + 1, "the good one again, first"
    checks = [x["verdict"] for x in m.cand(dead.hash)["listing"]["checks"]]
    assert checks[:2] == ["absent", "absent"]


def test_found_counts_without_a_control(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    site.listed = {dead.hash}  # the site shows nothing of the working ones
    after(m, 25)
    x = m.cand(dead.hash)
    assert [f for _, f in controls(rh)] == [False, False]
    assert x["listing"]["contradicts"] and x["listing"]["checks"][0]["verdict"] == "listed" and x["status"] == "waiting"


def test_a_tracker_that_cannot_be_checked_says_so_once(rh: Harness) -> None:  # noqa: F811
    from arrjanitor.contracts.events import EventName
    from arrjanitor.services import events

    from .test_log_events import on

    m, site, dead = setup(rh)
    sink = on(rh)
    site.listed.clear()
    told = lambda: [e for e in sink.events if e.event is EventName.TRACKER_NOT_CHECKABLE]  # noqa: E731
    pair = lambda: rh.client.get("/api/v1/prowlarr/pairs").json()[0]  # noqa: E731
    for day in range(1, 6):
        after(m, 24.5)
        p = pair()
        assert p["cannot_check"] is (day >= 3) and len(told()) == (day >= 3), (day, p)
        assert m.cand(dead.hash)["listing"]["checks"][0]["cause"] == "control_failed"
    assert "cannot be checked: on 5 days in a row" in p["problem"] and "Site A" in p["problem"] and p["failing_since"]
    (e,) = told()
    assert e.fields["tracker_host"] == HOST and e.level.value == "warning" and "3 days" in e.message
    site.listed = set(m.client.torrents) - {dead.hash}
    after(m, 24.5)
    p = pair()
    assert (p["cannot_check"], p["failing_since"], p["problem"], p["state"]) == (False, None, None, "proven")
    events.remote.use(None, None)


def test_an_indexer_that_is_down_is_no_failed_control(rh: Harness) -> None:  # noqa: F811
    m, site, _ = setup(rh)
    site.override = {"": SearchAnswer(SearchStatus.INDEXER_DOWN, error="x")}
    for _ in range(4):
        after(m, 24.5)
    p = rh.client.get("/api/v1/prowlarr/pairs").json()[0]
    assert p["cannot_check"] is False and p["failing_since"] is None and p["problem"] == "the indexer did not answer"


def test_which_control_comes_first() -> None:
    from arrjanitor.contracts.prowlarr import SearchTarget
    from arrjanitor.services.listings import ControlState, choose_controls, kind_of

    def t(n: int, query: str) -> SearchTarget:
        return SearchTarget((1, str(n)), query, 1, query, query)

    show, film, odd = t(1, "Harbor City S02"), t(2, "Quiet Lake 2007"), t(3, "Something")
    assert [kind_of(x) for x in (show, film, odd)] == [0, 1, 2]
    now = datetime(2026, 12, 30)  # noqa: DTZ001
    pick = lambda state, like: [x.key[1] for x in choose_controls([odd, film, show], state, like, ())]  # noqa: E731
    assert pick(ControlState(), None) == ["1", "2"], "easy ones first"
    assert pick(ControlState(), t(9, "Far Hill 1999")) == ["2", "1"], "the same kind first"
    assert pick(ControlState(missed={show.key: now}), None) == ["2", "3"]
    tried = {show.key: now, film.key: now - timedelta(days=1), odd.key: now - timedelta(days=2)}
    assert pick(ControlState(missed=tried), None) == ["3", "2"], "the one missed longest ago"
    assert pick(ControlState(found={odd.key: now}), None) == ["3", "1"], "what was found before"


def test_a_wrong_pair_does_not_use_up_the_searches_of_a_right_one(rh: Harness) -> None:  # noqa: F811
    m, site, dead = setup(rh)
    host = "a-wrong.example.net"
    put(rh, m.cid, *(tr(700 + n, m.cid, host, name=f"Far.Hill.{1950 + n}.1080p.WEB-GRP") for n in range(80)))
    rh.scan()
    lost = [tr(800 + n, m.cid, host, UNREG, name=f"Stone.Bridge.{1970 + n}.1080p.WEB-GRP") for n in range(6)]
    put(rh, m.cid, *lost)
    rh.scan()
    assert rh.client.put(f"/api/v1/prowlarr/pairs/{host}", json={"indexer_id": IDX}, headers=rh.csrf).status_code == 200
    connect(rh, searches_per_day=5)
    for _ in range(3):
        after(m, 24.5)
    checks = [x["verdict"] for x in m.cand(dead.hash)["listing"]["checks"]]
    assert checks[:2] == ["absent", "absent"], checks
