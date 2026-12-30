"""E2E: torrents their tracker deleted (SPEC 5.7, setting ``clean_unregistered``), real backend + localhost mocks.

The clock is the real one, so streaks are aged with ``shift_back`` on ``unregistered_watch`` (server stopped).
Unless a test is about the thresholds, it uses 2 scans and 1 hour.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import pytest

from .harness import Stack
from .safety import (
    CLIENTS,
    DAY,
    HOUR,
    LONE,
    TRACKER_A,
    TRACKER_B,
    TRACKER_C,
    UNREGISTERED,
    age,
    announce,
    approve,
    base,
    codes,
    company,
    lone,
    movie,
    only_removals,
    put_back,
    removes,
    rows,
    scenario,
    settle,
    start,
    take_out,
    tracker,
    turn_on,
    world,
)


@pytest.fixture
def unreg(stack):
    """``unreg(world, **settings)``: a started stack with the feature on (2 scans, 1 hour)."""

    def make(w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
        return turn_on(*start(stack, w), **settings)

    return make


# ----------------------------------------------------------------------------------------- setting off (default)


def test_setting_off_reads_and_stores_nothing_about_trackers(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "unregistered_wordings"), mode="auto")
    assert s.api.get("/settings")["clean_unregistered"] is False
    s.scan()
    s.scan()
    assert set(s.candidates()) == {r["original"]}
    assert removes(s) == [(r["original"], False)]
    for t in s.torrents().values():
        assert t.get("tracker_status", []) == [] and not any(c.startswith("unregistered") for c in codes(t)), t
    db, log, api = everything(s)
    for text in ("nregistered torrent", "Season Uploaded", "superior source", "repacked with more"):
        assert text not in log and text not in api and text.encode() not in db, text


# ------------------------------------------------------------------------------------------------- U2: wordings

# phrase lists of SPEC 5.7 U2, written from the SPEC (not imported from the engine)
PROBLEM_WORDS = """Tracker unreachable|skipping tracker announce (unreachable)|operation timed out|timeout
|connection closed|refused|reset by peer|cannot connect|could not connect|cannot resolve
|could not resolve|host not found
|name resolution failure|ssl handshake|tls alert|certificate has expired|HTTP 503|http error|http status 500
|error code 7|bad gateway|service unavailable|site maintenance|tracker offline|tracker is down
|down for a while|temporarily closed
|please try again later|rate limit exceeded|too many requests|slow down|min interval 1800|announce interval too short
|unauthorized|forbidden|authentication failure|no permission|passkey not valid|pass key missing|torrent pass missing
|torrent_pass missing|auth key missing|account disabled|banned|unregistered user|unknown user|user not found
|please retry|database error|database is being restored|restoring from backup|cache miss
|access denied|not authorized|torrent client is outdated|torrent key wrong|client not allowed
|client not on whitelist|client on blacklist|client version too old|invalid info
|Unregistered torrent pass|Torrent not found: tracker is offline|Unregistered torrent, account disabled"""
PROBLEM_WHOLE = ["error", "failed", "failure", "unknown", "unknown error", "not found", "none"]
REMOVED = [
    "Unregistered torrent",
    "Unregistered torrent: Dupe: https://tracker-b.example.net/torrents/1001",
    "UNREGISTERED TORRENT",
    "torrent not registered with this tracker",
    "Announce result: torrent is not registered",
    "Torrent not found",
    "This torrent does not exist",
    "This torrent has been deleted",
    "torrent was deleted by staff",
    "torrent has been removed",
    "The torrent is no longer registered",
    "InfoHash not found.",
    "Unregistered",
    "Trumped: superior source, see comps: https://tracker-b.example.net/comparisons/1002",
    "trumped by a better release",
    "Dupe: https://tracker-b.example.net/torrents/1004",
    "Complete Season Uploaded: https://tracker-b.example.net/torrents/1003",
]
UNKNOWN = [
    "Other: repacked with more subtitles",
    "This release was trumped by another one",  # "trumped by" only counts at the start
    "marked as unregistered by the site",  # "unregistered" alone only counts as the whole message
    "A dupe: see the forum",
    "Torrent is dead",
]


def _wordings() -> dict[str, tuple[str, str]]:
    """host -> (raw message, class); one tracker per message so that the outage guard stays out of it."""
    out: dict[str, tuple[str, str]] = {}
    problems = [p.strip() for p in PROBLEM_WORDS.replace("\n", "").split("|")] + PROBLEM_WHOLE
    for group, cls in ((problems, "tracker_problem"), (REMOVED, "unregistered"), (UNKNOWN, "unknown_error")):
        for text in group:
            out[f"t{len(out):02d}.example.net"] = (text, cls)
    return out


@pytest.mark.parametrize("client", CLIENTS)
def test_every_wording(unreg, mocks_mod, client):
    w = base(mocks_mod, client)
    words = _wordings()
    for host, (text, _) in words.items():
        lone(w, host, client=client, status=f"Error: {text}", host=host, company_size=11)
    lone(w, "blank", client=client, status="", host="blank.example.net", company_size=11)
    lone(w, "sent", client=client, status="Announce Sent", host="sent.example.net", company_size=11)
    # about 1,100 torrents: qBittorrent asks for each one, so the budget per scan must cover them all
    s, r = unreg(w, mode="auto", file_fetch_pause_ms=0, file_fetch_max_batches=20)
    settle(s)
    got = {(m["tracker_host"], m["builtin_class"]) for m in s.api.get("/unregistered/messages")}
    want = {(host, cls) for host, (_, cls) in words.items()}
    assert got == want, {"missing": sorted(want - got), "extra": sorted(got - want)}

    c = {h: x for h, x in s.candidates().items() if x["kind"] == "unregistered"}
    removed = {r[host]: text for host, (text, cls) in words.items() if cls == "unregistered"}
    assert set(c) == set(removed), {t[1] for h, t in words.items() if (r[h] in c) != (r[h] in removed)}
    assert {x["status"] for x in c.values()} == {"pending_approval"}
    for h, text in removed.items():
        assert c[h]["unregistered"]["scans"] == 2 and c[h]["summary"], c[h]
        assert "example.net/" not in json.dumps(c[h]), f"link of {text!r} kept"
    assert not (set(removed) & {h for h, _ in removes(s)}), "removed without an approval"


def test_scenario_wordings_in_deluge(unreg, mocks_mod):
    """The texts seen in Deluge, all on one tracker; enough healthy torrents there to stay below the 10 % guard."""
    w = scenario(mocks_mod, "unregistered_wordings")
    for n in range(120):
        lone(w, f"ok{n}", status="Announce OK", host=TRACKER_B, company_size=0)
    s, r = unreg(w, mode="auto")
    settle(s)
    c = {h: x for h, x in s.candidates().items() if x["kind"] == "unregistered" and x["status"] != "waiting"}
    want = ("unregistered", "dupe", "not_registered", "does_not_exist", "trumped", "season_uploaded")
    assert set(c) == {r[k] for k in want}
    # two trackers: Deluge only shows one text, so nobody knows what the other one says
    two = s.candidates()[r["two_trackers_one_unregistered"]]
    assert two["status"] == "waiting" and "unregistered_other_trackers" in codes(two), two
    assert not {h for h, _ in removes(s)} - {r["original"]}


@pytest.mark.parametrize("client", ["qbittorrent", "transmission"])
def test_second_tracker_that_works_protects(unreg, mocks_mod, client):
    w = base(mocks_mod, client)
    h = lone(w, "two", client=client)
    w.torrent(client, h).trackers += announce("tracker-other.example.org")
    s, _ = unreg(w, mode="auto")
    settle(s)
    assert h not in s.candidates()


# -------------------------------------------------------------------------------------------- U3: the owner's marks


def test_marks(unreg, mocks_mod):
    w = base(mocks_mod)
    odd = lone(w, "odd", status="Error: Other: repacked with more subtitles", host="t1.example.net")
    same = lone(w, "same", status="Error: Other: repacked with more subtitles", host="t2.example.net")
    down = lone(w, "down", status="Error: Tracker is down", host="t3.example.net")
    real = lone(w, "real", host="t4.example.net")
    s, _ = unreg(w, mode="auto")
    settle(s)
    assert {h for h, x in s.candidates().items() if x["kind"] == "unregistered"} == {real}

    text = "Other: repacked with more subtitles"
    s.api.post("/unregistered/marks", {"message": "Tracker is down", "meaning": "removed"}, expect=409)
    s.api.post("/unregistered/marks", {"message": text, "tracker_host": "t1.example.net", "meaning": "removed"})
    s.api.post("/unregistered/marks", {"message": "Unregistered torrent", "meaning": "ignore"})
    s.scan()
    c = s.candidates()
    # marking is not a tracker event: the streak counts from when the message was first seen (three scans ago)
    assert c[odd]["unregistered"]["scans"] == 3, c[odd]
    assert same not in c and down not in c
    assert c[real]["status"] == "not_superseded", c[real]
    assert c[odd]["status"] == "pending_approval", c[odd]

    mark = next(m for m in s.api.get("/unregistered/marks") if m["tracker_host"] == "t1.example.net")
    s.api.request("DELETE", f"/unregistered/marks/{mark['id']}")
    s.scan()
    assert s.candidates()[odd]["status"] == "not_superseded"
    assert {h for h, _ in removes(s)} <= {w.roles["original"]}


# ------------------------------------------------------------------------------------------------ U4: persistence


def test_needs_both_scans_and_hours(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="auto", unregistered_min_scans=3, unregistered_min_hours=48)

    def state() -> tuple[str, int]:
        c = s.candidates()[h]
        return c["status"], c["unregistered"]["scans"]

    s.scan()
    s.scan()
    s.scan(dry_run=True)  # dry runs count
    s.scan()
    assert state() == ("waiting", 4) and "unregistered_not_persistent" in codes(s.candidates()[h])
    age(s, 47 * HOUR)
    s.scan()
    assert state() == ("waiting", 5)
    age(s, 2 * HOUR)
    s.scan()
    assert state() == ("pending_approval", 6)
    assert h not in dict(removes(s))


def test_two_far_apart_scans_are_not_enough(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, unregistered_min_scans=3, unregistered_min_hours=48)
    settle(s, 30 * DAY)
    assert s.candidates()[h]["status"] == "waiting"


@pytest.mark.parametrize(("status", "resets"), [("", True), ("Announce OK", True), ("Announce Sent", False)])
def test_what_resets_a_streak(unreg, mocks_mod, status, resets):
    """A client restart blanks the message and restarts the clock; an announce in progress does not."""
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="auto")
    settle(s)
    assert s.candidates()[h]["status"] == "pending_approval"
    tracker(s, h, status)
    s.scan()
    c = s.candidates()[h]
    if resets:
        assert c["status"] == "not_superseded", c
    else:
        assert c["status"] == "waiting" and "unregistered_not_confirmed" in codes(c), c
    tracker(s, h, UNREGISTERED)
    s.scan()
    c = s.candidates()[h]
    assert (c["status"], c["unregistered"]["scans"]) == (("waiting", 1) if resets else ("pending_approval", 3)), c


def test_partial_runs_do_not_count(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w)
    s.scan()
    s.mocks.set_fault("radarr", "http500")
    s.scan(expect_status="partial")
    s.mocks.set_fault("radarr", None)
    age(s, 2 * HOUR)
    s.scan()
    assert s.candidates()[h]["unregistered"]["scans"] == 2


def test_one_run_counts_once_even_when_it_reads_the_trackers_again(unreg, mocks_mod):
    """A run that acts lists the clients several times (7, Before acting); that is still one scan."""
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, r = unreg(w, mode="auto", unregistered_min_scans=5)
    s.scan()
    assert removes(s) == [(r["original"], False)]
    assert s.candidates()[h]["unregistered"]["scans"] == 1


# ----------------------------------------------------------------------------------------------- U5: outage guard


def test_whole_tracker_unregistered_at_once(unreg, mocks_mod):
    w = scenario(mocks_mod, "unregistered_whole_tracker")
    on_b = {t.hash for t in w.clients["deluge"].torrents if TRACKER_B in str(t.trackers)}
    assert len(on_b) == 13
    s, _ = unreg(w, mode="auto")
    settle(s, 30 * DAY)  # time alone does not end it
    c = s.candidates()
    for h in on_b:
        assert c[h]["status"] == "waiting" and "unregistered_tracker_hold" in codes(c[h]), c[h]
    (hold,) = s.api.get("/dashboard")["tracker_holds"]
    assert (hold["tracker_host"], hold["kind"], hold["unregistered"], hold["total"], hold["held"]) == (
        TRACKER_B,
        "share",
        13,
        13,
        13,
    ), hold
    one = sorted(on_b)[0]
    approve(s, one, expect=409)
    s.api.post("/unregistered/holds/release", {"tracker_host": TRACKER_C}, expect=404)

    assert s.api.post("/unregistered/holds/release", {"tracker_host": TRACKER_B})["released"] == 13
    s.scan()
    assert {s.candidates()[h]["status"] for h in on_b} == {"pending_approval"}
    assert not on_b & {h for h, _ in removes(s)}, "released is not approved"
    approve(s, one)
    assert on_b & {h for h, _ in removes(s)} == {one}


@pytest.mark.parametrize(("bad", "is_held"), [(9, False), (10, True)])
def test_burst_on_a_large_tracker(unreg, mocks_mod, bad, is_held):
    """10 of 200 at once: below the 10 % of the share guard, but nobody deletes ten torrents in one day."""
    w = base(mocks_mod, protector=False)
    hs = [lone(w, f"b{n}", status="Announce OK", host=TRACKER_B, company_size=0) for n in range(200)]
    s, _ = unreg(w, mode="auto", outage_hold_expires=True, outage_hold_days=8)
    s.scan()  # baseline run with a healthy tracker
    for h in hs[:bad]:
        tracker(s, h, UNREGISTERED)
    settle(s)
    c = s.candidates()
    assert {c[h]["status"] for h in hs[:bad]} == {"waiting" if is_held else "pending_approval"}
    holds = s.api.get("/dashboard")["tracker_holds"]
    assert [(h["kind"], h["unregistered"], h["total"]) for h in holds] == ([("burst", 10, 200)] if is_held else [])
    if is_held:  # each is let go 8 days after its streak started
        for wait, status in ((6 * DAY, "waiting"), (1 * DAY, "waiting"), (1 * DAY, "pending_approval")):
            age(s, wait)
            s.scan()
            assert {s.candidates()[h]["status"] for h in hs[:bad]} == {status}, wait
        assert s.api.get("/dashboard")["tracker_holds"] == []
    assert not set(hs) & {h for h, _ in removes(s)}


def test_client_restart_is_not_a_burst(unreg, mocks_mod):
    """A restart blanks every message; the same torrents turn up again together afterwards. They are not news."""
    w = base(mocks_mod, protector=False)
    hs = [
        lone(w, f"b{n}", status=UNREGISTERED if n < 15 else "Announce OK", host=TRACKER_B, company_size=0)
        for n in range(200)
    ]
    s, _ = unreg(w, mode="auto")
    settle(s)
    assert {s.candidates()[h]["status"] for h in hs[:15]} == {"pending_approval"}
    for h in hs:
        tracker(s, h, "")
    s.scan()
    for n, h in enumerate(hs):
        tracker(s, h, UNREGISTERED if n < 15 else "Announce OK")
    settle(s)
    assert s.api.get("/dashboard")["tracker_holds"] == []
    assert {s.candidates()[h]["status"] for h in hs[:15]} == {"pending_approval"}
    assert not set(hs) & {h for h, _ in removes(s)}


def test_ordinary_first_use_does_not_trip_the_guard(unreg, mocks_mod):
    """The distribution of U5 (3,508 torrents): not when turned on, not after two marks, not after a restart."""
    w = base(mocks_mod, protector=False)
    texts = ("Unregistered torrent", "Other: replaced by a newer upload", "Pruned: no activity")
    plan = {"a": (660, (8,)), "b": (660, (23, 5, 2)), "c": (113, (1,)), "d": (250, (1,)), "e": (1825, (1,))}
    bad: dict[str, str] = {}
    for host, (total, counts) in plan.items():
        msgs = [f"Error: {texts[k]}" for k, n in enumerate(counts) for _ in range(n)]
        for n in range(total):
            status = msgs[n] if n < len(msgs) else "Announce OK"
            h = lone(w, f"{host}{n}", status=status, host=f"{host}.example.net", company_size=0)
            if n < len(msgs):
                bad[h] = msgs[n]
    s, _ = unreg(w, mode="auto", file_fetch_pause_ms=0, file_fetch_batch_size=100)

    def no_hold(pending: int) -> None:
        assert s.api.get("/dashboard")["tracker_holds"] == []
        got = [x for x in s.api.page("/candidates", kind="unregistered") if x["status"] == "pending_approval"]
        assert len(got) == pending, len(got)

    settle(s)
    no_hold(34)
    for t in texts[1:]:
        s.api.post("/unregistered/marks", {"message": t, "meaning": "removed"}, expect=201)
    s.scan()
    no_hold(41)
    before = {
        t.hash: t.tracker_status for t in s.mocks.world.clients["deluge"].torrents if t.hash != w.roles["original"]
    }
    for h in before:
        tracker(s, h, "")
    s.scan()
    for h, text in before.items():
        tracker(s, h, text)
    settle(s)
    no_hold(41)
    assert not set(bad) & {h for h, _ in removes(s)}


# ------------------------------------------------------------------------- U5: small trackers


def small_tracker(
    unreg: Any, mocks_mod: Any, others: int, *, dead: int = 1, **settings: Any
) -> tuple[Stack, list[str]]:
    """``dead`` deleted torrents on a tracker where ``others`` work, with the default 3 scans and 48 hours."""
    w = base(mocks_mod, protector=False)
    hs = [lone(w, f"dead{n}", status="Announce OK", company_size=0) for n in range(dead)]
    company(w, LONE, n=others)
    s, _ = unreg(w, mode="auto", unregistered_min_scans=3, unregistered_min_hours=48, **settings)
    s.scan()
    for h in hs:
        tracker(s, h, UNREGISTERED)
    for _ in range(3):
        s.scan()
    return s, hs


def hold_of(s: Stack, host: str = LONE) -> dict[str, Any] | None:
    return next((x for x in s.api.get("/dashboard")["tracker_holds"] if x["tracker_host"] == host), None)


@pytest.mark.parametrize(("others", "waits"), [(0, True), (9, True), (10, False)])
def test_eight_days_on_a_small_tracker(unreg, mocks_mod, others, waits):
    """1 of 10 answers "deleted": held, here for the 8 days the owner chose. From 11 on it is 48 hours."""
    s, (h,) = small_tracker(unreg, mocks_mod, others, outage_hold_expires=True, outage_hold_days=8)

    def status() -> str:
        return s.candidates()[h]["status"]

    age(s, 47 * HOUR)
    s.scan()
    assert status() == "waiting"
    age(s, 2 * HOUR)
    s.scan()
    if not waits:
        assert status() == "pending_approval" and hold_of(s) is None
        return
    c, hold = s.candidates()[h], hold_of(s)
    assert c["status"] == "waiting" and "unregistered_tracker_hold" in codes(c), c
    assert (hold["kind"], hold["held"], hold["can_release"]) == ("share", 1, True), hold
    since, until = (datetime.fromisoformat(x) for x in (c["unregistered"]["since"], hold["until"]))
    assert until - since == timedelta(days=8), hold
    approve(s, h, expect=409)
    age(s, 7 * DAY - 49 * HOUR + 22 * HOUR)  # 7 days and 22 hours
    s.scan()
    assert status() == "waiting"
    age(s, 3 * HOUR)
    s.scan()
    assert status() == "pending_approval" and hold_of(s) is None, s.candidates()[h]
    s.scan()  # and it stays offered: the end of the hold does not start another wait
    assert status() == "pending_approval" and h not in dict(removes(s))
    approve(s, h)
    assert removes(s)[-1] == (h, False)


def test_releasing_a_small_tracker(unreg, mocks_mod):
    """A release ends the hold, not the 48 hours and not the approval; a torrent deleted later is held again."""
    s, (first, later) = small_tracker(unreg, mocks_mod, 5, dead=2)
    tracker(s, later, "Announce OK")
    s.scan()
    age(s, 10 * HOUR)
    s.scan()
    assert s.api.post("/unregistered/holds/release", {"tracker_host": LONE})["released"] == 1
    s.scan()
    c = s.candidates()[first]
    assert c["status"] == "waiting" and "unregistered_not_persistent" in codes(c), c
    assert "unregistered_tracker_hold" not in codes(c) and hold_of(s) is None, c
    tracker(s, later, UNREGISTERED)
    s.scan()
    age(s, 49 * HOUR)
    s.scan()
    s.scan()
    c = s.candidates()
    assert c[first]["status"] == "pending_approval" and first not in dict(removes(s)), c[first]
    assert c[later]["status"] == "waiting" and "unregistered_tracker_hold" in codes(c[later]), c[later]
    assert hold_of(s)["held"] == 1
    approve(s, first)
    assert (first, False) in removes(s) and later not in dict(removes(s))
    entries = [a for a in s.audit(event="config_changed") if "tracker" in str(a["details"]).lower()]
    assert entries, "the release is not in the audit log"


@pytest.mark.xfail(
    os.environ.get("AJ_E2E_REQUIRE_ALL") != "1",
    reason="U5: the hold flips with the sample qBittorrent gives per scan, and every flip starts the clock again",
    strict=True,
)
def test_waiting_ends_when_the_reading_budget_covers_only_a_sample(unreg, mocks_mod):
    """qBittorrent before Web API 2.11.7 with more torrents than one scan may read (default 1,000): a deleted torrent
    on a tracker with 40 working ones must be offered some day; "longer" (U5b) must not mean "never"."""
    w = base(mocks_mod, "qbittorrent", protector=False)
    left = {lone(w, f"gone{n}", client="qbittorrent", host=f"t{n}.example.net") for n in range(8)}
    # 328 torrents, 80 read per scan: about 10 answers per tracker, sometimes above the 10 % limit, sometimes below
    opts = {"file_fetch_pause_ms": 0, "file_fetch_batch_size": 10, "file_fetch_max_batches": 8}
    s, _ = unreg(w, mode="auto", unregistered_min_scans=3, unregistered_min_hours=48, **opts)
    s.scan()
    for _ in range(40):  # 20 days, two and a half times the longest wait
        age(s, 12 * HOUR)
        s.scan()
        left -= {c["hash"] for c in s.api.page("/candidates", kind="unregistered", status="pending_approval")}
        if not left:
            return
    pytest.fail(f"{len(left)} of 8 were never offered in 20 days")


# --------------------------------------------------------------------------------------- U7, U8: approval and data


@pytest.mark.parametrize("client", CLIENTS)
def test_automatic_mode_never_removes_without_approval(unreg, mocks_mod, client):
    w = base(mocks_mod, client)
    h = lone(w, "gone", client=client)
    s, r = unreg(w, mode="auto")
    settle(s)
    s.scan()
    s.scan(dry_run=True)
    c = s.candidates()[h]
    assert (c["kind"], c["status"], c["requires_approval"]) == ("unregistered", "pending_approval", True), c
    assert c["rule_id"] is None and c["unregistered"]["data_choice"] == "keep", c
    assert removes(s) == [(r["original"], False)]
    dry = [a for a in s.audit(event="action", hash=h)]
    assert dry == [], "not even planned in a dry run"

    approve(s, h)
    assert removes(s) == [(r["original"], False), (h, False)]
    assert s.candidates()[h]["status"] == "done"
    only_removals(s)


def test_approval_does_not_survive_a_mode_change_to_automatic(unreg, mocks_mod):
    """6.6 Mode change: for this kind automatic is like manual, so pending stays pending."""
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="manual")
    settle(s)
    assert s.candidates()[h]["status"] == "pending_approval"
    s.settings(mode="auto")
    assert s.candidates()[h]["status"] == "pending_approval"
    s.settings(mode="report")
    assert s.candidates()[h]["status"] == "eligible"
    approve(s, h, expect=409)
    s.settings(mode="auto")
    assert s.candidates()[h]["status"] == "pending_approval"
    s.scan()
    assert h not in dict(removes(s))


def data_world(mocks_mod: Any) -> Any:
    """One torrent per data choice, each on its own tracker."""
    w = base(mocks_mod)
    for n, (role, new) in enumerate((("replaced", DAY), ("replaced2", DAY), ("current", None))):
        a, _ = movie(w, f"Cedar Point {n}", new=new)  # replaced a day ago: the rule's grace is not over
        w.torrent("deluge", a).trackers = announce(f"t{n}.example.net")
        company(w, f"t{n}.example.net")
        w.set_tracker_status("deluge", a, UNREGISTERED)
        w.roles[role] = a
    lone(w, "stranger", host="t5.example.net")
    lone(w, "stranger2", host="t6.example.net")
    w.set_tracker_status("deluge", w.roles["protector"], UNREGISTERED)  # shares the original's data
    company(w, TRACKER_B)
    return w


def test_data_choice_and_override_per_torrent(unreg, mocks_mod):
    s, r = unreg(data_world(mocks_mod), mode="manual")
    settle(s)
    c = s.candidates()
    want = {
        "replaced": ("delete", True),
        "replaced2": ("delete", True),
        "current": ("keep_required", False),
        "protector": ("keep_required", False),
        "stranger": ("keep", False),
        "stranger2": ("keep", False),
    }
    got = {k: (c[r[k]]["unregistered"]["data_choice"], c[r[k]]["delete_data"]) for k in want}
    assert got == want, {k: (c[r[k]]["reasons"], c[r[k]]["shares_data_with"]) for k in want if got[k] != want[k]}
    assert {c[r[k]]["status"] for k in want} == {"pending_approval"}
    for k in ("current", "protector", "stranger"):
        assert "unregistered_data_kept" in codes(c[r[k]]), c[r[k]]

    for k in ("current", "protector"):  # the owner cannot overrule this
        approve(s, r[k], {"delete_data": True}, expect=409)
    approve(s, r["original"], {"delete_data": True}, expect={409, 422})  # superseded kind takes no choice
    assert removes(s) == []

    steps = [
        ("replaced", None, True),
        ("replaced2", {"delete_data": False}, False),
        ("stranger", None, False),
        ("stranger2", {"delete_data": True}, True),
        ("current", {}, False),
        ("protector", None, False),
    ]
    for k, body, _ in steps:
        approve(s, r[k], body)
    assert removes(s) == [(r[k], flag) for k, _, flag in steps]


def test_owner_choice_ends_with_a_new_sharer(unreg, mocks_mod):
    """Approved with "delete data", then something starts to use the data before the run acts: it stays."""
    w = base(mocks_mod)
    h = lone(w, "stranger")
    s, _ = unreg(w, mode="manual")
    settle(s)
    with world(s) as live:
        live.add_cross_seed("deluge", h, tracker_host=TRACKER_A)
    approve(s, h, {"delete_data": True})
    assert (h, True) not in removes(s), removes(s)
    c = s.candidates()[h]
    assert c["unregistered"]["data_choice"] == "keep_required" and c["delete_data"] is False, c


def test_tracker_recovers_between_scan_and_approval(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="auto")
    settle(s)
    tracker(s, h, "Announce OK")
    approve(s, h)
    c = s.candidates()[h]
    assert h not in dict(removes(s)) and c["status"] == "not_superseded", c
    tracker(s, h, UNREGISTERED)  # and says it again later: the approval from before does not count
    settle(s)
    assert s.candidates()[h]["status"] == "pending_approval" and h not in dict(removes(s))


def test_approval_in_automatic_mode_leaves_the_mode_alone(unreg, mocks_mod):
    """The approval's run must not push superseded candidates of automatic mode back into the approval queue."""
    w = base(mocks_mod)
    h = lone(w, "gone")
    b, _ = movie(w, "Birch Harbor", old=61 * DAY, new=19 * DAY)
    s, r = unreg(w, mode="auto", max_actions_per_run=1)
    settle(s)  # two actions possible, one per run
    before = {k: x["status"] for k, x in s.candidates().items()}
    assert before[r["original"]] == "done" and before[b] == "done" and before[h] == "pending_approval", before
    with world(s) as live:
        d, _ = movie(live, "Cobalt Bay")
    s.settings(max_actions_per_run=0)
    s.scan()
    assert s.candidates()[d]["status"] == "eligible"
    approve(s, h)
    st = {k: x["status"] for k, x in s.candidates().items()}
    assert st[d] == "eligible" and st[h] == "approved", st
    assert len(removes(s)) == 2


