"""E2E: approving in advance and the daily check (SPEC 6.7).

The server runs unchanged, with a wall clock the test moves (``clock``, see clock/sitecustomize.py) and its real
scheduler, which looks every 15 seconds. Torrents wait for their seed time only, which the mock client reports, so
moving the clock never makes one ready by accident. All assertions are on ``removes(s)``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from .harness import Clock, Stack
from .safety import (
    DAY,
    HOUR,
    LONE,
    TRACKER_A,
    TRACKER_B,
    UNREGISTERED,
    announce,
    base,
    cand,
    codes,
    company,
    in_advance,
    lone,
    make_ready,
    movie,
    offline_db,
    put_back,
    removes,
    scenario,
    set_client,
    set_torrent,
    settle,
    shift_back,
    start,
    take_out,
    tracker,
    turn_on,
    unseeded,
    world,
)

MIN = timedelta(minutes=1)
POLL = 15  # the scheduler's interval, real seconds
clocked = pytest.mark.parametrize("backend_env", ["clocked"], indirect=True)


@pytest.fixture
def adv(stack) -> Callable[..., tuple[Stack, dict[str, str]]]:
    """``adv(world, **settings)``: manual mode, one evaluated scan, scheduled scans a week apart."""

    def make(w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
        s, r = start(stack, w, **{"mode": "manual", "scan_interval_minutes": 10080, **settings})
        # an installation in use: times of the check that are over already count as handled from now on (V3), without
        # waiting for the scheduler's first look a minute after the start
        s.settings(daily_check_time="23:59")
        s.settings(daily_check_time=settings.get("daily_check_time", "04:00"))
        s.scan()
        return s, r

    return make


def films(mocks_mod: Any, n: int = 1, *, protector: bool = False) -> tuple[Any, list[str]]:
    """``n`` replaced movies that wait for their seed time, next to a ready one (``original``)."""
    w = base(mocks_mod, protector=protector)
    return w, [unseeded(w, f"Film {k}", new=(20 + k) * DAY) for k in range(n)]


def daily(s: Stack) -> dict[str, Any]:
    return s.api.get("/dashboard")["daily_check"]


def next_at(s: Stack) -> datetime:
    return datetime.fromisoformat(daily(s)["next_at"])


def checks(s: Stack) -> list[dict[str, Any]]:
    """Daily-check runs, oldest first."""
    return [r for r in reversed(s.api.page("/runs")) if r["trigger"] == "daily_check"]


def wait_check(s: Stack, n: int) -> dict[str, Any]:
    """The ``n``-th daily check, finished."""
    deadline = time.monotonic() + 3 * POLL + 10
    while len(checks(s)) < n:
        assert time.monotonic() < deadline, f"no daily check {n}: {daily(s)}, {s.api.page('/runs')[:3]}"
        time.sleep(0.5)
    return s.wait_run(checks(s)[n - 1]["id"])


def no_check(s: Stack, n: int = 0) -> None:
    """Two looks of the scheduler later there are still only ``n`` daily checks."""
    time.sleep(2 * POLL + 3)
    assert len(checks(s)) == n, checks(s)


def to_next(s: Stack, clock: Clock) -> datetime:
    due = next_at(s)
    clock.set(due + timedelta(seconds=2))
    return due


# --------------------------------------------------------------------------------------- V1-V3: the ordinary case


@clocked
def test_only_what_was_approved_and_is_ready(adv, mocks_mod, clock):
    w, (a, b, c) = films(mocks_mod, 3)
    s, r = adv(w, scan_interval_minutes=60)
    in_advance(s, a, b)
    x = cand(s, a)
    assert x["status"] == "waiting" and x["advance_approval"]["delete_data"] is True, x
    make_ready(s, a, c)
    s.scan(dry_run=True)
    s.scan()
    assert cand(s, a)["status"] == "approved" and "awaits_daily_check" in codes(cand(s, a)), cand(s, a)
    assert datetime.fromisoformat(cand(s, a)["advance_approval"]["expected_removal_at"]) == next_at(s)
    assert (daily(s)["approved_ready"], daily(s)["approved_waiting"]) == (1, 1)
    clock.forward(2 * HOUR)
    no_check(s)
    assert "scheduled" in {x["trigger"] for x in s.api.page("/runs")} and removes(s) == []

    to_next(s, clock)
    run = wait_check(s, 1)
    assert removes(s) == [(a, True)], run
    assert run["status"] == "succeeded" and run["stats"]["removed_in_advance"] == 1, run
    got = {k: cand(s, h)["status"] for k, h in {"a": a, "b": b, "c": c, "o": r["original"]}.items()}
    assert got == {"a": "done", "b": "waiting", "c": "pending_approval", "o": "pending_approval"}
    assert len(s.audit(event="daily_check")) == 1
    no_check(s, 1)
    assert next_at(s) - clock.now() > 20 * HOUR


@clocked
def test_an_ordinary_approval_of_a_ready_one_acts_at_once(adv, mocks_mod, clock):
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    in_advance(s, a)
    make_ready(s, a)
    s.scan()
    s.wait_apply(s.api.post(f"/candidates/{cand(s, a)['id']}/approve")["apply_run_id"])
    assert removes(s) == [(a, True)]


@clocked
@pytest.mark.parametrize("choice", [None, True])
def test_unregistered_with_the_owners_choice(adv, mocks_mod, clock, choice):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead")
    s, _ = adv(w)
    turn_on(s, {}, unregistered_min_scans=2, unregistered_min_hours=48)
    s.scan()
    in_advance(s, h, **({} if choice is None else {"delete_data": choice}))
    assert cand(s, h)["advance_approval"]["delete_data"] is bool(choice)
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [] and cand(s, h)["status"] == "waiting"
    clock.forward(2 * DAY)
    wait_check(s, 2)
    assert removes(s) == [(h, bool(choice))]


def test_waiting_needs_the_flag(adv, mocks_mod):
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    i = cand(s, a)["id"]
    s.api.post(f"/candidates/{i}/approve", expect=409)
    s.api.post(f"/candidates/{i}/approve", {}, expect=409)
    out = s.api.post("/candidates/bulk", {"ids": [i], "verb": "approve"})
    assert out["updated"] == [] and [e["id"] for e in out["errors"]] == [i], out
    out = s.api.post("/candidates/bulk", {"ids": [i], "verb": "approve", "in_advance": True, "preview": True})
    assert out["approve_totals"]["in_advance"]["count"] == 1 and cand(s, a)["advance_approval"] is None, out
    out = s.api.post("/candidates/bulk", {"ids": [i], "verb": "approve", "in_advance": True})
    assert out["updated"] == [i] and out["apply_run_id"] is None and cand(s, a)["advance_approval"], out
    assert removes(s) == []


def test_when_it_is_refused(adv, mocks_mod):
    w, (a, b) = films(mocks_mod, 2)
    w.torrent("deluge", b).trackers = []
    two = lone(w, "two trackers")
    w.torrent("deluge", two).trackers += announce("tracker-second.example.org")
    sick = lone(w, "sick", host="tracker-sick.example.net", company_size=0)
    for n in range(4):
        lone(w, f"ill{n}", status="Error: Tracker is down", host="tracker-sick.example.net", company_size=0)
    s, _ = adv(w)
    turn_on(s, {})
    s.scan()
    in_advance(s, b, two, sick, expect=409)
    s.settings(daily_check_enabled=False)
    in_advance(s, a, expect=409)
    s.settings(daily_check_enabled=True, mode="report")
    in_advance(s, a, expect=409)
    s.settings(mode="auto")
    in_advance(s, a, expect=409)  # automatic mode removes it by itself
    s.settings(mode="manual")
    assert all(c["advance_approval"] is None for c in s.candidates().values())
    in_advance(s, a)
    s.scan()
    assert removes(s) == []


# ----------------------------------------------------------------------------------------------- V5: taking it back


@clocked
@pytest.mark.parametrize("how", ["cancel", "bulk cancel", "skip", "exclude", "reset", "report", "automatic"])
def test_taking_it_back(adv, mocks_mod, clock, how):
    """Cancelled while waiting (a) and while ready (b); the control (c) shows that the check itself ran."""
    w, (a, b, c) = films(mocks_mod, 3)
    s, _ = adv(w)
    in_advance(s, a, b, c)
    make_ready(s, b, c)
    s.scan()
    ids = [cand(s, h)["id"] for h in (a, b)]
    if how in ("report", "automatic"):
        s.settings(mode="report" if how == "report" else "auto")
        assert all(cand(s, h)["advance_approval"] is None for h in (a, b, c))
        s.settings(mode="manual")
    elif how == "bulk cancel":
        assert sorted(s.api.post("/candidates/bulk", {"ids": ids, "verb": "cancel"})["updated"]) == sorted(ids)
    else:
        for i in ids:
            s.api.post(f"/candidates/{i}/{how}")
    assert all(cand(s, h)["advance_approval"] is None for h in (a, b))
    if "cancel" in how:
        assert (cand(s, a)["status"], cand(s, b)["status"]) == ("waiting", "pending_approval")
    make_ready(s, a)
    due = to_next(s, clock) if how not in ("report", "automatic") else None
    if due:
        wait_check(s, 1)
        assert removes(s) == [(c, True)]
    else:
        clock.forward(DAY)
        no_check(s)
        assert removes(s) == []
    s.scan()
    assert not {a, b} & dict(removes(s)).keys()


@clocked
def test_switched_off_and_on_again(adv, mocks_mod, clock):
    """Off: nothing is due. Switched on again in the afternoon: tomorrow's check, not a missed one right away."""
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    in_advance(s, a)
    make_ready(s, a)
    due = next_at(s)
    s.settings(daily_check_enabled=False)
    assert daily(s)["next_at"] is None
    clock.set(due + 10 * HOUR)
    no_check(s)
    s.settings(daily_check_enabled=True)
    no_check(s)
    assert removes(s) == [] and next_at(s) == due + DAY
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [(a, True)]


