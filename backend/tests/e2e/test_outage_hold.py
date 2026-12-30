"""E2E: how a suspected tracker outage ends (SPEC 5.7 U5, 2.1.0-rc.2). By default only when the tracker works again or
the owner releases it; by time only if the owner switched that on, and then for each torrent by its own start."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from .harness import Stack
from .safety import (
    DAY,
    HOUR,
    LONE,
    UNREGISTERED,
    age,
    announce,
    base,
    cand,
    codes,
    confirm,
    in_advance,
    lone,
    make_ready,
    preview,
    removes,
    start,
    take_out,
    tracker,
    turn_on,
    unseeded,
)
from .test_daily_check import adv, clocked, to_next, wait_check  # noqa: F401 - adv is a fixture

OK, TIMEOUT = "Announce OK", "Error: Connection timed out"
READY = {"pending_approval", "eligible", "approved"}


@pytest.fixture
def tracked(stack, mocks_mod) -> Callable[..., tuple[Stack, list[str], list[str]]]:
    """``tracked(working, dead, **settings)`` -> (stack, working, about to die), automatic mode, one scan done. The
    second list answers OK until ``dies``."""

    def make(working: int, dead: int, **settings: Any) -> tuple[Stack, list[str], list[str]]:
        w = base(mocks_mod, protector=False)
        hs = [lone(w, f"t{n}", status=OK, company_size=0) for n in range(working + dead)]
        s, r = start(stack, w, mode="auto")
        turn_on(s, r, unregistered_min_scans=3, unregistered_min_hours=48, **settings)
        s.scan()
        return s, hs[dead:], hs[:dead]

    return make


def says(s: Stack, hs: list[str], text: str) -> None:
    for h in hs:
        tracker(s, h, text)


def dies(s: Stack, *hs: str) -> None:
    says(s, list(hs), UNREGISTERED)
    s.scan()


def later(s: Stack, delta: timedelta, step: timedelta = 10 * DAY) -> None:
    """Time passes; the streaks get the scans they need."""
    while delta > timedelta(0):
        age(s, min(step, delta))
        s.scan()
        delta -= step


def offered(s: Stack) -> set[str]:
    return {c["hash"] for c in s.api.page("/candidates", kind="unregistered") if c["status"] in READY}


def hold(s: Stack) -> dict[str, Any] | None:
    return next((x for x in s.api.get("/dashboard")["tracker_holds"] if x["tracker_host"] == LONE), None)


def release(s: Stack) -> int:
    return s.api.post("/unregistered/holds/release", {"tracker_host": LONE})["released"]


def none_removed(s: Stack, hs: list[str]) -> None:
    assert not {h for h, _ in removes(s)} & set(hs), removes(s)


SIZES = {"the only one": (0, 1), "small": (5, 1), "burst": (190, 15), "everything": (0, 8)}


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("end", ["release", "works again"])
def test_never_by_time_alone(tracked, size, end):
    s, working, dead = tracked(*SIZES[size])
    dies(s, *dead)
    for _ in range(3):
        later(s, 40 * DAY, 20 * DAY)
        assert offered(s) == set() and hold(s)["held"] == len(dead) and hold(s)["until"] is None, hold(s)
    c = cand(s, dead[0])
    assert c["status"] == "waiting" and "unregistered_tracker_hold" in codes(c) and c["eligible_at"] is None, c
    text = " ".join(x["message"] for x in c["reasons"] if x["code"] == "unregistered_tracker_hold")
    assert "release" in text and " UTC" not in text, text
    s.api.post(f"/candidates/{c['id']}/approve", expect=409)
    if end == "release":
        assert release(s) == len(dead)
        s.scan()
        assert offered(s) == set(dead) and hold(s) is None
        later(s, 20 * DAY)
        assert offered(s) == set(dead), "released stays released"
    else:
        says(s, dead, OK)
        s.scan()
        assert offered(s) == set() and hold(s) is None
        assert all(cand(s, h)["status"] in ("not_superseded", "gone") for h in dead)
    none_removed(s, dead)


def test_when_most_work_again_the_rest_starts_over(tracked):
    """15 of 205, 12 of them come back: 3 are ordinary deletions, with 48 hours from now."""
    s, _, dead = tracked(190, 15)
    dies(s, *dead)
    later(s, 30 * DAY)
    says(s, dead[3:], OK)
    s.scan()
    assert hold(s) is None and offered(s) == set()
    since = datetime.fromisoformat(cand(s, dead[0])["unregistered"]["since"])
    assert datetime.now(since.tzinfo) - since < HOUR, "their streaks start again"
    age(s, 47 * HOUR)
    s.scan()
    s.scan()
    assert offered(s) == set()
    age(s, 2 * HOUR)
    s.scan()
    assert offered(s) == set(dead[:3])
    none_removed(s, dead)


@pytest.mark.parametrize("others", [5, 18])
def test_each_torrent_has_its_own_days(tracked, others):
    """``b`` turned five days after ``a``. With 18 others ``b`` alone is less than a tenth: that ``a`` was let go
    does not mean that the tracker works again, so ``b`` keeps its start and its 14 days."""
    s, _, (a, b) = tracked(others, 2, outage_hold_expires=True, outage_hold_days=14)
    dies(s, a)
    age(s, 5 * DAY)
    dies(s, b)
    if others == 18:
        assert hold(s)["held"] == 2, hold(s)
    started = datetime.fromisoformat(cand(s, b)["unregistered"]["since"])
    later(s, 8 * DAY, 4 * DAY)
    assert offered(s) == set()
    age(s, DAY + HOUR)
    s.scan()
    assert offered(s) == {a}, "after 14 days"
    c = cand(s, b)
    moved = started - datetime.fromisoformat(c["unregistered"]["since"])
    assert timedelta(days=9) < moved < timedelta(days=9, hours=2), f"the start of b was changed: {moved}"
    assert c["status"] == "waiting", c
    later(s, 5 * DAY, 2 * DAY)
    assert offered(s) == {a, b}
    none_removed(s, [a, b])


@pytest.mark.parametrize("how", ["leaves the client", "forced"])
def test_one_that_goes_does_not_free_the_others(tracked, how):
    """Two of twenty are held and the switch is off. One is removed. The tracker did not get better by that: the other
    one is still held, for months."""
    s, _, (a, b) = tracked(18, 2)
    dies(s, a, b)
    later(s, 12 * DAY, 4 * DAY)
    assert hold(s)["held"] == 2 and offered(s) == set()
    if how == "forced":
        s.settings(mode="manual")
        s.scan()
        p = preview(s, a)
        assert p["token"] and "unregistered_tracker_hold" in {o["code"] for o in p["items"][0]["overrides"]}, p
        assert confirm(s, p["token"])["status"] == "done"
    else:
        take_out(s, a)
    s.scan()
    later(s, 40 * DAY)
    assert offered(s) == set(), cand(s, b)
    assert {h for h, _ in removes(s)} & {a, b} == ({a} if how == "forced" else set())


def test_a_held_one_that_was_replaced_is_removed_and_frees_nobody(stack, mocks_mod):
    """U9: ``a`` was also replaced by a better release, so automatic mode removes it by that rule, hold or not."""
    w = base(mocks_mod, protector=False)
    a = w.roles["original"]
    w.torrent("deluge", a).trackers = announce(LONE)
    hs = [lone(w, f"t{n}", status=OK, company_size=0) for n in range(19)]
    s, r = start(stack, w, mode="report")
    turn_on(s, r, unregistered_min_scans=3, unregistered_min_hours=48)
    s.scan()
    dies(s, a, hs[0])
    assert hold(s)["held"] == 2, hold(s)
    s.settings(mode="auto")
    s.scan()
    assert [h for h, _ in removes(s)] == [a]
    later(s, 40 * DAY)
    assert offered(s) == set() and hold(s)["held"] == 1


def test_real_deletions_on_a_held_tracker_wait_too(tracked):
    """By design: while the outage is suspected, what the tracker says about others is no better."""
    s, working, dead = tracked(190, 15)
    dies(s, *dead)
    later(s, 12 * DAY, 4 * DAY)
    real = working[:2]
    dies(s, *real)
    later(s, 20 * DAY)
    assert offered(s) == set() and hold(s)["held"] == 17, hold(s)
    assert release(s) == 17
    s.scan()
    assert offered(s) == {*dead, *real}
    none_removed(s, [*dead, *working])


@pytest.mark.parametrize(("size", "left", "waits"), [(20, 1, False), (20, 2, True), (10, 1, True), (100, 9, False)])
def test_recovered_with_some_real_deletions_left(tracked, size, left, waits):
    """The whole tracker failed and works again; ``left`` of its torrents really are gone. Below a tenth they are
    offered 48 hours after the recovery, from a tenth on the owner has to look."""
    s, _, hs = tracked(0, size)
    dies(s, *hs)
    later(s, 5 * DAY, DAY)
    says(s, hs[left:], OK)
    s.scan()
    assert offered(s) == set()
    age(s, 47 * HOUR)
    s.scan()
    s.scan()
    assert offered(s) == set()
    age(s, 2 * HOUR)
    s.scan()
    if not waits:
        assert offered(s) == set(hs[:left]) and hold(s) is None, hold(s)
    else:
        later(s, 40 * DAY)
        assert offered(s) == set() and hold(s)["held"] == left and hold(s)["can_release"], hold(s)
        release(s)
        s.scan()
        assert offered(s) == set(hs[:left])
    none_removed(s, hs)


@pytest.mark.parametrize(("gone", "waits"), [(3, False), (12, True)])
def test_the_owner_removes_some_during_a_hold(tracked, gone, waits):
    """30 of 100 are held. He removes ``gone`` with "Remove now", then the tracker recovers and one stays deleted. After
    a tenth or more removed nobody can tell any more whether that was an outage: the last one waits for a release."""
    s, _, dead = tracked(70, 30)
    dies(s, *dead)
    later(s, 2 * DAY, DAY)
    s.settings(mode="manual")
    s.scan()
    p = preview(s, *dead[:gone])
    assert p["token"], p
    assert confirm(s, p["token"])["status"] == "done"
    last = dead[-1]
    says(s, dead[gone:-1], OK)
    s.scan()
    later(s, 3 * DAY, DAY)
    assert offered(s) == (set() if waits else {last}), hold(s)
    if waits:
        assert hold(s)["held"] == 1 and release(s) == 1
        s.scan()
        assert offered(s) == {last}
    assert {h for h, _ in removes(s)} - {s.world.roles["original"]} == set(dead[:gone])


@pytest.mark.parametrize("change", [{"outage_hold_expires": False}, {"outage_hold_days": 60}], ids=["off", "longer"])
def test_changing_the_setting_later_holds_nothing_again(tracked, change):
    s, _, (a, b) = tracked(5, 2, outage_hold_expires=True, outage_hold_days=5)
    dies(s, a)
    later(s, 6 * DAY, 3 * DAY)
    assert offered(s) == {a}
    s.settings(**change)
    later(s, 3 * DAY, DAY)
    assert offered(s) == {a} and hold(s) is None
    dies(s, b)
    later(s, 12 * DAY, 4 * DAY)
    assert offered(s) == {a} and hold(s)["held"] == 1, "a new one is held as the setting says now"
    none_removed(s, [a, b])


def test_switched_on_while_something_is_held_for_long(tracked):
    s, _, dead = tracked(5, 3)
    dies(s, *dead)
    later(s, 20 * DAY)
    assert offered(s) == set()
    s.settings(outage_hold_expires=True)
    s.scan()
    assert offered(s) == set(dead), "14 days are over"
    s.settings(outage_hold_expires=False)
    s.scan()
    assert offered(s) == set(dead)
    none_removed(s, dead)


@pytest.mark.parametrize(("working", "dead"), [(27, 3), (4, 5)])
@pytest.mark.parametrize("then", [{"outage_hold_expires": False}, {"outage_hold_days": 14}], ids=["off", "14 days"])
def test_first_run_as_advised(stack, mocks_mod, working, dead, then):
    """Everything was deleted long ago when the function is switched on. Two days, then 14 or off."""
    w = base(mocks_mod, protector=False)
    hs = [lone(w, f"t{n}", status=UNREGISTERED if n < dead else OK, company_size=0) for n in range(working + dead)]
    s, r = start(stack, w, mode="manual")
    turn_on(s, r, unregistered_min_scans=3, unregistered_min_hours=48, outage_hold_expires=True, outage_hold_days=2)
    s.scan()
    s.scan()
    assert offered(s) == set()
    age(s, 49 * HOUR)
    s.scan()
    assert offered(s) == set(hs[:dead]), "the list the owner goes through"
    s.settings(**then)
    later(s, 3 * DAY, DAY)
    assert offered(s) == set(hs[:dead])
    fresh = hs[dead : dead + max(1, working // 8)]
    dies(s, *fresh)
    later(s, 5 * DAY, 2 * DAY)
    assert not offered(s) & set(fresh), "now an outage is held again"
    none_removed(s, hs)


@pytest.mark.parametrize("answer", ["not found", "not found and timeouts"])
@pytest.mark.parametrize("days", [None, 14, 2])
def test_a_tracker_that_fails_for_ten_days(tracked, answer, days):
    """All 40 torrents, automatic mode. Two days are no protection, as the page says, but even then nothing is removed.
    Where many time out the setting does not matter: such a tracker is not believed at all."""
    s, hs, _ = tracked(40, 0, **({} if days is None else {"outage_hold_expires": True, "outage_hold_days": days}))
    says(s, hs, UNREGISTERED)
    if answer != "not found":
        says(s, hs[10:], TIMEOUT)
    s.scan()
    for _ in range(5):
        later(s, 2 * DAY)
        got = offered(s)
        assert got <= set(hs) if days == 2 and answer == "not found" else got == set(), (days, len(got))
    if days == 2 and answer == "not found":
        assert offered(s) == set(hs)
    says(s, hs, OK)
    s.scan()
    s.scan()
    assert offered(s) == set() and hold(s) is None
    none_removed(s, hs)


@clocked
@pytest.mark.parametrize("days", [None, 5])
def test_approved_in_advance_while_held(adv, mocks_mod, clock, days):  # noqa: F811
    """The daily check removes it when the hold is over, never earlier; without the setting not at all."""
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead", status=OK, company_size=5)
    control = unseeded(w, "Control Film", new=30 * DAY)
    s, r = adv(w)
    turn_on(s, r, unregistered_min_scans=2, unregistered_min_hours=24)
    if days is not None:
        s.settings(outage_hold_expires=True, outage_hold_days=days)
    s.scan()
    tracker(s, h, UNREGISTERED)
    s.scan()
    s.api.post(f"/candidates/{cand(s, h)['id']}/approve", {"in_advance": True}, expect={200, 409})
    approved = cand(s, h)["advance_approval"] is not None
    in_advance(s, control)
    for n in range(1, 4):
        to_next(s, clock)
        wait_check(s, n)
        assert h not in dict(removes(s)), f"day {n}"
    make_ready(s, control)
    clock.forward(3 * DAY)
    wait_check(s, 4)
    got = dict(removes(s))
    assert control in got and (h in got) is (approved and days is not None), (got, approved, cand(s, h))
    if days is None:
        assert cand(s, h)["status"] in ("waiting", "approved") and hold(s)["held"] == 1