# ------------------------------------------------------------------------------------------------- bulk approve


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_bulk_approve_with_explicit_ids(unreg, mocks_mod, mode):
    """U8: preview changes nothing and gives the totals; the real call uses every item's default data handling."""
    s, r = unreg(data_world(mocks_mod), mode=mode)
    settle(s)
    c = s.candidates()
    want = {"replaced": True, "replaced2": True, "current": False, "stranger": False}  # role -> data deleted
    ids = [c[r[k]]["id"] for k in want]
    sent = removes(s)
    size = {flag: sum(c[r[k]]["size_bytes"] for k, d in want.items() if d is flag) for flag in (True, False)}
    totals = {
        "torrent_only": {"count": 2, "bytes": size[False]},
        "with_data": {"count": 2, "bytes": size[True]},
        "in_advance": {"count": 0, "bytes": 0},
    }
    out = s.api.post("/candidates/bulk", {"ids": ids, "verb": "approve", "preview": True})
    assert out["preview"] is True and out["approve_totals"] == totals and out["apply_run_id"] is None, out
    assert removes(s) == sent and {s.candidates()[r[k]]["status"] for k in want} == {"pending_approval"}

    out = s.api.post("/candidates/bulk", {"ids": ids, "verb": "approve"})
    assert out["approve_totals"] == totals and sorted(out["updated"]) == sorted(ids) and out["errors"] == [], out
    s.wait_apply(out["apply_run_id"])
    assert sorted(removes(s)[len(sent) :]) == sorted((r[k], d) for k, d in want.items())
    # what was not in the list is untouched
    assert {s.candidates()[r[k]]["status"] for k in ("protector", "stranger2")} == {"pending_approval"}