# ------------------------------------------------------------------------------------------------- V3: when it runs


@clocked
def test_without_approvals_nothing_is_read(adv, mocks_mod, clock):
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    make_ready(s, a)
    s.scan()
    clock.forward(5 * MIN)
    no_check(s)  # the scheduled scan after the start is over now
    before = {k: len(s.mocks.requests(k)) for k in s.kinds}
    for _ in range(2):
        to_next(s, clock)
        no_check(s)
    assert {k: len(s.mocks.requests(k)) for k in s.kinds} == before and removes(s) == []
    # approved hours after today's time: tomorrow, not a check that was "missed" while there was nothing to do
    clock.forward(8 * HOUR)
    set_torrent(s, a, seeding_time_s=0)
    s.scan()
    in_advance(s, a)
    make_ready(s, a)
    no_check(s)
    assert removes(s) == [] and next_at(s) - clock.now() > 10 * HOUR


@clocked
def test_missed_days_run_once_after_the_start(adv, mocks_mod, clock):
    w, (a, b) = films(mocks_mod, 2)
    s, _ = adv(w)
    in_advance(s, a, b)
    make_ready(s, a)
    due = next_at(s)
    s.backend.stop()
    clock.set(due + 3 * DAY + 5 * HOUR)
    s.backend.start()
    time.sleep(2 * POLL)
    assert checks(s) == [], "not within the first minute after a start"
    run = wait_check(s, 1)
    assert removes(s) == [(a, True)] and run["status"] == "succeeded"
    no_check(s, 1)
    assert next_at(s) == due + 4 * DAY


