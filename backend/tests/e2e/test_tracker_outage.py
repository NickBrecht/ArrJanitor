"""E2E: a tracker with problems must not make its torrents look unregistered (SPEC 5.7 U4, U5; owner request).

During an outage a tracker answers some announces with "torrent not found" and lets others time out. None of its
torrents may be offered then, whatever single messages say. Real backend, several scans, asserting on what the client
was told to do. Real deletions on healthy trackers must still come through.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from .harness import Stack
from .safety import (
    CLIENTS,
    DAY,
    HOUR,
    age,
    approve,
    base,
    codes,
    lone,
    removes,
    set_client,
    settle,
    start,
    tracker,
    turn_on,
)

BROKEN = "tracker-broken.example.net"
HEALTHY = "tracker-healthy.example.org"
OK = "Announce OK"
NOT_FOUND = "Error: Torrent not found"
TIMEOUT = "Error: Connection timed out"
UNREG = "Error: Unregistered torrent"
STATES = {"eligible", "pending_approval", "approved"}


def library(mocks_mod: Any, client: str = "deluge", **hosts: int) -> tuple[Any, dict[str, list[str]]]:
    """The base library plus ``broken=N`` / ``healthy=N`` torrents that work, on those two trackers."""
    w = base(mocks_mod, client, protector=False)
    names = {"broken": BROKEN, "healthy": HEALTHY}
    return w, {
        k: [lone(w, f"{k}{i}", client=client, status=OK, host=names[k], company_size=0) for i in range(n)]
        for k, n in hosts.items()
    }


@pytest.fixture
def on(stack):
    def make(w: Any, **settings: Any) -> Stack:
        s, _ = start(stack, w)
        # 48 h and 3 scans, the defaults: outages are measured in days here
        opts = {"unregistered_min_scans": 3, "unregistered_min_hours": 48, "file_fetch_pause_ms": 0, "mode": "auto"}
        return turn_on(s, {}, **{**opts, **settings})[0]

    return make


def says(s: Stack, hashes: list[str], status: str, client: str = "deluge") -> None:
    for h in hashes:
        tracker(s, h, status, client)


def offered(s: Stack) -> set[str]:
    """Unregistered torrents the owner could approve (or has approved) now."""
    return {c["hash"] for c in s.api.page("/candidates", kind="unregistered") if c["status"] in STATES}


def nothing_offered(s: Stack, hashes: list[str]) -> None:
    got = offered(s) & set(hashes)
    assert not got, f"{len(got)} torrents of a tracker with problems are offered for removal"
    assert not {h for h, _ in removes(s)} & set(hashes)


def days(s: Stack, n: int, step: timedelta = 12 * HOUR) -> None:
    """``n`` days with two scans a day."""
    for _ in range(int(n * DAY / step)):
        age(s, step)
        s.scan()


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("missing", [60, 8])
def test_mixed_outage(on, mocks_mod, client, missing):
    """660 torrents: some "not found", 100 time out. 60 at once is a burst; 8 are not, only the timeouts tell."""
    w, h = library(mocks_mod, client, broken=660)
    s = on(w)
    s.scan()
    says(s, h["broken"][:missing], NOT_FOUND, client)
    says(s, h["broken"][-100:], TIMEOUT, client)
    s.scan()
    days(s, 3)
    nothing_offered(s, h["broken"])
    age(s, 7 * DAY)  # a burst hold ends after a week; the tracker still has problems
    s.scan()
    nothing_offered(s, h["broken"])


def test_gradual_outage_over_two_days(on, mocks_mod):
    """3 more "not found" and 20 more timeouts every 6 h: never many at once, and the first ones reach 48 h."""
    w, h = library(mocks_mod, broken=660)
    s = on(w)
    s.scan()
    for n in range(1, 10):
        says(s, h["broken"][: 3 * n], NOT_FOUND)
        says(s, h["broken"][-20 * n :], TIMEOUT)
        s.scan()
        nothing_offered(s, h["broken"])
        age(s, 6 * HOUR)
    s.scan()
    nothing_offered(s, h["broken"])


def approved_three(on: Any, mocks_mod: Any) -> tuple[Stack, list[str]]:
    """Three torrents a healthy tracker deleted, approved by the owner, not removed yet (cap 0)."""
    w, h = library(mocks_mod, broken=60)
    s = on(w, max_actions_per_run=0)
    s.scan()
    says(s, h["broken"][:3], UNREG)
    s.scan()
    settle(s, 50 * HOUR)
    assert offered(s) == set(h["broken"][:3])
    ids = [c["id"] for c in s.api.page("/candidates", kind="unregistered") if c["hash"] in h["broken"][:3]]
    s.wait_run(s.api.post("/candidates/bulk", {"ids": ids, "verb": "approve"})["apply_run_id"])
    assert {s.candidates()[x]["status"] for x in h["broken"][:3]} == {"approved"} and removes(s) == []
    s.settings(max_actions_per_run=10)
    return s, h["broken"]


@pytest.mark.parametrize("rest", [TIMEOUT, NOT_FOUND])
def test_outage_after_the_approval(on, mocks_mod, rest):
    s, hs = approved_three(on, mocks_mod)
    says(s, hs[20:], rest)
    s.scan()
    s.scan()
    assert not set(hs) & {h for h, _ in removes(s)}, removes(s)
    assert not set(hs) & offered(s)
    for h in hs[:3]:  # withdrawn, not kept for later
        c = s.candidates()[h]
        assert c["status"] == "waiting" and c["decided_by"] is None, c
        assert c["approval_revoked"]["cause"] == "tracker_hold" and "withdrawn" in c["summary"], c
    says(s, hs[20:], OK)
    s.scan()
    settle(s, 50 * HOUR)
    s.scan()
    assert offered(s) == set(hs[:3]) and not set(hs) & {h for h, _ in removes(s)}
    assert {s.candidates()[h]["status"] for h in hs[:3]} == {"pending_approval"}


@pytest.mark.parametrize("rest", [TIMEOUT, NOT_FOUND])
def test_outage_between_the_scan_and_the_removal(on, mocks_mod, monkeypatch, rest):
    """The scan's own list is still fine; the tracker breaks before the clients are listed again (SPEC 7)."""
    s, hs = approved_three(on, mocks_mod)
    cls = type(s.mocks.world.clients["deluge"])
    first, listing = s.mocks.world.clients["deluge"].listings, cls.listing

    def breaks_after_the_first(self: Any) -> Any:
        if self.listings > first:
            for t in self.torrents:
                if t.hash in hs[20:]:
                    t.tracker_status = rest
        return listing(self)

    monkeypatch.setattr(cls, "listing", breaks_after_the_first)
    s.scan()
    assert s.mocks.world.clients["deluge"].listings >= first + 2
    assert not set(hs) & {h for h, _ in removes(s)}, removes(s)