def test_bulk_approve_clears_an_older_choice_to_delete(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "stranger")
    s, _ = unreg(w, mode="auto", max_actions_per_run=0)
    settle(s)
    cid = s.candidates()[h]["id"]
    approve(s, h, {"delete_data": True})
    assert s.candidates()[h]["unregistered"]["delete_data_chosen"] is True
    s.api.post(f"/candidates/{cid}/reset")
    s.scan()
    assert s.candidates()[h]["unregistered"]["delete_data_chosen"] is None
    s.settings(max_actions_per_run=10)
    out = s.api.post("/candidates/bulk", {"ids": [cid], "verb": "approve"})
    s.wait_apply(out["apply_run_id"])
    assert dict(removes(s))[h] is False
    s.api.post("/candidates/bulk", {"ids": [cid], "verb": "approve", "delete_data": True}, expect=422)


@pytest.mark.parametrize(
    "selector", [{"kind": "unregistered"}, {"status": "pending_approval"}, {"all": True}, {"q": "x"}]
)
def test_bulk_approve_takes_ids_only(unreg, mocks_mod, selector):
    """There is no "everything that matches": an unknown field is an error, never ignored."""
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="manual")
    settle(s)
    s.api.post("/candidates/bulk", {"verb": "approve", **selector}, expect=422)
    s.api.post("/candidates/bulk", {"verb": "approve", "ids": [s.candidates()[h]["id"]], **selector}, expect=422)
    assert removes(s) == [] and s.candidates()[h]["status"] == "pending_approval"