@clocked
def test_approved_in_the_first_minute_after_the_first_start(stack, mocks_mod, clock):
    """V3: the FIRST START stores the current time. Then the app is off for the night: the check of that night was
    missed and is made up for."""
    w, (a,) = films(mocks_mod)
    s, _ = start(stack, w, mode="manual", scan_interval_minutes=10080)
    s.scan()
    in_advance(s, a)
    make_ready(s, a)
    due = next_at(s)
    s.backend.stop()
    clock.set(due + 5 * HOUR)
    s.backend.start()
    clock.forward(2 * MIN)
    wait_check(s, 1)
    assert removes(s) == [(a, True)]


@clocked
@pytest.mark.parametrize("source", ["radarr", "deluge", "empty list"])
def test_a_source_that_fails(adv, mocks_mod, clock, source):
    """Three attempts half an hour apart, then the next day. Nothing is removed without all sources."""

    def broken(on: bool) -> None:
        if source == "empty list":
            set_client(s, list_fault="empty" if on else None)
        else:
            s.mocks.set_fault(source, "http500" if on else None)

    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    in_advance(s, a)
    make_ready(s, a)
    broken(True)
    due = to_next(s, clock)
    for n in (1, 2, 3):
        assert wait_check(s, n)["status"] == "partial" and removes(s) == []
        clock.forward(25 * MIN)
        no_check(s, n)
        clock.forward(6 * MIN)
    no_check(s, 3)
    broken(False)
    s.scan()
    assert removes(s) == [] and cand(s, a)["advance_approval"] is not None
    assert next_at(s) == due + DAY
    to_next(s, clock)
    assert wait_check(s, 4)["status"] == "succeeded" and removes(s) == [(a, True)]


