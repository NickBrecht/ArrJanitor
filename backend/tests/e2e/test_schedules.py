"""E2E: the recheck between two full scans and the one full scan a day (SPEC 7.1), with a moving clock.

A recheck looks at what is known already. It asks the download clients and nobody else, and it never removes anything,
in any mode, whatever is approved. ``Timeline`` records who was asked."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from .gap import Timeline
from .harness import Clock, Stack
from .safety import (
    DAY,
    HOUR,
    UNREGISTERED,
    base,
    cand,
    codes,
    in_advance,
    lone,
    make_ready,
    movie,
    offline_db,
    put_back,
    removes,
    set_client,
    set_torrent,
    start,
    take_out,
    tracker,
    turn_on,
    unseeded,
    world,
)
from .second_opinion import HOST, asked, connect, missing, other_releases, site, switch
from .test_daily_check import POLL, clocked, zoned_env  # noqa: F401 - zoned_env is a fixture

MIN = timedelta(minutes=1)


@pytest.fixture
def both(stack) -> Callable[..., tuple[Stack, dict[str, str]]]:
    """``both(world, **settings)``: one full scan done by hand, then both schedules on, as after a new installation."""

    def make(w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
        s, r = start(stack, w, mode="manual")
        if "recheck_enabled" not in s.api.get("/settings"):
            missing("recheck")
        s.settings(daily_check_time="23:59")  # as in ``adv``: the times of today that are over count as handled
        s.settings(daily_check_time="04:00")
        s.scan()
        s.settings(full_scan_daily=True, recheck_enabled=True, **settings)
        return s, r

    return make


def runs(s: Stack, trigger: str) -> list[dict[str, Any]]:
    return [x for x in reversed(s.api.page("/runs")) if x["trigger"] == trigger]


def wait_nth(s: Stack, trigger: str, n: int) -> dict[str, Any]:
    deadline = time.monotonic() + 3 * POLL + 10
    while len(runs(s, trigger)) < n:
        assert time.monotonic() < deadline, (
            trigger,
            n,
            s.api.get("/dashboard")["next_recheck_at"],
            s.api.page("/runs"),
        )
        time.sleep(0.5)
    return s.wait_run(runs(s, trigger)[n - 1]["id"])


def when(s: Stack, field: str) -> datetime:
    return datetime.fromisoformat(s.api.get("/dashboard")[field])


def recheck(s: Stack, clock: Clock, *, status: str = "succeeded") -> dict[str, Any]:
    """Move to the next recheck and wait for it. The clock never passes a daily scan on the way."""
    n = len(runs(s, "recheck"))
    at, full = when(s, "next_recheck_at"), when(s, "next_run_at")
    assert at < full, (at, full)
    clock.set(max(at, clock.now()) + timedelta(seconds=2))
    run = wait_nth(s, "recheck", n + 1)
    assert run["status"] == status, run
    return run


def full(s: Stack, clock: Clock) -> dict[str, Any]:
    n = len(runs(s, "daily_check"))
    clock.set(when(s, "next_run_at") + timedelta(seconds=2))
    return wait_nth(s, "daily_check", n + 1)


def quiet(s: Stack) -> dict[str, int]:
    """Two looks of the scheduler later nothing has started; returns the number of runs by trigger."""
    before = s.api.get("/runs")["total"]
    time.sleep(2 * POLL + 3)
    assert s.api.get("/runs")["total"] == before, s.api.page("/runs")[:3]
    out: dict[str, int] = {}
    for x in s.api.page("/runs"):
        out[x["trigger"]] = out.get(x["trigger"], 0) + 1
    return out


# --------------------------------------------------------------------------------------- S1: it looks and never acts


@clocked
@pytest.mark.parametrize("mode", ["report", "manual", "auto"])
def test_a_recheck_removes_nothing_and_asks_only_the_client(both, mocks_mod, clock, mode):
    """Everything a full scan would remove is there: a film that became ready, one approved in advance and ready, an
    unregistered torrent approved in advance. Three rechecks do nothing about it; the full scan does."""
    w = base(mocks_mod, protector=False)
    ready, film = movie(w, "Birch Harbor")[0], unseeded(w, "Cedar Point")
    later = unseeded(w, "Dune Road", new=25 * DAY)
    w.plex_sync_from_arr("radarr")
    dead = lone(w, "dead")
    s, r = both(w)
    turn_on(s, r, unregistered_min_scans=2, unregistered_min_hours=1)
    s.scan()
    in_advance(s, film, dead)
    if mode != "manual":
        s.settings(mode=mode)
    approved = [h for h in (film, dead) if cand(s, h)["advance_approval"]]
    make_ready(s, film, later)
    line = Timeline(s)
    before = s.writes()
    for _ in range(3):
        recheck(s, clock)
        assert line.names() == {"deluge"}, "Radarr and Plex are not asked"
        line.forget()
    assert s.writes() == before and removes(s) == []
    assert [h for h in approved if not cand(s, h)["advance_approval"]] == [], "approvals stand"
    assert all(cand(s, h)["status"] not in ("done", "gone") for h in (ready, film, later, dead, r["original"]))
    x = cand(s, later)
    assert x["seeding_time_s"] > 14 * 86400 and x["status"] in ("pending_approval", "eligible"), x
    full(s, clock)
    assert {"radarr", "plex", "deluge"} <= line.names()
    gone = {h for h, _ in removes(s)}
    assert set(approved) <= gone or mode == "report", (approved, gone)
    assert (
        gone == {"report": set(), "manual": {film, dead}, "auto": {ready, later, film, r["original"], *approved}}[mode]
    )


def used_again(s: Stack, h: str) -> None:
    with world(s) as live:
        m = next(m for m in live.instances["radarr"].movies if m.title == "Birch Harbor")
        live.import_("radarr", h, m.id)


NOT_SEEN = {
    "radarr down": lambda s, h: s.mocks.set_fault("radarr", "http500"),
    "radarr uses it again": used_again,
}
SEEN = {
    "rare": (lambda s, h: set_torrent(s, h, seeders=1), "became_rare"),
    "left the client": (lambda s, h: take_out(s, h), "no_longer_candidate"),
}
NOT_TRUSTED = {
    "client down": lambda s, h: s.mocks.set_fault("deluge", "http500"),
    "empty list": lambda s, h: set_client(s, list_fault="empty"),
}


@clocked
@pytest.mark.parametrize("what", [*NOT_SEEN, *NOT_TRUSTED])
def test_an_approval_does_not_end_by_something_nobody_looked_at(both, mocks_mod, clock, what):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, _ = both(w)
    switch(s, protect_rare=True)
    in_advance(s, h)
    (NOT_SEEN | NOT_TRUSTED)[what](s, h)
    recheck(s, clock, status="partial" if what in NOT_TRUSTED else "succeeded")
    c = cand(s, h)
    assert c["advance_approval"] and c["status"] == "waiting" and c["approval_revoked"] is None, c
    assert removes(s) == []
    if what == "radarr uses it again":
        full(s, clock)
        assert cand(s, h)["advance_approval"] is None and removes(s) == [], "the full scan looks"


@clocked
@pytest.mark.parametrize("what", SEEN)
def test_an_approval_ends_by_what_the_client_says(both, mocks_mod, clock, what):
    change, cause = SEEN[what]
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, _ = both(w)
    switch(s, protect_rare=True)
    s.scan()
    in_advance(s, h)
    change(s, h)
    recheck(s, clock)
    c = cand(s, h)
    if what == "left the client":
        assert c["status"] == "gone" and not c["advance_approval"], c
    else:
        assert c["advance_approval"] is None and c["approval_revoked"]["cause"] == cause, c
    assert removes(s) == []


@clocked
def test_what_is_new_is_for_the_full_scan(both, mocks_mod, clock):
    """A film replaced since, a torrent added since, one that left and came back: no candidate, no removal, no error."""
    w = base(mocks_mod, protector=False)
    current, _ = movie(w, "Birch Harbor", new=None)
    s, r = both(w, mode="auto")
    n = len(s.candidates())
    with world(s) as live:
        added = live.add_cross_seed("deluge", r["original"], tracker_host="tracker-b.example.net")
        m = next(m for m in live.instances["radarr"].movies if m.title == "Birch Harbor")
        new = live.add_torrent("deluge", "Birch.Harbor.2019.2160p.WEB-GRP.mkv", size=9 * 10**9, added_at=clock.now())
        live.import_("radarr", new, m.id)
    recheck(s, clock)
    assert len(s.candidates()) == n and not {added, new, current} & set(s.candidates()) and removes(s) == []
    put_back(s, take_out(s, current))
    recheck(s, clock)
    assert removes(s) == []
    full(s, clock)
    assert (r["original"], True) not in removes(s), "the full scan sees that the new cross-seed uses the data"


@clocked
def test_after_a_restart_it_only_observes(both, mocks_mod, clock):
    """What the arrs said is forgotten. Candidates and approvals keep their state until the full scan."""
    w = base(mocks_mod, protector=False)
    h, later = unseeded(w, "Birch Harbor"), unseeded(w, "Cedar Point")
    s, r = both(w)
    in_advance(s, h)
    s.backend.stop()
    s.backend.start()
    make_ready(s, h, later)
    before = {x: (c["status"], bool(c["advance_approval"])) for x, c in s.candidates().items()}
    recheck(s, clock)
    assert {x: (c["status"], bool(c["advance_approval"])) for x, c in s.candidates().items()} == before
    full(s, clock)
    assert removes(s) == [(h, True)] and cand(s, later)["status"] == "pending_approval"


@clocked
def test_power_cut_during_a_recheck(both, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, _ = both(w)
    in_advance(s, h)
    make_ready(s, h)
    s.mocks.set_fault("deluge", "slow", paths=["core.get_torrents_status"], delay_s=5)
    clock.set(when(s, "next_recheck_at") + timedelta(seconds=2))
    deadline = time.monotonic() + 60
    while not (runs(s, "recheck") and runs(s, "recheck")[0]["status"] == "running"):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    s.backend.kill()
    s.mocks.set_fault("deluge", None)
    s.backend.start()
    assert removes(s) == [] and cand(s, h)["advance_approval"], cand(s, h)
    assert runs(s, "recheck")[0]["status"] != "running"
    full(s, clock)
    assert removes(s) == [(h, True)]


# ------------------------------------------------------------------------- S2: only a full scan offers


@clocked
def test_only_a_full_scan_offers_an_unregistered_torrent(both, mocks_mod, clock):
    """Rechecks start the streak and count. When the time is over it says what it waits for, in any mode."""
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead", status="Announce OK")
    s, r = both(w)
    turn_on(s, r, unregistered_min_scans=2, unregistered_min_hours=5)
    tracker(s, h, UNREGISTERED)
    recheck(s, clock)
    recheck(s, clock)
    assert h not in s.candidates(), "a candidate is made by a full scan only"
    s.scan()
    since = datetime.fromisoformat(cand(s, h)["unregistered"]["since"])
    assert clock.now() - since > 3 * HOUR, "but the streak began in the first recheck"
    assert cand(s, h)["status"] == "waiting"
    recheck(s, clock)
    c = cand(s, h)
    assert c["status"] == "waiting" and "awaits_full_scan" in codes(c), c
    s.api.post(f"/candidates/{c['id']}/approve", expect=409)
    s.scan()
    assert cand(s, h)["status"] == "pending_approval" and removes(s) == []


@clocked
def test_working_again_in_a_recheck(both, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead")
    s, r = both(w)
    turn_on(s, r, unregistered_min_scans=2, unregistered_min_hours=48)
    s.scan()
    in_advance(s, h)
    tracker(s, h, "Announce OK")
    recheck(s, clock)
    c = cand(s, h)
    assert not c["advance_approval"] and c["status"] != "waiting", c
    tracker(s, h, UNREGISTERED)
    recheck(s, clock)
    assert not cand(s, h)["advance_approval"] and removes(s) == []


@clocked
def test_the_daily_limit_of_searches_holds_over_all_rechecks(both, mocks_mod, clock):
    dead = tuple(f"Lost.{x}.2018.1080p.BluRay-GRP" for x in ("Anchor", "Bridge", "Castle", "Dune"))
    w, _ = site(mocks_mod, dead=dead, living=48)
    other_releases(w, 3)
    s, r = both(w)
    turn_on(s, r, unregistered_min_scans=2, unregistered_min_hours=24)
    s.scan()
    connect(s, searches_per_day=3)
    assert HOST and asked(s) == []
    for _ in range(4):
        recheck(s, clock)
    assert len(asked(s)) == 3, [x["query"] for x in asked(s)]
    n = len(asked(s))
    recheck(s, clock)
    assert len(asked(s)) == n and removes(s) == []


# ------------------------------------------------------------------------- S3, S4: one full scan a day, together


def follow(s: Stack, clock: Clock, until: datetime) -> list[tuple[str, datetime]]:
    """Let time pass in steps to whatever is due next. Every run that started, with the time of the app's clock."""
    first = s.api.get("/runs")["total"]
    while True:
        at = min(when(s, "next_run_at"), when(s, "next_recheck_at"))
        if at > until:
            break
        n = s.api.get("/runs")["total"]
        clock.set(max(at, clock.now()) + timedelta(seconds=2))
        deadline = time.monotonic() + 3 * POLL
        while s.api.get("/runs")["total"] == n:
            assert time.monotonic() < deadline, (at, s.api.get("/dashboard"))
            time.sleep(0.5)
        s.wait_run(s.api.page("/runs")[0]["id"])
    clock.set(until)
    time.sleep(POLL + 3)
    new = list(reversed(s.api.page("/runs")))[first:]
    return [(x["trigger"], datetime.fromisoformat(x["started_at"])) for x in new]


