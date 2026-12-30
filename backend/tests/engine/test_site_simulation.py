"""SPEC 10 (2.1): 270 outages combined with everything a site can show. Counted is what "show only" would remove; none
of these torrents was ever deleted. ``_site.py`` holds the model, ``_outage.py`` the tracker."""

from __future__ import annotations

import pytest

from arrjanitor.contracts.prowlarr import SearchStatus

from ._outage import NOT_FOUND, OK
from ._site import Checker, Shown, Site, the_270_outages, timeline, with_site


@pytest.fixture(scope="module")
def outages():
    """Two scans a day. Only trackers on which a torrent comes near to being offered are kept."""
    out = []
    for number, o, host, n, says in the_270_outages():
        moments, ts = timeline(n, [0, 96, *range(108, 100 + o.hours + 18, 12)], says)
        if moments:
            out.append((number, o, host, moments, ts))
    return out


def count(outages, site: Site | None, world: int = 0) -> tuple[int, int, int]:
    """(outages in which a living torrent is offered, in which one would be removed, torrents that would be)."""
    offered, removed, torrents = set(), set(), 0
    for number, o, host, moments, ts in outages:
        shown = site and Shown(site, (world, number, host), {}, (o.start, o.start + o.hours + 2))
        a, b = with_site(moments, ts, Checker(shown) if shown else None)
        offered |= {number} if a else set()
        removed |= {number} if b else set()
        torrents += len(b)
    return len(offered), len(removed), torrents


def test_without_a_site_17_outages_get_through(outages) -> None:
    assert count(outages, None) == (17, 17, 29)


@pytest.mark.parametrize(
    ("site", "offered"),
    [
        (Site(), 0),  # truthful with hashes: the torrents are found, so they are not even offered
        (Site(stale=72), 0),
        (Site(hashes=False), 17),
        (Site(status=SearchStatus.INDEXER_DOWN), 17),
        (Site(status=SearchStatus.LIMIT), 17),
        (Site(down_in_outage=True), 17),
        (Site(empty=1.0), 17),
        (Site(cut=1.0), 17),
        (Site(cut=1.0, narrow_helps=True), 0),
        (Site(false_absent=1.0, sticky=True), 17),  # shows nothing of ours at all: the control sees that
    ],
)
def test_a_site_that_does_not_lie_removes_nothing(outages, site, offered) -> None:
    assert count(outages, site) == (offered, 0, 0)


@pytest.mark.parametrize(
    ("site", "most"),
    [
        (Site(false_absent=1 / 24), 0.5),  # measured over 100 worlds: 0.13 torrents
        (Site(false_absent=1 / 12), 1.0),  # 0.33
        (Site(false_absent=1 / 24, sticky=True), 2.5),  # 1.15: the second check does not help
        (Site(false_absent=1 / 12, sticky=True), 4.5),  # 2.23
        (Site(empty=1 / 24, cut=5 / 24, false_absent=1 / 24, sticky=True), 2.0),  # as measured
        (Site(empty=1 / 24, cut=5 / 24, narrow_helps=True, false_absent=1 / 24, sticky=True), 2.5),
    ],
)
def test_false_absences(outages, site, most) -> None:
    """Known limit, of 29 torrents: a title that the site never shows, in an outage that nothing recognises. It is never
    worse than the tracker's message alone, but not nothing."""
    worlds = [count(outages, site, w) for w in range(12)]
    assert all(r <= o <= 17 and t < 29 for o, r, t in worlds)
    assert sum(t for _, _, t in worlds) / len(worlds) <= most


@pytest.mark.parametrize(
    ("n", "deleted", "site", "offered", "removed"),
    [
        (100, 3, None, 2.1, 2.1),
        (100, 3, Site(), 2.1, 2.1),  # the two checks fit into the 48 hours
        (100, 3, Site(hashes=False), 2.1, 2.1),
        (100, 3, Site(stale=72), 3.1, 4.1),
        (10, 1, Site(), 8.1, 8.1),  # searched while the tracker is held, too
        (5, 1, Site(), 8.1, None),  # only 4 others
        (100, 3, Site(cut=1.0), 2.1, None),
        (100, 3, Site(cut=1.0, narrow_helps=True), 2.1, 2.1),  # two searches each
        (400, 15, Site(), 2.1, 4.1),  # more than ten searches a day are needed
    ],
)
def test_real_deletions(n, deleted, site, offered, removed) -> None:
    """Days from the deletion until all of them are offered, and until all would be removed. Four scans a day."""
    gone = {i: 101.0 for i in range(deleted)}
    moments, ts = timeline(
        n,
        [0, 96, *range(102, 100 + 24 * 11, 6)],
        lambda i, hour: NOT_FOUND if i in gone and hour >= gone[i] else OK,
        hold_days=8,  # so that the ones on small trackers are offered at all (5.7 U5)
    )
    a, b = with_site(moments, ts, Checker(Shown(site, 1, gone)) if site else None)
    assert set(a) == set(gone) and max((x - 101) / 24 for x in a.values()) == pytest.approx(offered, abs=0.2)
    if removed is None:
        assert b == {}
    else:
        assert set(b) == set(gone) and max((x - 101) / 24 for x in b.values()) == pytest.approx(removed, abs=0.3)


def test_a_look_every_three_hours_and_the_daily_scan_offers() -> None:
    """SPEC 7.1 S2. Looking every 3 h lets 21 outages through when a torrent is offered at once, because the end of the
    48 h is noticed sooner. Offered only by the daily full scan it is no worse than two scans a day (17 outages, 29)."""
    at_once, daily, torrents = set(), set(), 0
    for number, o, _, n, says in the_270_outages():
        moments, _ = timeline(n, [0, 96, *range(100, 100 + o.hours + 18, 3)], says)
        if any(m.eligible for m in moments):
            at_once.add(number)
        offered = {i for m in moments if (int(m.hour) - 112) % 24 == 0 for i in m.eligible}
        if offered:
            daily.add(number)
            torrents += len(offered)
    assert len(at_once) == 21 and len(daily) <= 17 and torrents <= 29