@clocked
def test_second_attempt_succeeds(adv, mocks_mod, clock):
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    in_advance(s, a)
    make_ready(s, a)
    s.mocks.set_fault("radarr", "http500")
    due = to_next(s, clock)
    wait_check(s, 1)
    s.mocks.set_fault("radarr", None)
    clock.forward(31 * MIN)
    assert wait_check(s, 2)["status"] == "succeeded" and removes(s) == [(a, True)]
    no_check(s, 2)
    assert next_at(s) == due + DAY


@clocked
def test_limit_per_run_and_the_rest_on_the_next_day(adv, mocks_mod, clock):
    w, hs = films(mocks_mod, 3)
    s, _ = adv(w, max_actions_per_run=1)
    in_advance(s, *hs)
    make_ready(s, *hs)
    s.scan()
    first = next_at(s)
    expected = {datetime.fromisoformat(cand(s, h)["advance_approval"]["expected_removal_at"]): h for h in hs}
    assert sorted(expected) == [first, first + DAY, first + 2 * DAY], expected
    for n in range(3):
        assert to_next(s, clock) == first + n * DAY
        wait_check(s, n + 1)
        assert [h for h, _ in removes(s)] == [expected[first + k * DAY] for k in range(n + 1)]
        clock.forward(2 * HOUR)
        no_check(s, n + 1)
        assert len(removes(s)) == n + 1
        s.scan()
        assert len(removes(s)) == n + 1


@clocked
def test_changing_the_time_after_todays_check(adv, mocks_mod, clock):
    """Never two checks for one date: a new time that is already over today counts from tomorrow."""
    w, (a, b) = films(mocks_mod, 2)
    s, _ = adv(w)
    in_advance(s, a, b)
    make_ready(s, a)
    due = to_next(s, clock)
    wait_check(s, 1)
    make_ready(s, b)
    clock.forward(6 * HOUR)
    s.settings(daily_check_time="08:00")
    no_check(s, 1)
    assert removes(s) == [(a, True)] and next_at(s) == due + DAY + 4 * HOUR


@clocked
def test_waits_for_a_run_that_is_going_on(adv, mocks_mod, clock):
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    in_advance(s, a)
    make_ready(s, a)
    s.mocks.set_fault("radarr", "slow", delay_s=8.0)
    scan = s.api.post("/runs", {"dry_run": False}, expect=202)["id"]
    to_next(s, clock)
    s.mocks.set_fault("radarr", None)
    s.wait_run(scan)
    assert removes(s) == []
    assert wait_check(s, 1)["status"] == "succeeded" and removes(s) == [(a, True)]


# --------------------------------------------------------------------------------- V3: time zone, daylight saving


@pytest.fixture
def zoned_env(clocked_env: dict[str, str], tz: str) -> dict[str, str]:
    """``tz`` comes from the test's parameters."""
    return {**clocked_env, "TZ": tz}


@pytest.mark.parametrize(
    ("tz", "known"), [("Asia/Tokyo", True), ("America/New_York", True), ("Not/AZone", False), ("", False)]
)
@pytest.mark.parametrize("backend_env", ["zoned"], indirect=True)
def test_time_zone(tz, known, adv, mocks_mod, clock):
    w, (a,) = films(mocks_mod)
    s, _ = adv(w)
    in_advance(s, a)
    zone = ZoneInfo(tz) if known else UTC
    assert daily(s)["timezone"] == (tz if known else "UTC"), daily(s)
    local = next_at(s).astimezone(zone)
    assert (local.hour, local.minute) == (4, 0) and 0 < (next_at(s) - clock.now()).total_seconds() <= 86400
    make_ready(s, a)
    clock.set(next_at(s) - 2 * MIN)
    no_check(s)
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [(a, True)]


