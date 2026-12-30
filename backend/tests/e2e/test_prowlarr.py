"""E2E: Prowlarr as a second opinion on unregistered torrents (SPEC 5.9) and "Show only" (5.10).

It may hold a removal back, never cause one, and its failure changes nothing. ``OURS`` is a torrent whose tracker says
it was removed; the tracker's site is the mock indexer ``SITE``. Removals are judged by what the client was told to do.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from .harness import ADMIN, Stack
from .safety import (
    DAY,
    HOUR,
    TRACKER_A,
    UNREGISTERED,
    age,
    approve,
    cand,
    codes,
    company,
    confirm,
    in_advance,
    lone,
    make_ready,
    only_removals,
    preview,
    removes,
    scenario,
    set_torrent,
    settle,
    start,
    take_out,
    tracker,
    turn_on,
    unseeded,
    world,
)
from .second_opinion import (
    HOST,
    OURS,
    SITE,
    ask,
    asked,
    begin,
    checks,
    confirmed,
    connect,
    decided,
    living_name,
    missing,
    next_day,
    on_site,
    other_releases,
    queries,
    release,
    site,
    switch,
)
from .test_daily_check import adv, clocked, to_next, wait_check  # noqa: F401 - adv is a fixture

GB = 1_000_000_000
READ_ONLY = {"/api/v1/search", "/api/v1/history", "/api/v1/indexer", "/api/v1/indexerstatus", "/api/v1/system/status"}


def nothing_but_reading(s: Stack) -> None:
    got = {r["path"] for r in s.mocks.requests("prowlarr")}
    assert got <= READ_ONLY and {r["method"] for r in s.mocks.requests("prowlarr")} <= {"GET"}, got


# ------------------------------------------------------------------------------------------------ P4: every answer


def same_name(w: Any, *, size: int, digest: str = "f" * 40, name: str = OURS) -> None:
    from arrjanitor_mocks.world import ProwlarrRelease

    w.prowlarr.indexer(SITE).releases.append(ProwlarrRelease(title=name, size=size, info_hash=digest))


def listed_in(n: int) -> Callable[[Any, str], None]:
    def change(w: Any, h: str) -> None:
        other_releases(w, n - 1)
        on_site(w, h)

    return change


CASES: dict[str, tuple[dict[str, Any], Callable[[Any, str], None], tuple[str, str | None]]] = {
    "found": ({}, lambda w, h: on_site(w, h), ("listed", None)),
    "found under another name": ({}, lambda w, h: on_site(w, h, title="Vanished Harbor 2018 Remux"), ("listed", None)),
    "found among 194": ({}, listed_in(194), ("listed", None)),
    "other releases only": ({}, lambda w, h: other_releases(w, 3), ("absent", None)),
    "same name, another hash": ({}, lambda w, h: same_name(w, size=GB), ("absent", None)),
    "no hashes, same name": ({"gives_hashes": False}, lambda w, h: same_name(w, size=7 * GB), ("maybe_listed", None)),
    "no hashes, same size": (
        {"gives_hashes": False},
        lambda w, h: same_name(w, size=int(GB * 1.004), name="Vanished Harbor 2018 720p"),
        ("maybe_listed", None),
    ),
    "no hashes, size 1 percent off": (
        {"gives_hashes": False},
        lambda w, h: same_name(w, size=int(GB * 1.01), name="Vanished Harbor 2018 720p"),
        ("absent", None),
    ),
    "nothing at all": ({}, lambda w, h: None, ("no_answer", "empty")),
    "only another title": (
        {},
        lambda w, h: other_releases(w, 3, title="The.Vanished.Harbor.Returns.2018"),
        ("no_answer", "empty"),
    ),
    "194 for 100": ({}, lambda w, h: other_releases(w, 194, res="1080p"), ("no_answer", "cut_off")),
    "exactly 100": ({}, lambda w, h: other_releases(w, 100, res="1080p"), ("no_answer", "cut_off")),
    "exactly 50": ({}, lambda w, h: other_releases(w, 50, res="1080p"), ("no_answer", "cut_off")),
    "exactly 25": ({}, lambda w, h: other_releases(w, 25, res="1080p"), ("no_answer", "cut_off")),
    "49": ({}, lambda w, h: other_releases(w, 49, res="1080p"), ("absent", None)),
    "alive, but the search misses it": (
        {},
        lambda w, h: (on_site(w, h, unsearchable=True), other_releases(w, 2)),
        ("absent", None),
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_what_the_site_says(stack, mocks_mod, case):
    options, change, want = CASES[case]
    w, (h,) = site(mocks_mod, **options)
    change(w, h)
    s, r = confirmed(stack, w)
    before = decided(s)
    run = next_day(s)
    assert checks(s, h)[:1] == [want], cand(s, h)["listing"]
    assert run["stats"]["listing_checks"] == 1 and run["stats"]["listing_no_answer"] == (want[0] == "no_answer"), run
    c = cand(s, h)
    code = {"absent": "listing_absent", "maybe_listed": "listing_maybe", "no_answer": "listing_no_answer"}.get(want[0])
    if want[0] == "listed":
        assert c["status"] == "waiting" and "unregistered_still_listed" in codes(c), c
        assert c["listing"]["contradicts"] is True
        s.api.post(f"/candidates/{c['id']}/approve", expect=409)
    else:
        assert decided(s) == before and code in codes(c) and c["listing"]["contradicts"] is False, c
        assert removes(s) == []
        approve(s, h)
    assert removes(s) == ([] if want[0] == "listed" else [(h, False)])
    nothing_but_reading(s)


def test_a_cut_list_is_asked_once_more_in_a_narrower_way(stack, mocks_mod):
    """The site shows 25 of 60. With the resolution added 10 are left, so the second list is complete."""
    w, (h,) = site(mocks_mod, page_size=25)
    other_releases(w, 50)
    other_releases(w, 10, res="1080p", start_at=50)
    s, _ = confirmed(stack, w)
    next_day(s)
    assert checks(s, h) == [("absent", None)]
    ours = [q for q in queries(s) if "vanished" in q.casefold()]
    assert len(ours) == 2 and len(ours[1]) > len(ours[0]), queries(s)


@pytest.mark.parametrize("there", [False, True])
def test_a_living_torrent_that_is_not_found_makes_missing_worthless(stack, mocks_mod, there):
    """The control: when the site does not show a torrent that surely exists, missing means nothing. Found is found."""
    w, (h,) = site(mocks_mod, listed=False)
    other_releases(w, 3)
    if there:
        on_site(w, h)
    s, _ = confirmed(stack, w)
    before = decided(s)
    next_day(s)
    assert len(asked(s)) <= 5, queries(s)
    if there:
        assert checks(s, h) == [("listed", None)] and cand(s, h)["status"] == "waiting"
    else:
        assert checks(s, h) == [("no_answer", "control_failed")] and decided(s) == before


def test_a_control_that_is_never_found_is_not_tried_for_ever(stack, mocks_mod):
    """The site's search misses the two newest working torrents and shows the other 38 (one in 24 is ordinary). The
    second opinion must not stay useless there."""
    w, (h,) = site(mocks_mod)
    other_releases(w, 3)
    for k in (0, 1):
        x = w.roles[living_name(k)]
        w.torrent("deluge", x).completed_at = w.anchor - timedelta(hours=2 + k)
        next(r for r in w.prowlarr.indexers[0].releases if r.info_hash == x).unsearchable = True
    s, _ = confirmed(stack, w)
    next_day(s)
    assert checks(s, h) == [("no_answer", "control_failed")]
    for _ in range(3):
        next_day(s)
    assert ("absent", None) in checks(s, h), (checks(s, h), queries(s))


# ---------------------------------------------------------------------------------- P1: a failure changes nothing


def fault(mode: str, **kw: Any) -> Callable[[Stack], None]:
    return lambda s: s.mocks.set_fault("prowlarr", mode, **kw)


def indexer(**fields: Any) -> Callable[[Stack], None]:
    def change(s: Stack) -> None:
        with world(s) as w:
            for k, v in fields.items():
                setattr(w.prowlarr.indexer(SITE), k, v)

    return change


def stopped(s: Stack) -> None:
    s.mocks._servers["prowlarr"].stop()


# name -> (what happens, causes that are true for it, Prowlarr itself is at fault)
FAILURES: dict[str, tuple[Callable[[Stack], None], set[str], bool]] = {
    "stopped": (stopped, {"failed"}, True),
    "http 500": (fault("http500"), {"failed"}, True),
    "half an answer": (fault("bad_json"), {"failed"}, True),
    "wrong key": (fault("auth"), {"failed"}, True),
    "too slow": (fault("timeout", delay_s=5), {"failed"}, True),
    "search too slow": (fault("timeout", paths=["/api/v1/search"], delay_s=5), {"failed", "indexer_down"}, True),
    "search 500": (fault("http500", paths=["/api/v1/search"]), {"failed", "indexer_down"}, True),
    "history 500": (fault("http500", paths=["/api/v1/history"]), {"failed", "indexer_down"}, True),
    "hidden http error": (indexer(failure="http_error"), {"indexer_down"}, False),
    "hidden unreadable page": (indexer(failure="unreadable"), {"indexer_down"}, False),
    # a refused login and a used up limit of Prowlarr leave the same trace: none
    "hidden refused login": (indexer(failure="silent"), {"indexer_down", "limit"}, False),
    "query limit of Prowlarr": (indexer(query_limit=0), {"indexer_down", "limit"}, False),
    "indexer blocked": (indexer(blocked=True), {"indexer_down"}, False),
    "indexer switched off": (indexer(enabled=False), {"indexer_down", "no_indexer"}, False),
}


@pytest.mark.parametrize("how", FAILURES)
def test_a_failure_changes_nothing_and_stops_nothing(stack, mocks_mod, how):
    """Every way to fail, in a run that also has something to remove: the run succeeds, removes it, and decides about
    the unregistered torrent as without Prowlarr."""
    change, causes, whole = FAILURES[how]
    w, (h,) = site(mocks_mod)
    other_releases(w, 3)
    s, r = confirmed(stack, w, timeout_s=1)
    before = decided(s)
    change(s)
    age(s, DAY + HOUR)
    s.settings(mode="auto")
    began = time.monotonic()
    run = s.scan()  # "partial" would fail here
    took = time.monotonic() - began
    assert run["error"] is None and run["stats"].get("source_errors", []) == [], run
    assert removes(s) == [(r["original"], True)], run
    after = decided(s)
    assert after[h] == before[h], (before[h], after[h])
    assert "listing_absent" not in codes(cand(s, h)) and took < 60
    got = checks(s, h)
    assert all(v == "no_answer" and c in causes for v, c in got), got
    shown = s.api.get("/dashboard")["prowlarr_error"]
    if whole:
        assert run["stats"]["prowlarr_error"] and shown and ask(s, "GET", "/prowlarr")["last_error"], run["stats"]
    else:
        assert got or pair(s)["problem"], "the owner can see that this indexer does not answer"
    approve(s, h)
    assert removes(s) == [(r["original"], True), (h, False)]
    only_removals(s)


def test_it_works_again_after_a_failure(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    other_releases(w, 3)
    s, _ = confirmed(stack, w)
    s.mocks.set_fault("prowlarr", "http500")
    next_day(s)
    assert s.api.get("/dashboard")["prowlarr_error"]
    s.mocks.set_fault("prowlarr", None)
    run = next_day(s)
    assert checks(s, h)[0] == ("absent", None) and run["stats"]["prowlarr_error"] is None
    assert s.api.get("/dashboard")["prowlarr_error"] is None
    assert ask(s, "GET", "/prowlarr")["last_error"] is None


def test_a_very_slow_prowlarr_gets_two_minutes_and_locks_nothing(stack, mocks_mod):
    """Every search takes 50 s and the owner allows 300 s per request. The step still ends after 120 s, and meanwhile
    the app can be used: a login, which writes to the database, works at once, so no transaction is open."""
    w, dead = site(
        mocks_mod, dead=tuple(f"Lost.{x}.2018.1080p.BluRay-GRP" for x in ("Anchor", "Bridge", "Castle", "Dune"))
    )
    s, r = confirmed(stack, w, timeout_s=300)
    s.settings(mode="auto")
    s.mocks.set_fault("prowlarr", "slow", paths=["/api/v1/search"], delay_s=50)
    age(s, DAY + HOUR)
    began = time.monotonic()
    run_id = s.api.post("/runs", {"dry_run": False}, expect=202)["id"]
    slowest = 0.0
    while s.api.get(f"/runs/{run_id}")["status"] == "running":
        if asked(s):
            t = time.monotonic()
            s.api.post("/auth/login", ADMIN)  # writes, and changes nothing the run depends on
            s.api.http.cookies.clear()
            slowest = max(slowest, time.monotonic() - t)
        assert time.monotonic() - began < 200, "the step has no end"
        time.sleep(1)
    took = time.monotonic() - began
    assert s.api.get(f"/runs/{run_id}")["status"] == "succeeded" and removes(s) == [(r["original"], True)]
    assert took < 120 + 35 and slowest < 3, (took, slowest)
    s.scan()
    assert sum(bool(checks(s, h)) for h in dead) < 4, "not all could be reached"


def test_a_stop_while_prowlarr_hangs(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    s, _ = confirmed(stack, w, timeout_s=300)
    s.mocks.set_fault("prowlarr", "slow", paths=["/api/v1/search"], delay_s=60)
    age(s, DAY + HOUR)
    s.api.post("/runs", {"dry_run": False}, expect=202)
    while not asked(s):
        time.sleep(0.2)
    s.backend.stop()  # terminates; kills after 10 s, as Docker does (with a hanging client it is the same since rc.1)
    s.backend.start()
    assert s.api.page("/runs")[0]["status"] == "succeeded", "everything but the searches was done and stored"
    s.mocks.set_fault("prowlarr", None)
    s.scan()
    assert checks(s, h) == [("no_answer", "empty")]


# -------------------------------------------------------------------------------------- P3: what is asked, and when


def test_only_the_title_of_dead_torrents_and_one_control_go_out(stack, mocks_mod):
    w, (a, b) = site(mocks_mod, dead=(OURS, "Lost.Signal.S02E05.1080p.WEB.H264-GRP"))
    s, _ = confirmed(stack, w)
    next_day(s)
    got = [q.casefold() for q in queries(s)]
    ours = [q for q in got if "vanished" in q or "signal" in q]
    assert len(got) - len(ours) == 1, got
    words = {x for q in ours for x in re.findall(r"\w+", q)}
    assert words <= {"vanished", "harbor", "2018", "lost", "signal", "s02", "s02e05", "1080p"}, got
    assert not any(h in str(s.mocks.requests("prowlarr")).lower() for h in (a, b)), "no hash goes out"
    assert not any("apikey" in str(r["query"]).lower() for r in s.mocks.requests("prowlarr"))
    nothing_but_reading(s)
    n = len(asked(s))
    s.scan()
    next_day(s, 20 * HOUR)
    assert len(asked(s)) == n, "not again within 24 hours"


def test_no_search_before_it_matters(stack, mocks_mod):
    """Not in the first scan, not over a day before the time is over, not in a dry run, not when a source failed."""
    w, (h,) = site(mocks_mod)
    s, _ = begin(stack, w, unregistered_min_scans=2, unregistered_min_hours=72)
    s.scan()
    connect(s)
    next_day(s, DAY)  # 48 hours to go
    assert asked(s) == []
    age(s, DAY + HOUR)
    s.scan(dry_run=True)
    s.mocks.set_fault("radarr", "http500")
    s.scan(expect_status="partial")
    s.mocks.set_fault("radarr", None)
    assert asked(s) == []
    s.scan()
    s.scan()
    assert checks(s, h) and cand(s, h)["status"] == "waiting"


@pytest.mark.parametrize("limit", [2, 3])
def test_searches_per_day(stack, mocks_mod, limit):
    """The limit counts everything, the control too, over several scans and a restart. Who was not reached comes first
    the next day. (4 of 52: more would be a burst, 5.7 U5.)"""
    dead = tuple(f"Lost.{x}.2018.1080p.BluRay-GRP" for x in ("Anchor", "Bridge", "Castle", "Dune"))
    w, hashes = site(mocks_mod, dead=dead, living=48)
    s, _ = confirmed(stack, w, searches_per_day=limit)
    for _ in range(3):
        s.scan()
    s.backend.stop()
    s.backend.start()
    s.scan()
    assert len(asked(s)) == limit, queries(s)
    (i,) = [x for x in ask(s, "GET", "/prowlarr/indexers") if x["name"] == SITE]
    assert i["searches_24h"] == limit
    done = {h for h in hashes if checks(s, h)}
    assert len(done) == limit - 1 and all(cand(s, h)["listing"] is None for h in set(hashes) - done)
    s.api.post(f"/prowlarr/pairs/{HOST}/test", {"indexer_id": i["id"]}, expect=409)
    assert len(asked(s)) == limit
    next_day(s)
    s.scan()
    assert len(asked(s)) == 2 * limit
    now = {h for h in hashes if checks(s, h)}
    assert len(now) == min(4, 2 * (limit - 1)) and all(len(checks(s, h)) == 1 for h in now), "never asked ones first"


def test_two_scans_at_once_do_not_double_the_searches(stack, mocks_mod):
    w, dead = site(mocks_mod, dead=tuple(f"Lost.{x}.2018.1080p.BluRay-GRP" for x in ("Anchor", "Bridge", "Castle")))
    s, _ = confirmed(stack, w)
    s.mocks.set_fault("prowlarr", "slow", paths=["/api/v1/search"], delay_s=1)
    first = s.api.post("/runs", {"dry_run": False}, expect=202)["id"]
    s.api.post("/runs", {"dry_run": False}, expect={202, 409})
    s.wait_run(first)
    s.scan()
    got = queries(s)
    assert len(got) == len(set(got)), got


# ------------------------------------------------------------------------------------------- P5: "found" holds back


@pytest.fixture
def listed(stack, mocks_mod):
    """OURS is unregistered according to its tracker and shown by the tracker's site; found by the last scan."""
    w, (h,) = site(mocks_mod)
    on_site(w, h)
    other_releases(w, 2)
    s, r = confirmed(stack, w)
    assert cand(s, h)["status"] == "pending_approval"
    next_day(s)
    assert cand(s, h)["status"] == "waiting" and checks(s, h) == [("listed", None)], cand(s, h)
    return s, h