@clocked
def test_three_days(both, mocks_mod, clock):
    """One full scan every night at four, rechecks in between, never two full scans, and rechecks count from the full
    scan."""
    s, _ = both(base(mocks_mod), recheck_interval_minutes=360)
    got = follow(s, clock, clock.now().replace(hour=12, minute=0, second=0, microsecond=0) + 3 * DAY)
    fulls = [t for k, t in got if k != "recheck"]
    assert {k for k, _ in got} == {"recheck", "daily_check"}, got
    assert [(t.hour, t.minute) for t in fulls] == [(4, 0)] * 3 and len({t.date() for t in fulls}) == 3, fulls
    times = [t for _, t in got]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert max(gaps) < 6 * HOUR + 2 * MIN, gaps
    for (kind, t), (_, before) in zip(got[1:], got, strict=False):
        assert kind != "recheck" or t - before >= 6 * HOUR - MIN, (t, before)


@pytest.mark.parametrize("tz", ["Europe/Amsterdam"])
@pytest.mark.parametrize("backend_env", ["zoned"], indirect=True)
@pytest.mark.parametrize("day", [(2027, 3, 27), (2027, 10, 30)], ids=["spring", "autumn"])
def test_daylight_saving_time_with_both(tz, day, both, mocks_mod, clock):
    """02:30 does not exist on 28 March and exists twice on 31 October: one full scan on each day all the same."""
    s, _ = both(base(mocks_mod), recheck_interval_minutes=720)
    s.settings(daily_check_time="02:30")
    s.backend.stop()
    clock.set(datetime(*day, 12, tzinfo=UTC))
    with offline_db(s) as con:
        con.execute("update job_state set last_due_at = ?", (f"{clock.now() - 9 * HOUR:%Y-%m-%d %H:%M:%S.%f}",))
        con.execute("update run set started_at = ?", (f"{clock.now() - HOUR:%Y-%m-%d %H:%M:%S.%f}",))
    got = follow(s, clock, clock.now() + 2 * DAY)
    local = [t.astimezone(ZoneInfo(tz)) for k, t in got if k == "daily_check"]
    assert len(local) == 2 and len({t.date() for t in local}) == 2, got
    assert [k for k, _ in got].count("scheduled") == 0 and sum(k == "recheck" for k, _ in got) in (2, 3, 4), got