@pytest.mark.parametrize("tz", ["Europe/Amsterdam"])
@pytest.mark.parametrize("backend_env", ["zoned"], indirect=True)
@pytest.mark.parametrize(
    ("eve", "utc"),
    [
        # spring: 02:30 does not exist on 28 March 2027, it becomes 03:30 (01:30 UTC)
        ((2027, 3, 27), [(2027, 3, 27, 1, 30), (2027, 3, 28, 1, 30), (2027, 3, 29, 0, 30)]),
        # autumn: 02:30 exists twice on 31 October 2027; the first one counts (00:30 UTC), 01:30 UTC does nothing
        ((2027, 10, 30), [(2027, 10, 30, 0, 30), (2027, 10, 31, 0, 30), (2027, 11, 1, 1, 30)]),
    ],
    ids=["spring", "autumn"],
)
def test_daylight_saving_time(tz, eve, utc, adv, mocks_mod, clock):
    w, hs = films(mocks_mod, 3)
    s, _ = adv(w, daily_check_time="02:30")
    in_advance(s, *hs)
    s.backend.stop()
    clock.set(datetime(*eve, 12, tzinfo=UTC) - DAY)
    with offline_db(s) as con:  # an ordinary installation: yesterday's check was handled
        con.execute("update job_state set last_due_at = ?", (f"{clock.now() - 6 * HOUR:%Y-%m-%d %H:%M:%S.%f}",))
    for n, when in enumerate(utc):
        due = datetime(*when, tzinfo=UTC)
        assert next_at(s) == due, (n, daily(s))
        make_ready(s, hs[n])
        clock.set(due - 2 * MIN)
        no_check(s, n)
        clock.set(due + 2 * MIN)
        wait_check(s, n + 1)
        assert removes(s) == [(h, True) for h in hs[: n + 1]]
        clock.set(due + HOUR + 2 * MIN)  # the second 02:30 in autumn
        no_check(s, n + 1)


# ----------------------------------------------------------------------------------------------- restart in the middle


@clocked
@pytest.mark.parametrize("when", ["while reading", "after the removal"])
def test_power_cut_during_the_check(adv, mocks_mod, clock, when):
    """The approval survives, the check is repeated, and nothing is removed twice."""
    w, (a, b) = films(mocks_mod, 2)
    s, _ = adv(w)
    in_advance(s, a, b)
    make_ready(s, a, b)
    hub, record = s.mocks.hub, s.mocks.hub.record_call

    def record_and_die(name: str, method: str, params: Any) -> None:
        record(name, method, params)
        if method == "core.remove_torrent":
            s.backend.proc.kill()

    if when == "after the removal":
        hub.record_call = record_and_die
    else:
        s.mocks.set_fault("radarr", "slow", delay_s=5.0)
    to_next(s, clock)
    if when == "after the removal":
        s.backend.proc.wait(90)
    else:
        deadline = time.monotonic() + 60
        while not checks(s):
            assert time.monotonic() < deadline
        s.backend.proc.kill()
        s.backend.proc.wait(10)
    s.backend.log_file.close()
    hub.record_call = record
    s.mocks.set_fault("radarr", None)
    assert len(removes(s)) == (1 if when == "after the removal" else 0)
    s.backend.start()
    for _ in range(3):  # at the latest the next day
        clock.forward(31 * MIN)
        time.sleep(2 * POLL)
    to_next(s, clock)
    time.sleep(2 * POLL)
    s.wait_run(s.api.page("/runs")[0]["id"])
    got = removes(s)
    assert sorted(got) == sorted([(a, True), (b, True)]), "each exactly once"


# --------------------------------------------------------------------------------------------- V4: when it ends


def rule(s: Stack, **patch: Any) -> None:
    s.api.patch(f"/rules/{s.default_rule()['id']}", patch)


def withdrawn(s: Stack, h: str, cause: str) -> None:
    c = cand(s, h)
    assert c["advance_approval"] is None and c["status"] != "approved", c
    r = c["approval_revoked"]
    assert r["cause"] == cause and r["in_advance"] is True and r["message"], r
    entries = s.audit(event="approval_withdrawn", hash=h)
    assert len(entries) == 1 and entries[0]["details"]["cause"] == cause, entries


