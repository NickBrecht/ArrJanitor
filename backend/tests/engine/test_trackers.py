"""SPEC 5.7 U2, U3, U5, U6: message classes, several trackers, outage guard. All tracker names are invented."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor.contracts.models import (
    ClientKind,
    ClientSnapshot,
    MessageMeaning,
    ScanSnapshot,
    TrackerClass,
    TrackerState,
)
from arrjanitor.engine import classify_message, classify_trackers, tracker_holds

from ._unreg import GONE, HOST, NOW, mark, status, turned_on, watch
from ._world import World, h

Random = random.Random  # seeded, deterministic test data (not crypto)
U, P, X, B = (
    TrackerClass.UNREGISTERED,
    TrackerClass.TRACKER_PROBLEM,
    TrackerClass.UNKNOWN_ERROR,
    TrackerClass.BLANK,
)
OK, N = TrackerClass.OK, TrackerClass.NOT_OBSERVED


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        # permanent regressions
        ("Unregistered torrent pass", P),
        ("Unregistered torrent_pass", P),
        ("skipping tracker announce (unreachable)", P),
        # unregistered
        ("Unregistered torrent", U),
        ("unregistered torrent.", U),
        ("UNREGISTERED", U),
        ("Torrent not registered with this tracker", U),
        ("This torrent is not registered with this tracker", U),
        ("Torrent not found", U),
        ("Torrent does not exist!", U),
        ("Torrent has been deleted: duplicate", U),
        ("InfoHash not found.", U),
        ("Trumped: a better release exists", U),
        ("Trumped by 123456", U),
        ("Dupe: see the other one", U),
        ("Complete season uploaded: 4711", U),
        # tracker problems, also when they contain an unregistered phrase
        ("Connection timed out", P),
        ("timed out, torrent not found", P),
        ("HTTP 404: torrent not found", P),
        ("Service unavailable, unregistered torrent", P),
        ("Invalid passkey", P),
        ("Unregistered user", P),
        ("Too many requests, slow down", P),
        ("Can’t connect to host", P),
        ("Tracker is down for maintenance", P),
        ("Your client version is on the blacklist", P),
        ("Error", P),
        ("unknown error", P),
        ("Not Found", P),
        ("Torrent not found in cache, please retry", P),
        ("Database error: torrent not found", P),
        ("Tracker is being restored, torrent not found", P),
        ("Unregistered torrent client", P),
        ("Unregistered torrent key", P),
        ("Access denied: unregistered torrent", P),
        ("Not authorized: torrent not found", P),
        # unknown: listed for the owner, never acted on
        ("Other: repacked with more subtitles", X),
        ("Unregistered torrentpass", X),
        ("unregistered for some reason", X),
        ("not trumped by anything", X),
        ("some words nobody has seen", X),
        ("invalidated by staff", X),
        # blank
        ("", B),
        ("  ... ", B),
        ("​", B),
    ],
)
def test_message_classes(message, expected) -> None:
    assert classify_message(message, HOST) is expected
    assert classify_message(message.upper(), None) is expected


def test_owner_marks() -> None:
    other = "Other: repacked"
    removed, ignore = MessageMeaning.REMOVED, MessageMeaning.IGNORE
    assert classify_message(other, HOST, [mark(other, removed)]) is U
    assert classify_message(other, None, [mark(other, removed)]) is U
    assert classify_message(other, HOST, [mark(other, removed, HOST)]) is U
    assert classify_message(other, HOST, [mark(other, removed, HOST.upper() + ".")]) is U
    assert classify_message(other, "elsewhere.example", [mark(other, removed, HOST)]) is X
    assert classify_message(other, None, [mark(other, removed, HOST)]) is X  # which tracker said it is not known
    assert classify_message(other + " twice", HOST, [mark(other, removed)]) is X  # the whole message
    assert classify_message(GONE, HOST, [mark(GONE, ignore)]) is B
    # the mark for this tracker wins over the one for all
    both = [mark(other, removed), mark(other, ignore, HOST)]
    assert classify_message(other, HOST, both) is B and classify_message(other, "elsewhere.example", both) is U
    # digits do not matter; a contradiction means "ignore"
    assert classify_message("Gone 17", HOST, [mark("gone 4", removed)]) is U
    assert classify_message(other, HOST, [mark(other, removed), mark(other, ignore)]) is B


@pytest.mark.parametrize("text", ["Unregistered torrent pass", "skipping tracker announce (unreachable)", "error"])
def test_a_mark_never_turns_a_tracker_problem_into_unregistered(text) -> None:
    for host in (None, HOST):
        assert classify_message(text, HOST, [mark(text, MessageMeaning.REMOVED, host)]) is P
    assert classify_message(text, HOST, [mark(text, MessageMeaning.IGNORE)]) is B


def test_a_problem_phrase_anywhere_beats_every_unregistered_phrase() -> None:
    from arrjanitor.engine import trackers as mod

    rng = Random(4)
    for _ in range(3000):
        bad = rng.choice([p for p in mod._PROBLEM_PHRASES if "#" not in p])
        gone = rng.choice([*mod._UNREGISTERED_PHRASES, *mod._UNREGISTERED_START, "unregistered"])
        words = [gone, bad, *rng.choices(["the", "tracker", "says", "42", "-"], k=rng.randint(0, 4))]
        rng.shuffle(words)
        text = " ".join(words)
        marks = [mark(text, MessageMeaning.REMOVED)] if rng.random() < 0.5 else []
        assert classify_message(text, HOST, marks) is P, text


def _torrents(rows) -> ScanSnapshot:
    w = World()
    for i, kw in enumerate(rows):
        w.torrent(h(i + 1), **kw)
    return w.snapshot()


def _observe(statuses, count, **kw):
    snap = _torrents([dict(tracker_status=statuses, tracker_count=count, **kw)])
    (o,) = classify_trackers(snap, ())
    return o.overall, o.all_trackers


A, C = "https://a.example/x", "https://b.example/x"
SA, SB = status(host="a.example"), status(host="b.example")


@pytest.mark.parametrize(
    ("statuses", "count", "trackers", "expected"),
    [
        ((SA,), 1, (A,), (U, True)),
        ((SA, SB), 2, (A, C), (U, True)),
        # the client does not show every tracker
        ((status(host=None),), 2, (A, C), (U, False)),
        ((SA,), 2, (A, C), (U, False)),
        ((SA,), None, (A,), (U, False)),
        ((SA,), 1, (A, C), (U, False)),  # an announce URL of a tracker nobody reported
        ((status(host=None),), 1, (A,), (U, False)),  # a tracker without a host escapes the outage guard
        # one tracker still has it, or may have it
        ((SA, status("", "b.example", TrackerState.WORKING)), 2, (A, C), (OK, False)),
        ((SA, status("timed out", "b.example")), 2, (A, C), (P, False)),
        ((SA, status("what is this", "b.example")), 2, (A, C), (X, False)),
        ((SA, status("", "b.example", TrackerState.UPDATING)), 2, (A, C), (N, False)),
        ((SA, status("", "b.example", TrackerState.NOT_CONTACTED)), 2, (A, C), (B, False)),
        # nothing to go by
        ((status(GONE, "a.example", TrackerState.WORKING),), 1, (A,), (OK, False)),
        ((status(GONE, "a.example", TrackerState.UPDATING),), 1, (A,), (N, False)),
        ((), 0, (), (B, False)),
        (None, None, (A,), (N, False)),
    ],
)
def test_several_trackers(statuses, count, trackers, expected) -> None:
    assert _observe(statuses, count, trackers=trackers) == expected


def test_same_hash_listed_twice_takes_the_protective_view() -> None:
    w = World()
    for s in (status(), status("", state=TrackerState.WORKING)):
        w.torrent(h(1), tracker_status=(s,), tracker_count=1)
    assert [o.overall for o in classify_trackers(w.snapshot(), ())] == [OK]


# ------------------------------------------------------------------------------------- outage guard


def tracker(host: str, total: int, *groups, message: str = GONE):
    """``total`` torrents on ``host``; each group is (count, TrackerWatch) of unregistered ones."""
    return [(host, message, w) for n, w in groups for _ in range(n)] + [
        (host, None, None) for _ in range(total - sum(n for n, _ in groups))
    ]


def guard(*trackers, marks=(), now=NOW):
    w, watches = World(), {}
    ts = []
    for i, (host, message, wt) in enumerate(x for t in trackers for x in t):
        s = status("", host, TrackerState.WORKING) if message is None else status(message, host)
        t = w.torrent(h(i + 1), trackers=(f"https://{host}/a",), tracker_status=(s,), tracker_count=1)
        ts.append(t)
        if wt is not None:
            watches[(1, t.hash)] = wt
    snap = ScanSnapshot((), (ClientSnapshot(1, ClientKind.DELUGE, "c", NOW, tuple(ts)),))
    return tracker_holds(turned_on(snap, watches, marks=marks), now)


def first_use(watch_a, watch_b, watch_marked):
    b = "b.example"
    marks = (mark("Other: replaced", MessageMeaning.REMOVED, b), mark("Pack made of it", MessageMeaning.REMOVED, b))
    rows_b = tracker(b, 632, (23, watch_marked), message="Other: replaced")
    rows_b += tracker(b, 23, (5, watch_b)) + tracker(b, 5, (2, watch_marked), message="Pack made of it")
    assert len(rows_b) == 660 and sum(m is not None for _, m, _ in rows_b) == 30
    return guard(
        tracker("a.example", 660, (8, watch_a)),
        rows_b,
        tracker("c.example", 113, (1, watch_a)),
        tracker("d.example", 250, (1, watch_a)),
        tracker("e.example", 1825, (1, watch_a)),
        marks=marks,
    )


def test_ordinary_first_use_is_never_held() -> None:
    base = watch(0, 1, baseline=True)
    assert first_use(base, base, base) == []  # setting turned on, everything known at once
    # two wordings marked at the same moment: their streaks keep the time the message was first seen
    assert first_use(watch(3, baseline=True), watch(3, baseline=True), watch(3, baseline=True)) == []
    restarted = watch(1, 4, baseline=True)
    assert first_use(restarted, restarted, restarted) == []
    # A, C, D and E are far from every limit, even as news on one day
    news = watch(0, 1)
    assert first_use(news, base, base) == []


def test_a_whole_tracker_turning_at_once_is_held() -> None:
    for total in (2, 3, 10, 113, 660):
        (hold,) = guard(tracker("a.example", total, (total, watch(0, 1))), tracker("b.example", 50, (1, watch())))
        assert (hold.host, hold.kind, hold.unregistered, hold.total) == ("a.example", "share", total, total)
        assert hold.until is None and len(hold.keys) == total
    # no streak stored yet counts as starting now
    assert len(guard(tracker("a.example", 100, (10, None)))) == 1


@pytest.mark.parametrize(
    ("total", "n", "kind"),
    [
        (1, 1, "share"),  # nothing to compare with
        (2, 2, "share"),
        (10, 1, "share"),  # a tenth of the tracker
        (11, 1, None),
        (113, 1, None),
        (20, 2, "share"),
        (200, 9, None),
        (201, 11, "burst"),
        (221, 11, None),
        (2000, 24, None),
        (2000, 25, "burst"),
    ],
)
def test_guard_limits(total, n, kind) -> None:
    holds = guard(tracker("a.example", total, (n, watch(1, 4))))
    assert [x.kind for x in holds] == ([] if kind is None else [kind])


def test_burst_ends_eight_days_after_its_newest_start() -> None:
    rows = tracker("a.example", 200, (6, watch(3)), (6, watch(2.5)))
    (hold,) = guard(rows)
    assert hold.kind == "burst" and hold.until == NOW + timedelta(days=5.5)
    assert hold.since == NOW - timedelta(days=2.5)
    assert len(guard(rows, now=hold.until - timedelta(seconds=1))) == 1
    assert guard(rows, now=hold.until) == []


def test_burst_window_is_three_days_and_ignores_baseline() -> None:
    spread = [(1, watch(1 + i * 0.4)) for i in range(12)]  # 8 in three days
    assert guard(tracker("a.example", 200, *spread)) == []
    assert guard(tracker("a.example", 1000, (30, watch(1, baseline=True)), (9, watch(1)))) == []
    # an old single one does not become part of a later burst
    (hold,) = guard(tracker("a.example", 200, (1, watch(30)), (10, watch(1))))
    assert len(hold.keys) == 10


def test_a_dead_part_does_not_hold_a_tracker_for_ever() -> None:
    dead = watch(8.1, baseline=True)
    assert guard(tracker("a.example", 100, (30, dead))) == []  # a week and a day after we first saw them
    (hold,) = guard(tracker("a.example", 100, (30, watch(7, baseline=True))))
    assert hold.kind == "share" and hold.until == NOW + timedelta(days=1)
    (hold,) = guard(tracker("a.example", 100, (60, dead)))  # most of the tracker: two weeks
    assert hold.kind == "share" and hold.until == NOW + timedelta(days=14 - 8.1)
    assert guard(tracker("a.example", 100, (60, watch(14)))) == []
    (hold,) = guard(tracker("a.example", 60, (60, watch(400))))  # nothing works: until the owner releases it
    assert hold.until is None and len(hold.keys) == 60
    assert guard(tracker("a.example", 60, (60, watch(400, guard_released=True)))) == []


def test_released_torrents_are_not_held_but_still_count() -> None:
    free = watch(2, guard_released=True)
    assert guard(tracker("a.example", 200, (12, free))) == []
    (hold,) = guard(tracker("a.example", 200, (12, free), (1, watch(1.5))))
    assert len(hold.keys) == 1 and hold.unregistered == 13  # a later one is held again


def test_guard_sees_every_client_and_every_host_that_says_so() -> None:
    w, watches = World(), {}
    for i in range(6):
        t = w.torrent(
            h(i + 1), client=1 + i % 2, trackers=(), tracker_status=(status(host="a.example"),), tracker_count=1
        )  # the listing shows no announce URL
        watches[(t.client_id, t.hash)] = watch(1)
    (hold,) = tracker_holds(turned_on(w.snapshot(), watches), NOW)
    assert (hold.host, hold.total) == ("a.example", 6) and {c for c, _ in hold.keys} == {1, 2}


def test_an_announce_in_progress_does_not_end_a_hold() -> None:
    rows = tracker("a.example", 4, (4, watch(1)))
    w, watches = World(), {}
    for i, (host, _, wt) in enumerate(rows):
        s = status("", host, TrackerState.UPDATING) if i < 3 else status(host=host)
        t = w.torrent(h(i + 1), trackers=(f"https://{host}/a",), tracker_status=(s,), tracker_count=1)
        watches[(1, t.hash)] = wt
    (hold,) = tracker_holds(turned_on(w.snapshot(), watches), NOW)
    assert hold.unregistered == 4


def test_setting_off_has_no_holds() -> None:
    snap = _torrents([dict(tracker_status=(status(),), tracker_count=1)] * 1)
    assert tracker_holds(snap, NOW) == [] and tracker_holds(dataclasses.replace(snap, clients=()), NOW) == []