@clocked
def test_missed_days_and_a_failed_source(both, mocks_mod, clock):
    """Off for three days: one full scan, one after the other with the recheck, nothing is made up for."""
    s, _ = both(base(mocks_mod))
    s.backend.stop()
    clock.forward(3 * DAY)
    s.mocks.set_fault("radarr", "http500")
    s.backend.start()
    clock.forward(2 * MIN)
    assert wait_nth(s, "daily_check", 1)["status"] == "partial"
    got = quiet(s)
    assert got.get("scheduled", 0) == 0 and got.get("recheck", 0) <= 1, got
    s.mocks.set_fault("radarr", None)
    clock.forward(31 * MIN)
    assert wait_nth(s, "daily_check", 2)["status"] == "succeeded", "tried again half an hour later"
    clock.forward(HOUR)
    assert quiet(s)["daily_check"] == 2
    assert when(s, "next_run_at") > clock.now()


@clocked
def test_due_during_another_run(both, mocks_mod, clock):
    """The full scan comes due while a recheck is going on, and starts right after it."""
    s, _ = both(base(mocks_mod))
    s.scan()
    at = when(s, "next_run_at")
    clock.set(at - 2 * HOUR)
    s.wait_run(s.api.post("/runs", {"dry_run": False}, expect=202)["id"])
    s.settings(recheck_interval_minutes=119)
    s.mocks.set_fault("deluge", "slow", paths=["core.get_torrents_status"], delay_s=20)
    n = len(runs(s, "recheck"))
    clock.set(at - timedelta(seconds=40))
    deadline = time.monotonic() + 45
    while len(runs(s, "recheck")) == n:
        assert time.monotonic() < deadline, s.api.get("/dashboard")
        time.sleep(0.2)
    clock.set(at + timedelta(seconds=2))
    time.sleep(3)
    assert runs(s, "daily_check") == [] and runs(s, "recheck")[-1]["status"] == "running"
    s.mocks.set_fault("deluge", None)
    assert wait_nth(s, "daily_check", 1)["status"] == "succeeded"
    got = quiet(s)
    assert (got["daily_check"], got["recheck"]) == (1, n + 1), got