# ------------------------------------------------------------------------------------- U9, turning off, reappearing


def test_superseded_path_wins_when_it_is_eligible(unreg, mocks_mod):
    """Automatic mode removes an eligible superseded torrent as before, unregistered or not: no added approval."""
    w = base(mocks_mod, protector=False)
    w.set_tracker_status("deluge", w.roles["original"], UNREGISTERED)
    company(w, TRACKER_A)
    s, r = unreg(w, mode="auto")
    s.scan()
    assert removes(s) == [(r["original"], True)]
    assert s.candidates()[r["original"]]["kind"] == "superseded"


def test_pause_rule_gives_way_to_an_unregistered_torrent(unreg, mocks_mod):
    """Pausing does not remove what the tracker deleted: the paused, finished candidate is opened again."""
    w = base(mocks_mod, protector=False)
    company(w, TRACKER_A)
    s, r = unreg(w, mode="auto")
    h = r["original"]
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"action": "pause"})
    s.scan()
    assert s.candidates()[h]["status"] == "done" and removes(s) == []
    tracker(s, h, UNREGISTERED)
    settle(s)
    c = s.candidates()[h]
    assert (c["kind"], c["status"], c["delete_data"]) == ("unregistered", "pending_approval", True), c
    assert removes(s) == []
    approve(s, h)
    assert removes(s) == [(h, True)]