def never_removed(s: Stack, clock: Clock, h: str) -> None:
    """Even ready again, on the day of the check, with another approval that makes the check run."""
    make_ready(s, h)
    to_next(s, clock)
    wait_check(s, 1)
    assert h not in dict(removes(s)), removes(s)


@pytest.fixture
def withdraw(adv, mocks_mod, clock):
    """``withdraw(world, h)``: ``h`` and a control approved in advance; returns (stack, finish)."""

    def make(w: Any, h: str, *, unregistered: bool = False, **settings: Any) -> tuple[Stack, dict[str, str]]:
        control = unseeded(w, "Control Film", new=30 * DAY)
        s, r = adv(w, **settings)
        if unregistered:
            turn_on(s, {}, unregistered_min_scans=3, unregistered_min_hours=48)
            s.scan()
        in_advance(s, h, control)
        make_ready(s, control)
        return s, r

    return make


@clocked
@pytest.mark.parametrize("how", ["rule", "sharer gone"])
def test_withdrawn_more_destructive(withdraw, mocks_mod, clock, how):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    x = w.add_cross_seed("deluge", h, tracker_host=TRACKER_B) if how == "sharer gone" else None
    if x is None:
        s, _ = withdraw(w, h)
        s.api.post(f"/candidates/{cand(s, h)['id']}/cancel")
        rule(s, action="remove_keep_data")
        s.scan()
        in_advance(s, h)
        assert cand(s, h)["advance_approval"]["delete_data"] is False
        rule(s, action="remove_with_data")
        s.scan()
    else:
        s, _ = withdraw(w, h)
        assert cand(s, h)["advance_approval"]["delete_data"] is False
        take_out(s, x)  # approved without data; the plan is to delete it once the day of waiting is over
        s.scan()
        assert cand(s, h)["advance_approval"] is not None, "the sharer may come back"
        shift_back(s, "vanished_torrent", "vanished_at", 25 * HOUR)
        s.scan()
    withdrawn(s, h, "more_destructive")
    never_removed(s, clock, h)