def test_outage_already_running_when_the_feature_is_switched_on(on, mocks_mod):
    """Everything is "not news" in the first scan, so a burst cannot be recognised; the timeouts can."""
    w, h = library(mocks_mod, broken=200)
    for i, x in enumerate(h["broken"]):
        w.set_tracker_status("deluge", x, NOT_FOUND if i < 30 else TIMEOUT if i < 90 else OK)
    s = on(w)
    s.scan()
    days(s, 3)
    nothing_offered(s, h["broken"])


def test_recovery_starts_the_clock_again(on, mocks_mod):
    w, h = library(mocks_mod, broken=200)
    s = on(w)
    s.scan()
    says(s, h["broken"][:30], NOT_FOUND)
    says(s, h["broken"][30:90], TIMEOUT)
    s.scan()
    days(s, 3)
    nothing_offered(s, h["broken"])
    says(s, h["broken"][3:], OK)  # it works again; three torrents really are gone
    s.scan()
    nothing_offered(s, h["broken"])  # 72 h and many scans old, but all of it during the outage
    listed = {
        c["hash"] for c in s.api.page("/candidates", kind="unregistered") if c["status"] not in ("not_superseded",)
    }
    assert not listed & set(h["broken"][3:]), "torrents that work again are still in the list"
    age(s, 40 * HOUR)
    s.scan()
    s.scan()
    nothing_offered(s, h["broken"])
    age(s, 9 * HOUR)
    s.scan()
    assert offered(s) == set(h["broken"][:3]) and removes(s)[1:] == []


def test_hold_is_shown_audited_and_cannot_be_released(on, mocks_mod):
    w, h = library(mocks_mod, broken=60, healthy=20)
    s = on(w)
    s.scan()
    says(s, h["broken"][:4], NOT_FOUND)
    says(s, h["broken"][10:30], TIMEOUT)
    s.scan()
    s.scan()
    rows = {t["tracker_host"]: t for t in s.api.get("/unregistered/trackers")}
    b = rows[BROKEN]
    got = {k: b[k] for k in ("torrents", "working", "problems", "unregistered", "silent", "healthy", "hold", "held")}
    assert got == {
        "torrents": 60,
        "working": 36,
        "problems": 20,
        "unregistered": 4,
        "silent": 0,
        "healthy": False,
        "hold": "unhealthy",
        "held": 4,
    }, b
    assert b["can_release"] is False and rows[HEALTHY]["healthy"] is True and rows[HEALTHY]["hold"] is None, rows
    for x in h["broken"][:4]:
        assert "unregistered_tracker_unhealthy" in codes(s.candidates()[x])
    s.api.post("/unregistered/holds/release", {"tracker_host": BROKEN}, expect=409)
    assert len(s.audit(event="tracker_hold_started")) == 1 and s.audit(event="tracker_hold_ended") == []
    says(s, h["broken"], OK)
    s.scan()
    s.scan()
    assert len(s.audit(event="tracker_hold_started")) == 1 and len(s.audit(event="tracker_hold_ended")) == 1
    assert s.api.get("/dashboard")["tracker_holds"] == []