def test_turning_the_setting_off(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="manual")
    settle(s)
    s.settings(clean_unregistered=False)
    s.scan()
    assert s.candidates()[h]["status"] == "not_superseded"
    assert s.torrents()[h]["tracker_status"] == [] and s.torrents()[h]["tracker_count"] is None
    assert rows(s, "unregistered_watch") == 0
    approve(s, h, expect=409)


def test_returning_unregistered_torrent_starts_over(unreg, mocks_mod):
    w = base(mocks_mod)
    h = lone(w, "gone")
    s, _ = unreg(w, mode="manual", max_actions_per_run=0)
    settle(s)
    approve(s, h, {"delete_data": True})
    assert s.candidates()[h]["status"] == "approved"
    out = take_out(s, h)
    s.scan()
    assert s.candidates()[h]["status"] == "gone"
    s.settings(max_actions_per_run=10)
    put_back(s, out)
    s.scan()
    c = s.candidates()[h]
    assert c["status"] == "waiting" and c["unregistered"]["scans"] == 1, c
    assert c["unregistered"]["delete_data_chosen"] is None and c["decided_by"] is None, c
    assert removes(s) == []


def test_exclusion_and_cap_apply(unreg, mocks_mod):
    w = base(mocks_mod, protector=False)
    keep, go = lone(w, "keep", host="t1.example.net"), lone(w, "go", host="t2.example.net")
    w.torrent("deluge", keep).label = "keep"
    s, _ = unreg(w, mode="manual", max_actions_per_run=0)
    s.api.post("/exclusions", {"kind": "label", "value": "keep"}, expect=201)
    settle(s)
    assert s.candidates()[keep]["status"] == "kept"
    approve(s, go)
    assert s.candidates()[go]["status"] == "approved" and removes(s) == []