@clocked
def test_withdrawn_other_kind(withdraw, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    company(w, TRACKER_A)
    s, _ = withdraw(w, h, unregistered=True)
    s.settings(unregistered_min_scans=2, unregistered_min_hours=1)
    tracker(s, h, UNREGISTERED)
    settle(s)
    assert cand(s, h)["kind"] == "unregistered"
    withdrawn(s, h, "other_kind")
    never_removed(s, clock, h)


@clocked
def test_withdrawn_used_by_the_library_again(withdraw, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    m = w.instances["radarr"].movies[-1].id
    s, _ = withdraw(w, h)
    with world(s) as live:
        live.import_("radarr", h, m, at=datetime.now(UTC))
    s.scan()
    withdrawn(s, h, "no_longer_candidate")
    never_removed(s, clock, h)


@clocked
def test_withdrawn_listed_by_its_tracker_again(withdraw, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead")
    s, _ = withdraw(w, h, unregistered=True)
    tracker(s, h, "Announce OK")
    s.scan()
    withdrawn(s, h, "no_longer_candidate")
    never_removed(s, clock, h)


@clocked
@pytest.mark.parametrize("how", ["label", "policy"])
def test_withdrawn_kept(withdraw, mocks_mod, clock, how):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    w.torrent("deluge", h).label = "archive"
    if how == "policy":
        w.add_cross_seed("deluge", h, tracker_host=TRACKER_B)
    s, _ = withdraw(w, h)
    if how == "label":
        s.api.post("/exclusions", {"kind": "label", "value": "archive"}, expect=201)
    else:
        s.settings(cross_seed_policy="skip")
    s.scan()
    withdrawn(s, h, "kept")
    never_removed(s, clock, h)


@clocked
def test_withdrawn_more_unaccounted_files(withdraw, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    m = w.add_movie("Birch Harbor", 2019)
    now = w.anchor
    h = w.add_torrent(
        "deluge", "Birch.Harbor.2019-GRPA", files=[("a.mkv", 4_000_000_000)], added_at=now - 60 * DAY,
        ratio=0.1, trackers=announce(TRACKER_A), seeding_time=5 * DAY,
    )  # fmt: skip
    b = w.add_torrent("deluge", "Birch.Harbor.2019.2160p-GRPB", added_at=now - 20 * DAY, size=9_000_000_001)
    for x, days in ((h, 60), (b, 20)):
        w.grab("radarr", x, m, at=now - days * DAY)
        w.import_("radarr", x, m, at=now - days * DAY + HOUR)
    s, _ = withdraw(w, h)
    assert cand(s, h)["unaccounted_files"] == 0
    with world(s) as live:
        t = live.torrent("deluge", h)
        t.files = [
            *t.files,
            t.files[0].model_copy(update={"path": "Birch.Harbor.2019-GRPA/b.mkv", "size": 3_900_000_000}),
        ]
    s.scan()
    withdrawn(s, h, "more_unaccounted_files")
    never_removed(s, clock, h)


@clocked
def test_withdrawn_tracker_with_problems(withdraw, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead", company_size=60)
    s, r = withdraw(w, h, unregistered=True)
    for n in range(20):
        tracker(s, r[f"company-{LONE}-{n}"], "Error: Connection timed out")
    s.scan()
    withdrawn(s, h, "tracker_unhealthy")
    never_removed(s, clock, h)


@clocked
def test_withdrawn_returned(withdraw, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, _ = withdraw(w, h)
    out = take_out(s, h)
    s.scan()
    put_back(s, out)
    s.scan()
    withdrawn(s, h, "returned")
    never_removed(s, clock, h)


def approval(s: Stack, h: str) -> dict[str, Any]:
    c = cand(s, h)
    assert c["advance_approval"] is not None and c["approval_revoked"] is None, c
    assert s.audit(event="approval_withdrawn") == []
    return c["advance_approval"]


@clocked
@pytest.mark.parametrize("was_ready", [False, True])
@pytest.mark.parametrize("how", ["longer rule", "shorter rule", "seeding clock", "sharer vanished"])
def test_a_later_date_does_not_end_it(withdraw, mocks_mod, clock, how, was_ready):
    """Also for one that was ready already (status approved): it waits again and keeps its approval."""
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    s, _ = withdraw(w, h)
    before = approval(s, h)
    assert before["delete_data"] is True
    if how == "sharer vanished":  # it came and went after the approval
        with world(s) as live:
            x = live.add_cross_seed("deluge", h, tracker_host=TRACKER_B)
        s.scan()
        approval(s, h)
    if was_ready:
        make_ready(s, h)
        s.scan()
        assert cand(s, h)["status"] == "approved"
    if how == "longer rule":
        rule(s, min_seed_time_hours=2000)
    elif how == "shorter rule":
        rule(s, min_seed_time_hours=1)
    elif how == "seeding clock":
        set_torrent(s, h, seeding_time_s=60)
    else:
        take_out(s, x)
    s.scan()
    after = approval(s, h)
    ready = how == "shorter rule"
    assert cand(s, h)["status"] == ("approved" if ready else "waiting"), cand(s, h)
    assert after["ready_at_when_approved"] == before["ready_at_when_approved"]
    if how == "longer rule" and not was_ready:
        assert after["ready_at"] > before["ready_at"], (before, after)
    to_next(s, clock)
    wait_check(s, 1)
    assert (h in dict(removes(s))) is ready, removes(s)


@clocked
@pytest.mark.parametrize(
    "how",
    [
        "client restart",
        "share hold",
        "announce running",
    ],
)
def test_a_later_date_does_not_end_it_unregistered(withdraw, mocks_mod, clock, how):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead", company_size=60)
    s, r = withdraw(w, h, unregistered=True)
    if how == "client restart":
        for t in list(s.mocks.world.clients["deluge"].torrents):
            tracker(s, t.hash, "")
        s.scan()
        for t in list(s.mocks.world.clients["deluge"].torrents):
            tracker(s, t.hash, UNREGISTERED if t.hash == h else "Announce OK")
    elif how == "share hold":
        for n in range(8):
            tracker(s, r[f"company-{LONE}-{n}"], UNREGISTERED)
    else:
        tracker(s, h, "Announce Sent")
    s.scan()
    approval(s, h)
    assert cand(s, h)["status"] == "waiting" and removes(s) == []


# ------------------------------------------------------------------------------------- automatic mode, V6: groups


@clocked
def test_automatic_mode_for_what_needs_an_approval(adv, mocks_mod, clock):
    w = base(mocks_mod, protector=False)
    h, other = lone(w, "dead"), lone(w, "dead too", host="tracker-two.example.net")
    s, r = adv(w, mode="auto")
    turn_on(s, {}, unregistered_min_scans=2, unregistered_min_hours=1)
    s.scan()
    assert removes(s) == [(r["original"], True)]
    in_advance(s, h)
    clock.forward(2 * HOUR)
    s.scan()
    assert cand(s, h)["status"] == "approved" and len(removes(s)) == 1 and checks(s) == []
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [(r["original"], True), (h, False)] and cand(s, other)["status"] == "pending_approval"


@clocked
def test_groups_need_every_member(adv, mocks_mod, clock):
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    a, x = w.roles["original"], w.roles["cross_seed"]
    for h in (a, x):
        t = w.torrent("deluge", h)
        t.seeding_time_s, t.ratio = 5 * 86400, 0.1
    s, _ = adv(w, clean_cross_seeds=True)
    in_advance(s, a)
    assert [m["hash"] for m in cand(s, a)["advance_approval"]["waits_for"]] == [x], cand(s, a)
    make_ready(s, a, x)
    due = to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [], "the cross-seed is ready, but nobody approved it"
    # approved the ordinary way: the other half came in advance, so the whole group waits for the check
    out = s.api.post(f"/candidates/{cand(s, x)['id']}/approve")
    if out["apply_run_id"]:
        s.wait_apply(out["apply_run_id"])
    assert removes(s) == [] and cand(s, a)["advance_approval"]["waits_for"] == []
    assert to_next(s, clock) == due + DAY
    wait_check(s, 2)
    assert [h for h, _ in removes(s)] == [x, a] and removes(s)[-1] == (a, True)


@clocked
def test_group_with_one_member_that_is_not_ready(adv, mocks_mod, clock):
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    a, x = w.roles["original"], w.roles["cross_seed"]
    for h in (a, x):
        t = w.torrent("deluge", h)
        t.seeding_time_s, t.ratio = 5 * 86400, 0.1
    s, _ = adv(w, clean_cross_seeds=True)
    in_advance(s, a, x)
    make_ready(s, a)
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == []
    make_ready(s, x)
    to_next(s, clock)
    wait_check(s, 2)
    assert [h for h, _ in removes(s)] == [x, a]


@clocked
def test_restart_keeps_approvals_and_removes_nothing(adv, mocks_mod, clock):
    w, (a, b) = films(mocks_mod, 2)
    s, _ = adv(w)
    in_advance(s, a, b)
    make_ready(s, a)
    s.scan()

    def approvals() -> dict[str, Any]:
        keep = ("approved_by", "approved_at", "action", "delete_data", "ready_at_when_approved", "expected_removal_at")
        return {h: {k: cand(s, h)["advance_approval"][k] for k in keep} for h in (a, b)}

    before = approvals()
    s.backend.stop()
    s.backend.start()
    clock.forward(2 * MIN)
    no_check(s)
    s.scan()
    assert approvals() == before and removes(s) == []


@clocked
def test_works_with_scheduled_scans_switched_off(adv, mocks_mod, clock):
    """The daily check has its own switch."""
    w, (a,) = films(mocks_mod)
    s, _ = adv(w, scheduler_enabled=False)
    in_advance(s, a)
    make_ready(s, a)
    to_next(s, clock)
    wait_check(s, 1)
    assert removes(s) == [(a, True)]


def test_movie_helper_is_ready(adv, mocks_mod):
    """Guards the fixtures: ``original`` is ready, ``unseeded`` waits for its seed time and ratio only."""
    w, (a,) = films(mocks_mod)
    b, _ = movie(w, "Ready Film")
    s, r = adv(w)
    assert {cand(s, h)["status"] for h in (r["original"], b)} == {"pending_approval"}
    assert cand(s, a)["status"] == "waiting" and set(codes(cand(s, a))) >= {"seed_time_not_met", "ratio_not_met"}
    assert "grace_not_elapsed" not in codes(cand(s, a))