@clocked
def test_each_switch_alone(both, mocks_mod, clock):
    """Recheck only; full scans by interval and rechecks that do not postpone them; everything off."""
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, _ = both(w, daily_check_enabled=True)
    s.settings(full_scan_daily=False, scan_interval_minutes=480, recheck_interval_minutes=180)
    base_at = datetime.fromisoformat(s.api.page("/runs")[0]["started_at"])
    got = follow(s, clock, base_at + 8 * HOUR + 30 * MIN)
    assert [k for k, _ in got] == ["recheck", "recheck", "scheduled"], got
    assert abs(got[-1][1] - base_at - 8 * HOUR) < 2 * MIN, "rechecks do not postpone the full scan"
    s.settings(scheduler_enabled=False, full_scan_daily=True, recheck_enabled=False)
    clock.forward(30 * HOUR)
    n = quiet(s)
    assert n.get("daily_check", 0) == 0 and s.api.get("/dashboard")["next_recheck_at"] is None
    in_advance(s, h)
    make_ready(s, h)
    due = datetime.fromisoformat(s.api.get("/dashboard")["daily_check"]["next_at"])
    clock.set(due + timedelta(seconds=2))
    wait_nth(s, "daily_check", 1)
    assert removes(s) == [(h, True)], "the daily check of what was approved is a switch of its own"