# ------------------------------------------------------------------------------------------------------- secrets

HEX32 = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
SECRETS = {  # message text -> what must not survive anywhere
    f"Unregistered torrent https://t.example.net/{HEX32}/announce": HEX32,
    "Unregistered torrent t.example.net/ann/qwertzuiopasdfgh1": "qwertzuiopasdfgh1",
    "Unregistered torrent passkey=Zk3Q9x": "Zk3Q9x",
    "Unregistered torrent passkey: Lm7Rw2pT": "Lm7Rw2pT",
    "Unregistered torrent (pass key c0ffee1234)": "c0ffee1234",
    "Unregistered torrent passkey deadbeef42": "deadbeef42",
    "Unregistered torrent authkey=Hh55kkPP": "Hh55kkPP",
    "Unregistered torrent key=a1b2c3d4e5f6": "a1b2c3d4e5f6",
    "Unregistered torrent rsskey=9a8b7c6d5e": "9a8b7c6d5e",
    "Unregistered torrent sid=77aa88bb": "77aa88bb",
    "Unregistered torrent JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP": "JBSWY3DPEHPK3PXP",
    "Unregistered torrent QwErTyUiOpAsDfGhJkLzXcVbNmQwErTy": "QwErTyUiOpAsDfGhJkLzXcVbNmQwErTy",
    "Unregistered torrent info_hash=%0f%1e%2d%3c%4b%5a%69%78": "%1e%2d%3c",
    "Unregistered torrent for owner_name:hunter2pw@t.example.net/x": "hunter2pw",
    "Unregistered torrent, your IP 203.0.113.77 is logged": "203.0.113.77",
    "Unregistered torrent, your IP 2001:db8:85a3::8a2e:370:7334": "2001:db8:85a3",
}