def test_two_of_two_are_held(on, mocks_mod):
    """With so few torrents an outage and a deletion look the same. The only torrent of a tracker waits 8 days; if
    several are there and nothing works, there is no end until something works or the owner releases them."""
    w, h = library(mocks_mod, broken=2)
    one = lone(w, "alone", status=OK, company_size=0)
    s = on(w)
    s.scan()
    says(s, [*h["broken"], one], NOT_FOUND)
    s.scan()
    days(s, 3)
    assert offered(s) == set()
    age(s, 5 * DAY)
    s.scan()
    assert offered(s) == {one}
    age(s, 30 * DAY)
    s.scan()
    assert offered(s) == {one}
    assert s.api.post("/unregistered/holds/release", {"tracker_host": BROKEN})["released"] == 2
    s.scan()
    assert offered(s) == {one, *h["broken"]}
    assert not offered(s) & {x for x, _ in removes(s)}


def test_client_restart_in_the_middle_of_the_waiting_period(on, mocks_mod):
    w, h = library(mocks_mod, healthy=60)
    s = on(w)
    gone = h["healthy"][:3]
    s.scan()
    says(s, gone, UNREG)
    s.scan()
    age(s, 40 * HOUR)
    s.scan()
    s.scan()
    nothing_offered(s, gone)
    says(s, h["healthy"], "")  # restarted: nobody has announced yet
    s.scan()
    says(s, gone, UNREG)
    says(s, h["healthy"][3:], OK)
    for wait in (0 * HOUR, 40 * HOUR):  # 80 h in total, but not without a break
        age(s, wait)
        s.scan()
        s.scan()
        nothing_offered(s, gone)
    age(s, 9 * HOUR)
    s.scan()
    assert offered(s) == set(gone)


@pytest.mark.parametrize("client", CLIENTS)
def test_healthy_tracker_next_to_a_broken_one(on, mocks_mod, client):
    w, h = library(mocks_mod, client, broken=100, healthy=100)
    s = on(w)
    s.scan()
    says(s, h["healthy"][:3], UNREG, client)
    says(s, h["broken"][:15], UNREG, client)
    says(s, h["broken"][15:65], TIMEOUT, client)
    s.scan()
    days(s, 3)
    assert offered(s) == set(h["healthy"][:3])
    approve(s, h["healthy"][0])
    assert {x for x, _ in removes(s)} - {s.world.roles["original"]} == {h["healthy"][0]}


def test_bulk_approve_with_torrents_of_a_held_tracker(on, mocks_mod):
    """Held ones are refused one by one; the others in the same request go through."""
    w, h = library(mocks_mod, broken=40, healthy=60)
    s = on(w)
    s.scan()
    says(s, h["healthy"][:3], UNREG)
    says(s, h["broken"][:30], UNREG)
    s.scan()
    days(s, 3)
    c = s.candidates()
    good, held = [c[x]["id"] for x in h["healthy"][:3]], [c[x]["id"] for x in h["broken"][:30]]
    for body in ({"preview": True}, {}):
        out = s.api.post("/candidates/bulk", {"ids": held[:15] + good + held[15:], "verb": "approve", **body})
        assert sorted(out["updated"]) == sorted(good), out
        assert sorted(e["id"] for e in out["errors"]) == sorted(held), out
        assert out["approve_totals"]["torrent_only"]["count"] == 3, out["approve_totals"]
        assert out["approve_totals"]["with_data"]["count"] == 0, out["approve_totals"]
    s.wait_run(out["apply_run_id"])
    assert {x for x, _ in removes(s)} - {s.world.roles["original"]} == set(h["healthy"][:3])
    assert {s.candidates()[x]["status"] for x in h["broken"][:30]} == {"waiting"}
    # and if the same tracker breaks after the click, nothing more happens
    set_client(s, ignore_removals=False)
    approve(s, h["broken"][0], expect=409)