@clocked
def test_the_daily_full_scan_without_the_daily_check(both, mocks_mod, clock):
    """It finds and decides, automatic mode removes what is ready, and what was approved in advance is left alone."""
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, r = both(w)
    in_advance(s, h)
    s.settings(daily_check_enabled=False)
    make_ready(s, h)
    full(s, clock)
    assert removes(s) == [] and cand(s, h)["advance_approval"], cand(s, h)
    s.settings(daily_check_enabled=True)
    full(s, clock)
    assert removes(s) == [(h, True)]


def test_the_first_start_is_not_at_night(tmp_path, mocks_mod, clock):
    """A new installation: both on, and the first full scan a minute after it is set up."""
    from .harness import Api, BackendProcess

    clock.set((datetime.now(UTC) + DAY).replace(hour=12, minute=0, second=0, microsecond=0))
    env = {**clock.env(), "ARRJANITOR_SCHEDULER": "true", "TZ": "UTC"}
    b = BackendProcess(tmp_path / "config", extra_env=env).start()
    api = Api(b.base_url)
    try:
        api.bootstrap(b.setup_token())
        st = api.get("/settings")
        if "recheck_enabled" not in st:
            missing("recheck")
        assert (st["full_scan_daily"], st["recheck_enabled"], st["recheck_interval_minutes"]) == (True, True, 180)
        w = base(mocks_mod).rebased(datetime.now(UTC))
        names = (*w.instances, *w.clients)
        with mocks_mod.start_mocks(w, names=names) as mocks:
            s = Stack(api=api, backend=b, mocks=mocks, world=w, kinds=names)
            s.register_all()
            clock.forward(2 * MIN)
            run = wait_nth(s, "scheduled", 1)
            assert run["status"] == "succeeded" and s.api.get("/dashboard")["last_full_scan"]["id"] == run["id"]
            assert quiet(s) == {"scheduled": 1}
            assert when(s, "next_run_at").hour == 4
    finally:
        api.close()
        b.stop()