def delist(s: Stack, h: str) -> None:
    def change(w: Any) -> None:
        i = w.prowlarr.indexer(SITE)
        i.releases = [r for r in i.releases if r.info_hash.lower() != h]

    release(s, change)


def test_found_withdraws_an_approval_in_advance(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    on_site(w, h)
    s, _ = begin(stack, w, unregistered_min_scans=2, unregistered_min_hours=48)
    s.scan()
    connect(s)
    in_advance(s, h)
    next_day(s, 30 * HOUR)
    c = cand(s, h)
    assert c["advance_approval"] is None and c["approval_revoked"]["cause"] == "still_listed", c
    (entry,) = s.audit(event="approval_withdrawn", hash=h)
    assert entry["details"]["cause"] == "still_listed"
    next_day(s)
    assert c["status"] == "waiting" and removes(s) == []
    assert len(s.audit(event="listing_contradiction", hash=h)) == 1


@clocked
def test_found_before_the_daily_check(adv, mocks_mod, clock):  # noqa: F811
    """Approved in advance and ready on the day. An ordinary scan before the check asked and found it."""
    w, (h,) = site(mocks_mod)
    on_site(w, h)
    other = unseeded(w, "Control Film", new=30 * DAY)
    s, _ = adv(w)
    turn_on(s, {}, unregistered_min_scans=2, unregistered_min_hours=6)
    s.scan()
    in_advance(s, h, other)
    connect(s)
    s.scan()
    assert checks(s, h)[:1] == [("listed", None)], cand(s, h)["listing"]
    make_ready(s, other)
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [(other, True)]
    assert cand(s, h)["approval_revoked"]["cause"] == "still_listed", cand(s, h)


def test_found_counts_for_an_approval_right_after_the_search(stack, mocks_mod):
    """The answer came at the end of the run, and the candidate still looks ready. An approval given now is refused, and
    the next run holds the torrent back."""
    w, (h,) = site(mocks_mod)
    on_site(w, h)
    s, _ = confirmed(stack, w)
    age(s, DAY + HOUR)
    s.scan()
    assert checks(s, h) == [("listed", None)]
    i = cand(s, h)["id"]
    for path, body in ((f"/candidates/{i}/approve", None), ("/candidates/bulk", {"ids": [i], "verb": "approve"})):
        r = s.api.http.post(path, json=body, headers={"X-Api-Key": s.api.api_key})
        assert (r.status_code == 409 and "still_listed" in r.text) or not r.json().get("apply_run_id"), r.text
    assert removes(s) == [] and cand(s, h)["status"] == "pending_approval"
    s.scan()
    assert removes(s) == [] and cand(s, h)["status"] == "waiting", cand(s, h)


def test_no_pair_test_during_a_run(stack, mocks_mod):
    """It would search between the reading of the library and the removals."""
    w, _ = site(mocks_mod)
    s, _ = confirmed(stack, w)
    i = pair(s)["indexer_id"]
    s.mocks.set_fault("radarr", "slow", delay_s=3)
    run = s.api.post("/runs", {"dry_run": False}, expect=202)["id"]
    s.api.post(f"/prowlarr/pairs/{HOST}/test", {"indexer_id": i}, expect=409)
    s.wait_run(run)


def test_found_can_be_forced(listed):
    s, h = listed
    set_torrent(s, h, seeding_time_s=5 * 86400, ratio=0.1)  # its rule asks for 14 days or ratio 1
    s.scan()
    p = preview(s, h)
    (item,) = p["items"]
    assert "unregistered_still_listed" in {o["code"] for o in item["overrides"]} and item["blockers"] == [], p
    assert item["hit_and_run"] is True and p["warnings"], "the tracker may still count it"
    assert confirm(s, p["token"])["status"] == "done" and removes(s) == [(h, False)]


def test_found_after_the_preview_refuses_the_forced_removal(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    other_releases(w, 2)
    s, _ = confirmed(stack, w)
    next_day(s)
    p = preview(s, h)
    release(s, lambda w: on_site(w, h))
    next_day(s)
    assert cand(s, h)["listing"]["contradicts"] is True
    s.api.post("/candidates/force", {"token": p["token"]}, expect=409)  # refused at once: a newer scan knows better
    assert removes(s) == []


def test_found_ends_with_a_later_answer(listed):
    s, h = listed
    delist(s, h)
    s.scan()
    assert cand(s, h)["status"] == "waiting", "nobody asked again yet"
    next_day(s)
    c = cand(s, h)
    assert checks(s, h)[:2] == [("absent", None), ("listed", None)] and c["status"] == "pending_approval", c
    assert len(s.audit(event="listing_contradiction", hash=h)) == 2, "begin and end"
    approve(s, h)
    assert removes(s) == [(h, False)]


def test_found_lasts_seven_days_when_nobody_answers(listed):
    s, h = listed
    s.mocks.set_fault("prowlarr", "http500")
    next_day(s, 3 * DAY)
    assert cand(s, h)["status"] == "waiting" and "unregistered_still_listed" in codes(cand(s, h))
    next_day(s, 4 * DAY + HOUR)
    assert cand(s, h)["status"] == "pending_approval", cand(s, h)


@pytest.mark.parametrize("how", ["deleted", "switched off"])
def test_without_prowlarr_nothing_is_held(listed, how):
    s, h = listed
    n = len(s.mocks.requests("prowlarr"))
    if how == "deleted":
        ask(s, "DELETE", "/prowlarr")
        assert s.api.get("/prowlarr") is None
    else:
        me = ask(s, "GET", "/prowlarr")
        keep = {k: me[k] for k in ("url", "api_key", "verify_tls", "timeout_s", "searches_per_day")}
        ask(s, "PUT", "/prowlarr", {**keep, "enabled": False})
    next_day(s)
    c = cand(s, h)
    assert c["status"] == "pending_approval" and not {x for x in codes(c) if x.startswith("listing")}, c
    assert len(s.mocks.requests("prowlarr")) == n
    if how == "deleted":
        connect(s, pair=False)
        assert all(p["state"] in ("none", "suggested") for p in ask(s, "GET", "/prowlarr/pairs")), "pairs are forgotten"


def test_a_new_streak_starts_without_evidence(listed):
    s, h = listed
    tracker(s, h, "Announce OK")
    s.scan()
    tracker(s, h, UNREGISTERED)
    s.scan()
    c = cand(s, h)
    assert c["listing"] is None or c["listing"]["checks"] == [], c
    assert "unregistered_still_listed" not in codes(c)


def test_a_replaced_torrent_is_not_looked_up(stack, mocks_mod):
    """U9: ready as replaced. What Prowlarr could say about "unregistered" does not matter, so it is not asked."""
    w, _ = site(mocks_mod, host=HOST)
    a = w.roles["original"]
    company(w, TRACKER_A)
    w.set_tracker_status("deluge", a, UNREGISTERED)
    on_site(w, a)
    s, _ = confirmed(stack, w)
    ask(s, "PUT", f"/prowlarr/pairs/{TRACKER_A}", {"indexer_id": 1})
    s.settings(mode="auto")
    next_day(s)
    assert removes(s) == [(a, True)] and not any("amber" in q.casefold() for q in queries(s)), queries(s)


# ------------------------------------------------------------------------------------------------ P2: pairs, the key


def pair(s: Stack, host: str = HOST) -> dict[str, Any]:
    return next(p for p in ask(s, "GET", "/prowlarr/pairs") if p["tracker_host"] == host)


def test_a_suggestion_is_not_used(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    on_site(w, h)
    s, _ = confirmed(stack, w, pair=False)
    assert pair(s)["state"] == "suggested" and pair(s)["indexer_name"] == SITE, pair(s)
    next_day(s)
    assert asked(s) == [] and cand(s, h)["status"] == "pending_approval"
    out = ask(s, "PUT", f"/prowlarr/pairs/{HOST}", {"indexer_id": None})
    assert out["state"] == "none" and pair(s)["state"] == "none", "declined, and not suggested again"


def test_the_test_button_proves_a_pair(stack, mocks_mod):
    w, _ = site(mocks_mod)
    s, _ = confirmed(stack, w)
    out = ask(s, "POST", f"/prowlarr/pairs/{HOST}/test", {"indexer_id": pair(s)["indexer_id"]})
    assert out["ok"] is True and out["by_hash"] is True and pair(s)["state"] == "proven", (out, pair(s))
    assert not any("vanished" in q.casefold() for q in queries(s))


def test_an_indexer_that_is_gone(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    s, _ = confirmed(stack, w)
    before = decided(s)
    release(s, lambda w: w.prowlarr.indexers.clear())
    next_day(s)
    assert checks(s, h) == [("no_answer", "no_indexer")] and decided(s) == before and asked(s) == []
    assert pair(s)["problem"] and pair(s)["indexer_name"] == SITE


def test_the_key_stays_inside(stack, mocks_mod):
    w, (h,) = site(mocks_mod)
    from arrjanitor_mocks.prowlarr_app import PLANTED

    on_site(w, h)
    s, _ = confirmed(stack, w)
    key = s.mocks.world.prowlarr.api_key
    next_day(s)
    s.mocks.set_fault("prowlarr", "auth")
    next_day(s)
    me = ask(s, "GET", "/prowlarr")
    assert me["api_key"] == "********"
    body = {k: me[k] for k in ("url", "api_key", "verify_tls", "timeout_s", "searches_per_day")}
    other = {**body, "url": "http://127.0.0.1:9"}
    for method, path in (("PUT", "/prowlarr"), ("POST", "/prowlarr/test")):
        r = s.api.http.request(method, path, json=other, headers={"X-Api-Key": s.api.api_key})
        assert r.status_code in (400, 409, 422), f"the stored key must not go to another address: {r.text}"
    s.mocks.set_fault("prowlarr", None)
    assert ask(s, "POST", "/prowlarr/test", body)["ok"] is True, "with the stored key"
    shown = str([s.api.get(p) for p in ("/prowlarr", "/prowlarr/indexers", "/prowlarr/pairs", "/dashboard")])
    shown += str(s.api.page("/audit", include_dry_run="true")) + str(s.api.page("/runs")) + str(s.candidates())
    raw = b"".join(p.read_bytes() for p in s.backend.config_dir.rglob("arrjanitor.db*")).decode("latin-1")
    for secret in (key, *PLANTED):
        assert secret not in shown + s.backend.log_text(), secret
        assert secret == key or secret not in raw, secret


@pytest.mark.parametrize("url", ["http://169.254.169.254", "file:///etc/passwd", "http://user:pw@127.0.0.1:9696"])
def test_addresses_that_are_refused(stack, mocks_mod, url):
    w, _ = site(mocks_mod)
    s, _ = begin(stack, w)
    connect(s, pair=False)
    body = {"url": url, "api_key": "x" * 32}
    for method, path in (("PUT", "/prowlarr"), ("POST", "/prowlarr/test")):
        r = s.api.http.request(method, path, json=body, headers={"X-Api-Key": s.api.api_key})
        assert r.status_code in (400, 409, 422) or r.json().get("ok") is False, r.text
    assert ask(s, "GET", "/prowlarr")["url"] == s.mocks.url("prowlarr")


# ------------------------------------------------------------------------------------------------ 5.10: Show only


def twice_absent(stack: Any, mocks_mod: Any, mode: str, **kw: Any) -> tuple[Stack, dict[str, str], str]:
    w, (h,) = site(mocks_mod, **kw)
    other_releases(w, 3)
    s, r = confirmed(stack, w)
    switch(s, unregistered_auto="show_only", mode=mode)
    s.scan()
    s.scan()
    assert checks(s, h) == [("absent", None)], cand(s, h)["listing"]
    auto = cand(s, h)["auto_removal"]
    assert auto["ready"] is False and [x["code"] for x in auto["reasons"]] == ["auto_not_confirmed"], auto
    return s, r, h


@pytest.mark.parametrize("mode", ["report", "manual", "auto"])
def test_show_only_removes_nothing(stack, mocks_mod, mode):
    s, r, h = twice_absent(stack, mocks_mod, mode)
    before = decided(s)
    next_day(s)
    x = cand(s, h)["auto_removal"]
    assert x["ready"] is True and x["reasons"] == [] and x["message"] and x["since"], x
    assert s.scan()["stats"]["would_remove"] == 1 and s.api.get("/dashboard")["would_remove"] == 1
    for _ in range(2):
        next_day(s, 6 * HOUR)
    assert len(s.audit(event="would_remove", hash=h)) == 1, "once per streak"
    assert decided(s)[h] == before[h] and cand(s, h)["requires_approval"] is True
    assert removes(s) == ([(r["original"], True)] if mode == "auto" else [])
    if mode != "report":
        approve(s, h)
        assert (h, False) in removes(s)


@clocked
@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_show_only_and_the_daily_check(adv, mocks_mod, clock, mode):  # noqa: F811
    """The check removes what was approved in advance (``late``), not what "would be removed"."""
    w, (h,) = site(mocks_mod)
    other_releases(w, 3)
    late = lone(w, "late", name="Lost.Anchor.2018.1080p.BluRay-GRP", host=HOST, company_size=0, status="Announce OK")
    s, r = adv(w)
    turn_on(s, {})
    connect(s)
    switch(s, unregistered_auto="show_only")
    settle(s)
    next_day(s)
    assert cand(s, h)["auto_removal"]["ready"] is True, cand(s, h)
    s.settings(mode=mode)
    tracker(s, late, UNREGISTERED)
    s.scan()
    in_advance(s, late)
    to_next(s, clock)
    wait_check(s, 1)
    got = dict(removes(s))
    assert late in got and h not in got and set(got) <= {late, r["original"]}, got
    assert cand(s, h)["status"] == "pending_approval"


def test_the_automatic_removal_is_not_offered(stack, mocks_mod):
    w, _ = site(mocks_mod)
    s, _ = begin(stack, w)
    connect(s, pair=False)
    s.api.patch("/settings", {"unregistered_auto": "on"}, expect=422)
    assert s.api.get("/settings")["unregistered_auto"] == "off"


def test_not_ready_and_why(stack, mocks_mod):
    """Found between two absences, and later down: never "would be removed" without two fresh absences."""
    s, _, h = twice_absent(stack, mocks_mod, "manual")
    release(s, lambda w: on_site(w, h))
    next_day(s)
    delist(s, h)
    next_day(s)
    x = cand(s, h)["auto_removal"]
    assert x["ready"] is False and "auto_not_confirmed" in [c["code"] for c in x["reasons"]], x
    next_day(s)
    assert s.scan()["stats"]["would_remove"] == 1
    s.mocks.set_fault("prowlarr", "http500")
    next_day(s, 8 * DAY)
    x = cand(s, h)["auto_removal"]
    assert x["ready"] is False and "auto_not_confirmed" in [c["code"] for c in x["reasons"]], x
    assert s.api.get("/dashboard")["would_remove"] == 0


def test_show_only_needs_a_tracker_that_works(stack, mocks_mod):
    """Four other torrents work there: once the hold of 5.7 is over it is offered, but automatic mode would ask."""
    w, (h,) = site(mocks_mod, living=4)
    other_releases(w, 3)
    s, _ = begin(stack, w)
    s.scan()
    connect(s)
    switch(s, unregistered_auto="show_only", outage_hold_expires=True, outage_hold_days=8)
    settle(s, 9 * DAY)
    next_day(s)
    next_day(s)
    x = cand(s, h)["auto_removal"]
    assert x["ready"] is False and "auto_few_others" in [c["code"] for c in x["reasons"]], cand(s, h)


def test_with_prowlarr_silent_everything_is_as_without(stack, mocks_mod):
    """Random-looking library, all 2.1 settings that need Prowlarr on, Prowlarr dead: same decisions, same removals."""
    w = scenario(mocks_mod, "unregistered_wordings")
    if not hasattr(w, "add_prowlarr"):
        missing("mock Prowlarr")
    w.add_prowlarr().add_indexer(SITE)
    s, _ = start(stack, w, mode="manual")
    turn_on(s, {})
    settle(s)
    before = decided(s)
    connect(s, pair=False)
    hosts = [p["tracker_host"] for p in ask(s, "GET", "/prowlarr/pairs")]
    for host in hosts:
        ask(s, "PUT", f"/prowlarr/pairs/{host}", {"indexer_id": 1})
    switch(s, unregistered_auto="show_only")
    stopped(s)
    run = next_day(s, timedelta(minutes=1))
    assert before and decided(s) == before and run["status"] == "succeeded" and removes(s) == []


def test_owner_actions_during_the_searches(stack, mocks_mod):
    """Skipping and excluding while the run waits for Prowlarr: the owner's word counts."""
    w, (a, b) = site(mocks_mod, dead=(OURS, "Lost.Anchor.2018.1080p.BluRay-GRP"))
    on_site(w, a)
    s, _ = confirmed(stack, w)
    s.mocks.set_fault("prowlarr", "slow", paths=["/api/v1/search"], delay_s=3)
    run = s.api.post("/runs", {"dry_run": False}, expect=202)["id"]
    while not asked(s):
        time.sleep(0.1)
    ids = {h: cand(s, h)["id"] for h in (a, b)}
    t = threading.Thread(target=lambda: s.api.post(f"/candidates/{ids[a]}/skip", expect={200, 409}))
    t.start()
    t.join(5)
    assert not t.is_alive(), "the owner has to wait for Prowlarr"
    skipped = cand(s, a)["status"] == "skipped"
    s.wait_run(run)
    s.scan()
    assert not skipped or cand(s, a)["status"] == "skipped", cand(s, a)
    assert removes(s) == []


# ------------------------------------------------------------- 5.10 A2: the record from which the owner decides on "on"


def record(s: Stack, h: str) -> dict[str, Any]:
    page = ask(s, "GET", "/unregistered/would-remove")
    (row,) = [x for x in page["items"] if x["hash"] == h]
    assert page["wrong"] == page["totals"]["working_again"] and sum(page["totals"].values()) == page["total"], page
    return row


@pytest.fixture
def recorded(stack, mocks_mod):
    """``Show only`` has recorded OURS in manual mode."""
    s, _, h = twice_absent(stack, mocks_mod, "manual")
    assert ask(s, "GET", "/unregistered/would-remove")["total"] == 0, "absent once is not enough"
    next_day(s)
    x = record(s, h)
    assert x["outcome"] == "still_deleted" and len(x["evidence"]) == 2 and x["tracker_host"] == HOST, x
    return s, h


def test_the_record_shows_when_the_removal_would_have_been_wrong(recorded):
    """Unregistered, then accepted again: the one thing the owner must know before he trusts the automatic path. It
    stays, also when the torrent is deleted later or leaves the client."""
    s, h = recorded
    tracker(s, h, "Error: Connection timed out")
    s.scan()
    assert record(s, h)["outcome"] == "still_deleted", "no answer proves nothing"
    tracker(s, h, "Announce OK")
    s.scan()
    assert record(s, h)["outcome"] == "working_again"
    assert s.api.get("/dashboard")["would_remove_wrong"] == 1
    failed = [a for a in s.audit(event="would_remove", hash=h) if a["result"] == "failed"]
    assert len(failed) == 1
    tracker(s, h, UNREGISTERED)
    settle(s)
    next_day(s)
    take_out(s, h)
    s.scan()
    s.scan()
    assert record(s, h)["outcome"] == "working_again" and removes(s) == []
    assert len([a for a in s.audit(event="would_remove", hash=h) if a["result"] == "failed"]) == 1


@pytest.mark.parametrize("how", ["approved", "by hand", "listed again", "client down"])
def test_what_became_of_a_recorded_one(recorded, how):
    s, h = recorded
    want = {"approved": "removed", "by hand": "left_client", "listed again": "listed_again"}.get(how, "still_deleted")
    if how == "approved":
        approve(s, h)
    elif how == "by hand":
        take_out(s, h)
    elif how == "listed again":
        release(s, lambda w: on_site(w, h))
    else:
        s.mocks.set_fault("deluge", "http500")
        s.scan(expect_status="partial")
        s.mocks.set_fault("deluge", None)
    next_day(s, 7 * DAY)
    s.scan()
    assert record(s, h)["outcome"] == want, record(s, h)
    assert s.api.get("/dashboard")["would_remove_wrong"] == 0
    assert removes(s) == ([(h, False)] if how == "approved" else [])


def test_two_trackers_on_one_indexer_have_a_control_each(stack, mocks_mod):
    """The second tracker was paired with the wrong site by mistake. A working torrent of the FIRST tracker is found
    there; that must not make "not found" count for the second one's torrents."""
    other = "announce.elsewhere.example"
    w, (h,) = site(mocks_mod)
    mine = "Lost.Anchor.2018.1080p.BluRay-GRP"
    x = lone(w, "other", name=mine, host=other)
    other_releases(w, 3)
    other_releases(w, 3, title="Lost.Anchor.2018", start_at=10)
    s, _ = confirmed(stack, w)
    ask(s, "PUT", f"/prowlarr/pairs/{other}", {"indexer_id": pair(s)["indexer_id"]})
    next_day(s)
    assert checks(s, h) == [("absent", None)]
    got = checks(s, x)[:1]
    assert got in ([], [("no_answer", "control_failed")]), got


@clocked
@pytest.mark.parametrize("kind", ["scan", "daily"])
def test_the_library_changes_while_prowlarr_is_asked(adv, mocks_mod, clock, kind):  # noqa: F811
    """Searches that take a while. Meanwhile Radarr imports the old release of a film again that this run
    removes. Everything must have been removed before: nothing is removed on what was read before a search. (Apply and
    forced runs never search: test_removal_window.)"""
    w, _ = site(mocks_mod)
    film = unseeded(w, "Birch Harbor", new=30 * DAY)
    s, r = adv(w)
    turn_on(s, {})
    settle(s)
    connect(s)
    in_advance(s, film)
    s.mocks.set_fault("prowlarr", "slow", paths=["/api/v1/search"], delay_s=6)
    age(s, DAY + HOUR)
    n = len(s.api.page("/runs"))
    h, title = (r["original"], "Amber Coast") if kind == "scan" else (film, "Birch Harbor")
    if kind == "scan":
        s.settings(mode="auto")
        s.api.post("/runs", {"dry_run": False}, expect=202)
    else:
        make_ready(s, film)
        to_next(s, clock)
    while not asked(s):
        time.sleep(0.1)
    before = removes(s)
    with world(s) as live:
        m = next(m for m in live.instances["radarr"].movies if m.title == title)
        live.import_("radarr", h, m.id)
    run = s.api.page("/runs")[0]
    assert run["status"] == "running" and len(s.api.page("/runs")) == n + 1, run
    s.wait_run(run["id"])
    assert before == removes(s) == [(h, True)], (before, removes(s))


@pytest.mark.parametrize("n", [1, 14, 30])
def test_the_same_answer_two_days_in_a_row(stack, mocks_mod, n):
    """A complete list has the same length again the next day. That is no sign of a cut."""
    w, (h,) = site(mocks_mod)
    other_releases(w, n, res="1080p")
    s, _ = confirmed(stack, w)
    switch(s, unregistered_auto="show_only")
    next_day(s)
    assert checks(s, h) == [("absent", None)]
    next_day(s)
    assert checks(s, h) == [("absent", None)] * 2 and cand(s, h)["auto_removal"]["ready"] is True, cand(s, h)


@clocked
def test_approved_in_advance_after_the_site_was_asked(adv, mocks_mod, clock):  # noqa: F811
    """Found at the end of the last scan. The candidate does not show it yet, the owner approves in advance, and the
    daily check is the next run."""
    w, (h,) = site(mocks_mod)
    on_site(w, h)
    other = unseeded(w, "Control Film", new=30 * DAY)
    s, _ = adv(w)
    turn_on(s, {}, unregistered_min_scans=2, unregistered_min_hours=12)
    s.scan()
    connect(s)
    s.scan()
    assert checks(s, h) == [("listed", None)] and cand(s, h)["status"] == "waiting"
    s.api.post(f"/candidates/{cand(s, h)['id']}/approve", {"in_advance": True}, expect={200, 409})
    in_advance(s, other)
    make_ready(s, other)
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [(other, True)] and cand(s, h)["advance_approval"] is None, cand(s, h)
