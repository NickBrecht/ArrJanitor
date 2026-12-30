"""E2E: the library is read once per run and not again before a removal (known limit). Nothing may make that window
longer: Prowlarr is asked after the removals, and in every kind of run that removes something the time from the last
answer of the library to the first removal is what it was in 2.0.0-rc.6."""

from __future__ import annotations

import pytest

from .gap import Timeline
from .safety import DAY, HOUR, age, approve, cand, force, in_advance, make_ready, removes, settle, turn_on, unseeded
from .second_opinion import connect, other_releases, site
from .test_daily_check import adv, to_next, wait_check  # noqa: F401 - adv is a fixture

RC6 = 5.1  # seconds, measured with 2.0.0-rc.6 in the same world, three times each: 5.1 or 5.2 in all four kinds
MARGIN = 2.0  # for a loaded machine


@pytest.mark.parametrize("backend_env", ["clocked"], indirect=True)
@pytest.mark.parametrize("kind", ["scan", "apply", "daily", "force"])
def test_the_library_is_not_older_than_in_rc6_when_something_is_removed(adv, mocks_mod, clock, kind):  # noqa: F811
    w, (dead,) = site(mocks_mod)
    other_releases(w, 3)
    film = unseeded(w, "Birch Harbor", new=30 * DAY)
    s, r = adv(w)
    turn_on(s, {})
    settle(s)
    connect(s)
    in_advance(s, film)
    s.mocks.set_fault("prowlarr", "slow", paths=["/api/v1/search"], delay_s=8)
    age(s, DAY + HOUR)
    line = Timeline(s)
    want: list[tuple[str, bool]] = [(r["original"], True)]
    if kind == "scan":
        s.settings(mode="auto")
        s.scan()
    elif kind == "apply":
        approve(s, r["original"])
    elif kind == "daily":
        make_ready(s, film)
        to_next(s, clock)
        wait_check(s, 1)
        want = [(film, True)]
    else:
        assert force(s, film)["status"] == "done"
        want = [(film, True)]
    assert removes(s) == want and cand(s, dead)["status"] == "pending_approval"
    gap = line.gap()
    assert "prowlarr" not in line.before_removal(), "Prowlarr is asked when everything is removed"
    assert gap <= RC6 + MARGIN, f"{gap:.1f} s, rc.6: {RC6} s"
    searched = any(name == "prowlarr" for _, name, _ in line.seen)
    assert searched is (kind in ("scan", "daily")), "apply and forced runs never search"