def everything(s: Stack) -> tuple[bytes, str, str]:
    """(raw bytes of every file in /config except logs, all log text, every GET answer that shows trackers)."""
    get = s.api.get
    parts = [get(p) for p in ("/settings", "/dashboard", "/download-clients", "/unregistered/messages")]
    parts += [get("/unregistered/marks"), s.api.page("/runs"), s.api.page("/torrents"), s.api.page("/candidates")]
    parts.append(s.api.page("/audit", include_dry_run="true"))
    parts += [get(f"/candidates/{c['id']}") for c in s.api.page("/candidates")]
    root = s.backend.config_dir
    raw = b"".join(p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and "logs" not in p.parts)
    return raw, s.backend.log_text(), json.dumps(parts, ensure_ascii=False)


@pytest.mark.parametrize("client", CLIENTS)
def test_no_secret_from_a_tracker_message_is_kept(unreg, mocks_mod, client):
    w = base(mocks_mod, client)
    for n, text in enumerate(SECRETS):
        lone(w, f"s{n}", client=client, status=f"Error: {text}", host=f"t{n}.example.net", company_size=11)
    s, _ = unreg(w, mode="manual", file_fetch_pause_ms=0)
    settle(s)
    assert len(s.api.get("/unregistered/messages")) == len(SECRETS)
    for text in SECRETS:  # pasted by the owner from the client's window; refused or stored sanitised
        s.api.post("/unregistered/marks", {"message": text, "meaning": "ignore"}, expect={201, 409, 422})
    s.scan(dry_run=True)
    for c in s.api.page("/candidates")[:3]:
        s.api.post(f"/candidates/{c['id']}/skip", expect={200, 409})
    s.mocks.set_fault(client, "http500")
    s.scan(expect_status="partial")
    s.mocks.set_fault(client, None)

    s.backend.stop()  # closes the WAL into the file; both states are covered because the bytes are compared raw
    con = sqlite3.connect(s.backend.config_dir / "arrjanitor.db")
    dump = "\n".join(con.iterdump())
    con.close()
    s.backend.start()
    db, log, api = everything(s)
    leaks = {
        (where, secret)
        for secret in {*SECRETS.values(), "0f1e2d3c4b5a69788796a5b4c3d2e1f0"}  # the last: from the announce URLs
        for where, text in (("db file", db.decode("latin-1")), ("db", dump), ("log", log), ("api", api))
        if secret.lower() in text.lower()
    }
    assert not leaks, sorted(leaks)
