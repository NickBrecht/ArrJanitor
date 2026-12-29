"""E2E: forced removal (SPEC 6.8), the only function that removes something before its rules are met.

``original`` is a replaced movie that has seeded 5 of 14 days (ratio 0.1). Every test asserts on what the client was
told to do: ``removes(s)`` holds (hash, delete data). The tests named ``..._between_...`` change the world after the
preview and before the removal; the owner confirmed something else then.
"""

from __future__ import annotations

import contextlib
import os
import random
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from .harness import ADMIN, Stack
from .safety import (
    CLIENTS,
    DAY,
    HOUR,
    LONE,
    TRACKER_A,
    TRACKER_B,
    TRACKER_C,
    UNREGISTERED,
    Watch,
    age,
    announce,
    base,
    cand,
    codes,
    company,
    confirm,
    force,
    in_advance,
    lone,
    make_ready,
    movie,
    only_removals,
    preview,
    put_back,
    removes,
    scenario,
    set_client,
    set_torrent,
    settle,
    start,
    take_out,
    tracker,
    turn_on,
    unseeded,
    world,
)

GIB = 1_000_000_000


def waiting(mocks_mod: Any, client: str = "deluge", *, protector: bool = False) -> Any:
    """``base`` with an original that still has to seed."""
    w = base(mocks_mod, client, protector=protector)
    t = w.torrent(client, w.roles["original"])
    t.seeding_time_s, t.ratio, t.uploaded = int((5 * DAY).total_seconds()), 0.1, int(t.size * 0.1)
    return w


@pytest.fixture
def ready(stack) -> Callable[..., tuple[Stack, dict[str, str]]]:
    """``ready(world, **settings)``: manual mode, one evaluated scan."""

    def make(w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
        s, r = start(stack, w, **{"mode": "manual", **settings})
        s.scan()
        return s, r

    return make


def overridden(p: dict[str, Any], h: str) -> dict[str, dict[str, Any]]:
    item = next(i for i in p["items"] if i["hash"] == h)
    return {o["code"]: o for o in item["overrides"]}


def blocked(p: dict[str, Any], h: str) -> list[str]:
    return [b["code"] for b in next(i for i in p["items"] if i["hash"] == h)["blockers"]]


def nothing_happens(s: Stack, *hashes: str, sent: int = 0, **item: Any) -> dict[str, Any]:
    """The preview refuses, gives no token, and no run starts."""
    runs = s.api.get("/runs")["total"]
    p = preview(s, *hashes, **item)
    assert p["token"] is None and p["refused"], p
    s.api.post("/candidates/force", {"token": "x" * 32}, expect=409)
    assert s.api.get("/runs")["total"] == runs and len(removes(s)) == sent
    return p


# ---------------------------------------------------------------------------------------- W1: what it overrides


@pytest.mark.parametrize("client", CLIENTS)
def test_seed_time_and_ratio(ready, mocks_mod, client):
    s, r = ready(waiting(mocks_mod, client))
    h = r["original"]
    size = cand(s, h)["size_bytes"]
    p = preview(s, h)
    o = overridden(p, h)
    assert set(o) == {"seed_time_not_met", "ratio_not_met"}, p
    assert o["seed_time_not_met"]["have"] == pytest.approx(5 * 86400, abs=600)
    assert o["seed_time_not_met"]["need"] == 14 * 86400 and o["seed_time_not_met"]["unit"] == "seconds"
    assert o["ratio_not_met"]["have"] == pytest.approx(0.1) and o["ratio_not_met"]["need"] == 1.0
    (item,) = p["items"]
    assert item["hit_and_run"] is True and item["delete_data"] is True and item["tracker_host"] == TRACKER_A, item
    assert p["with_data"] == {"count": 1, "bytes": size} and p["torrent_only"]["count"] == 0 and p["warnings"], p
    assert removes(s) == [] and s.api.get("/runs")["total"] == 1, "a preview starts nothing"

    out = confirm(s, p["token"])
    assert out["status"] == "done" and [x["result"] for x in out["results"]] == ["ok"], out
    assert removes(s) == [(h, True)]
    c = cand(s, h)
    assert c["status"] == "done" and c["removal_confirmed"] is True, c
    run = s.api.get(f"/runs/{out['run_id']}")
    assert run["trigger"] == "force" and run["stats"]["forced"] == 1 and run["stats"]["removed_in_advance"] == 0, run
    (entry,) = s.audit(event="force")
    assert "seed_time_not_met" in str(entry["details"]) and h in str(entry["details"]), entry
    (action,) = s.audit(event="action", hash=h)
    assert "seed_time_not_met" in str(action["details"]["forced"]["overridden"]), action
    only_removals(s)


def test_unknown_seed_data(ready, mocks_mod):
    w = waiting(mocks_mod)
    w.torrent("deluge", w.roles["original"]).ratio = None
    s, r = ready(w)
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"min_seed_time_hours": None, "min_ratio": 1.0})
    s.scan()
    p = preview(s, r["original"])
    o = overridden(p, r["original"])
    assert set(o) == {"seed_data_unknown"} and o["seed_data_unknown"]["have"] is None, p
    assert confirm(s, p["token"])["status"] == "done" and removes(s) == [(r["original"], True)]


def test_grace(ready, mocks_mod):
    w = base(mocks_mod, protector=False)
    a, _ = movie(w, "Birch Harbor", new=DAY)
    s, r = ready(w)
    p = preview(s, a)
    o = overridden(p, a)["grace_not_elapsed"]
    assert set(overridden(p, a)) == {"grace_not_elapsed"} and o["need"] == 96 * 3600 and o["until"], p
    assert o["have"] == pytest.approx(23 * 3600, abs=7200)
    assert p["items"][0]["hit_and_run"] is False, "it seeded long enough"
    assert confirm(s, p["token"])["status"] == "done"
    assert removes(s) == [(a, True)], "the ready original is not part of the request"
    assert cand(s, r["original"])["status"] == "pending_approval"


def unregistered_world(mocks_mod: Any, hold: str | None) -> tuple[Any, list[str]]:
    w = base(mocks_mod, protector=False)
    if hold == "share":  # 1 of 6
        return w, [lone(w, "dead", status="Announce OK", company_size=5)]
    if hold == "burst":  # 12 of 200 in one day
        return w, [lone(w, f"dead{n}", status="Announce OK", company_size=0 if n else 188) for n in range(12)]
    return w, [lone(w, "dead", status="Announce OK")]


@pytest.mark.parametrize(
    ("hold", "code"),
    [
        (None, {"unregistered_not_persistent"}),
        ("share", {"unregistered_not_persistent", "unregistered_tracker_hold"}),
        ("burst", {"unregistered_not_persistent", "unregistered_tracker_hold"}),
    ],
)
def test_unregistered_thresholds_and_holds(ready, mocks_mod, hold, code):
    w, dead = unregistered_world(mocks_mod, hold)
    s, _ = ready(w)
    turn_on(s, {}, unregistered_min_scans=3, unregistered_min_hours=48)
    s.scan()
    for h in dead:
        tracker(s, h, UNREGISTERED)
    s.scan()
    h = dead[0]
    p = preview(s, h)
    assert set(overridden(p, h)) == code and p["items"][0]["hit_and_run"] is False, p
    assert confirm(s, p["token"])["status"] == "done"
    assert removes(s) == [(h, False)], "never grabbed: its data stays by default"
    if hold == "burst":
        assert {cand(s, x)["status"] for x in dead[1:]} == {"waiting"}


def test_unregistered_with_its_data_only_alone(ready, mocks_mod):
    w = base(mocks_mod, protector=False)
    a, b = lone(w, "one"), lone(w, "two", host="tracker-two.example.net")
    s, r = ready(w)
    turn_on(s, {})
    s.scan()
    both = {"items": [{"id": cand(s, x)["id"], "delete_data": True} for x in (a, b)]}
    p = s.api.post("/candidates/force/preview", both, expect={200, 409, 422})
    assert p.get("token") is None and removes(s) == [], p
    p = preview(s, a, delete_data=True)
    assert p["items"][0]["delete_data"] is True and confirm(s, p["token"])["status"] == "done"
    assert removes(s) == [(a, True)]
    # never for a superseded one: its rule decides
    s.api.post(
        "/candidates/force/preview",
        {"items": [{"id": cand(s, r["original"])["id"], "delete_data": True}]},
        expect={200, 409, 422},
    )
    assert removes(s) == [(a, True)]


def test_keeping_the_data_is_always_possible(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    out = force(s, r["original"], delete_data=False)
    assert out["status"] == "done" and removes(s) == [(r["original"], False)]


# ------------------------------------------------------------------------- W2: what it never overrides, preview


def test_excluded_and_skipped(ready, mocks_mod):
    w = waiting(mocks_mod)
    b, c = unseeded(w, "Birch Harbor"), unseeded(w, "Cobalt Bay")
    w.torrent("deluge", b).label = "keep"
    s, r = ready(w)
    s.api.post("/exclusions", {"kind": "label", "value": "keep"}, expect=201)
    s.api.post(f"/candidates/{cand(s, r['original'])['id']}/exclude")
    s.api.post(f"/candidates/{cand(s, c)['id']}/skip")
    s.scan()
    for h in (r["original"], b, c):
        for item in ({}, {"delete_data": False}):
            p = nothing_happens(s, h, **item)
            assert blocked(p, h) and cand(s, h)["approval"]["can_force"] is False, p


def test_cross_seed_policy_skip(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod, protector=True), cross_seed_policy="skip")
    assert cand(s, r["original"])["status"] == "kept"
    nothing_happens(s, r["original"])
    nothing_happens(s, r["original"], delete_data=False)


def test_torrent_without_a_tracker(ready, mocks_mod):
    w = waiting(mocks_mod)
    w.torrent("deluge", w.roles["original"]).trackers = []
    s, r = ready(w)
    assert "no_tracker_host" in blocked(nothing_happens(s, r["original"]), r["original"])
    nothing_happens(s, r["original"], delete_data=False)


@pytest.mark.parametrize("how", ["timeouts", "restart", "several trackers"])
def test_tracker_that_cannot_be_believed(ready, mocks_mod, how):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead", company_size=60)
    if how == "several trackers":
        w.torrent("deluge", h).trackers += announce("tracker-second.example.org")
    s, _ = ready(w)
    turn_on(s, {})
    settle(s)
    others = [t.hash for t in s.mocks.world.clients["deluge"].torrents if LONE in str(t.trackers) and t.hash != h]
    if how != "several trackers":
        for x in others[:20] if how == "timeouts" else others:
            tracker(s, x, "Error: Connection timed out" if how == "timeouts" else "")
    s.scan()
    code = "unregistered_other_trackers" if how == "several trackers" else "unregistered_tracker_unhealthy"
    assert code in blocked(nothing_happens(s, h), h)
    nothing_happens(s, h, delete_data=False)


def test_announce_in_progress(ready, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead")
    s, _ = ready(w)
    turn_on(s, {})
    settle(s)
    tracker(s, h, "Announce Sent")
    s.scan()
    assert "unregistered_not_confirmed" in blocked(nothing_happens(s, h), h)


def test_report_mode(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    token = preview(s, r["original"])["token"]
    s.settings(mode="report")
    s.api.post("/candidates/force", {"token": token}, expect=409)
    p = s.api.post("/candidates/force/preview", {"items": [{"id": cand(s, r["original"])["id"]}]}, expect={200, 409})
    assert p.get("token") is None and "report" in str(p).lower(), p
    s.scan()
    assert removes(s) == [] and cand(s, r["original"])["approval"]["can_force"] is False
    s.settings(mode="manual")  # the token of before the promise "nothing is removed" may work again, once, or not
    assert removes(s) == []


def test_pause_rule_is_not_a_removal(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"action": "pause"})
    s.scan()
    nothing_happens(s, r["original"])
    assert s.writes() == {}


def test_a_torrent_that_just_came_back(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    out = take_out(s, r["original"])
    s.scan()
    p = preview(s, r["original"])
    assert p["token"] is None, "it is gone"
    put_back(s, out)
    s.scan()
    nothing_happens(s, r["original"])
    s.scan()
    assert force(s, r["original"])["status"] == "done" and removes(s) == [(r["original"], True)]


# ------------------------------------------------------------------------- W2, 6.4: data something else may use


SHARERS = ["same path", "copy in another folder", "another client", "disabled client"]


def shared(mocks_mod: Any, how: str) -> Any:
    w = waiting(mocks_mod, protector=how == "same path")
    a = w.roles["original"]
    if how == "copy in another folder":
        w.roles["protector"] = w.add_cross_seed("deluge", a, tracker_host=TRACKER_B, save_path="/downloads/links")
    elif how in ("another client", "disabled client"):
        x = w.add_cross_seed("qbittorrent", a, source_client="deluge", tracker_host=TRACKER_B)
        w.torrent("qbittorrent", x).save_path = "/data/elsewhere"
        w.add_torrent("qbittorrent", "Open.Dataset.90.tar", trackers=announce(TRACKER_C))
        w.roles["protector"] = x
    return w


@pytest.mark.parametrize("how", SHARERS)
def test_shared_data_stays(ready, mocks_mod, how):
    s, r = ready(shared(mocks_mod, how))
    if how == "disabled client":
        s.api.patch(f"/download-clients/{s.ids['qbittorrent']}", {"enabled": False})
        s.scan()
    p = preview(s, r["original"])
    (item,) = p["items"]
    assert item["delete_data"] is False and item["bytes_freed"] == 0 and item["data_message"], p
    assert p["with_data"]["count"] == 0 and p["torrent_only"]["count"] == 1, p
    assert confirm(s, p["token"])["status"] == "done"
    assert removes(s) == [(r["original"], False)]


def test_asking_for_the_data_does_not_help_when_it_is_shared(ready, mocks_mod):
    """delete_data true is only for an unregistered one whose data nobody uses (keep, not keep_required)."""
    w = waiting(mocks_mod, protector=True)
    company(w, TRACKER_B)
    w.set_tracker_status("deluge", w.roles["protector"], UNREGISTERED)
    s, r = ready(w)
    turn_on(s, {})
    s.scan()
    for h in (r["protector"], r["original"]):
        body = {"items": [{"id": cand(s, h)["id"], "delete_data": True}]}
        p = s.api.post("/candidates/force/preview", body, expect={200, 409, 422})
        if p.get("token"):
            confirm(s, p["token"])
    assert not [x for x in removes(s) if x[1]], removes(s)


def test_vanished_cross_seed(ready, mocks_mod):
    """Deleting the data waits a day; the torrent alone may go, because the files stay."""
    s, r = ready(waiting(mocks_mod, protector=True))
    take_out(s, r["protector"])
    s.scan()
    assert "vanished_sharer" in blocked(nothing_happens(s, r["original"]), r["original"])
    p = preview(s, r["original"], delete_data=False)
    assert p["token"] and blocked(p, r["original"]) == [], p
    assert confirm(s, p["token"])["status"] == "done"
    assert removes(s) == [(r["original"], False)]


def test_unread_file_lists(ready, mocks_mod):
    """A cross-seed in a renamed folder of the same path shares files, which only its file list tells. Until that is
    read, the data must stay, whatever the owner was shown or confirmed."""
    w = waiting(mocks_mod)
    a = w.torrent("deluge", w.roles["original"])
    a.files = [a.files[0].model_copy(update={"path": f"{a.name}/{n}.mkv", "size": 2_000_000_000 + n}) for n in (1, 2)]
    x = w.torrent("deluge", w.add_cross_seed("deluge", w.roles["original"], tracker_host=TRACKER_B))
    x.name, x.seeding_time_s = "Another.Name", 60
    s, r = ready(w, file_fetch_batch_size=1, file_fetch_max_batches=1, file_fetch_pause_ms=0)
    assert s.api.get("/dashboard")["file_indexing"], "not every list is read yet"
    p = preview(s, r["original"])
    if p["token"]:
        confirm(s, p["token"])
    assert (r["original"], True) not in removes(s), (removes(s), p)
    if not removes(s):
        assert force(s, r["original"], delete_data=False)["status"] == "done"
    assert removes(s) == [(r["original"], False)]


@pytest.mark.parametrize("fault", ["not_a_list", "missing_name"])
def test_unusable_own_file_list(ready, mocks_mod, fault):
    w = waiting(mocks_mod)
    w.break_file_list("deluge", w.roles["original"], fault)
    s, r = ready(w)
    p = preview(s, r["original"])
    if p["token"]:
        confirm(s, p["token"])
    assert not [x for x in removes(s) if x[1]], removes(s)


# ----------------------------------------------------------------- W6: worse between the preview and the removal


def excluded(s: Stack, r: dict[str, str]) -> None:
    s.api.post("/exclusions", {"kind": "hash", "value": r["original"]}, expect=201)


def used_again(s: Stack, r: dict[str, str]) -> None:
    with world(s) as w:
        w.import_("radarr", r["original"], w.instances["radarr"].movies[0].id, at=datetime.now().astimezone())


def queued_again(s: Stack, r: dict[str, str]) -> None:
    with world(s) as w:
        w.queue("radarr", r["original"], w.instances["radarr"].movies[0].id, status="completed")


def plex_lists_it(s: Stack, r: dict[str, str]) -> None:
    with world(s) as w:
        paths = [
            x.data["importedPath"]
            for x in w.instances["radarr"].history
            if x.event_type == "downloadFolderImported" and (x.download_id or "").lower() == r["original"]
        ]
        w.plex_add_movie("Amber Coast", 2019, [(paths[0], w.torrent("deluge", r["original"]).size)])


def less_seeding(s: Stack, r: dict[str, str]) -> None:
    set_torrent(s, r["original"], seeding_time_s=3600)


def no_tracker(s: Stack, r: dict[str, str]) -> None:
    set_torrent(s, r["original"], trackers=[])


def other_tracker(s: Stack, r: dict[str, str]) -> None:
    set_torrent(s, r["original"], trackers=announce(TRACKER_C))


def other_rule(s: Stack, r: dict[str, str]) -> None:
    body = {"name": "Strict", "priority": 1, "tracker_patterns": [TRACKER_A], "min_seed_time_hours": 720}
    s.api.post("/rules", {**body, "min_ratio": None, "seed_requirement": "all", "grace_hours": 96,
                          "action": "remove_with_data"}, expect=201)  # fmt: skip


def longer_rule(s: Stack, r: dict[str, str]) -> None:
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"min_seed_time_hours": 2000})


def report(s: Stack, r: dict[str, str]) -> None:
    s.settings(mode="report")


def radarr_down(s: Stack, r: dict[str, str]) -> None:
    s.mocks.set_fault("radarr", "http500")


def plex_down(s: Stack, r: dict[str, str]) -> None:
    s.mocks.set_fault("plex", "http500")


def empty_list(s: Stack, r: dict[str, str]) -> None:
    set_client(s, list_fault="empty")


def unreadable_row(s: Stack, r: dict[str, str]) -> None:
    set_client(s, list_fault="malformed_row")


def other_client_down(s: Stack, r: dict[str, str]) -> None:
    s.mocks.set_fault("qbittorrent", "http500")


def radarr_deleted(s: Stack, r: dict[str, str]) -> None:
    s.api.request("DELETE", f"/instances/{s.ids['radarr']}")


def radarr_disabled(s: Stack, r: dict[str, str]) -> None:
    s.api.patch(f"/instances/{s.ids['radarr']}", {"enabled": False})


def client_disabled(s: Stack, r: dict[str, str]) -> None:
    s.api.patch(f"/download-clients/{s.ids['deluge']}", {"enabled": False})


def gone(s: Stack, r: dict[str, str]) -> None:
    take_out(s, r["original"])


WORSE = [
    excluded, used_again, queued_again, plex_lists_it, less_seeding, no_tracker, other_tracker, other_rule, longer_rule,
    report, radarr_down, plex_down, empty_list, unreadable_row, other_client_down, radarr_deleted, radarr_disabled,
    client_disabled, gone,
]  # fmt: skip


@pytest.mark.parametrize("keep", [False, True], ids=["with data", "torrent only"])
@pytest.mark.parametrize("change", WORSE, ids=lambda f: f.__name__)
def test_worse_between_preview_and_removal_refuses_all(ready, mocks_mod, change, keep):
    """Two torrents confirmed, one of them got worse: neither goes."""
    w = waiting(mocks_mod)
    other = unseeded(w, "Birch Harbor")
    w.torrent("deluge", other).trackers = announce(TRACKER_B)
    w.add_torrent("qbittorrent", "Open.Dataset.90.tar", trackers=announce(TRACKER_C))
    w.plex_sync_from_arr("radarr")
    s, r = ready(w)
    p = preview(s, r["original"], other, **({"delete_data": False} if keep else {}))
    assert p["token"], p
    change(s, r)
    got = s.api.post("/candidates/force", {"token": p["token"]}, expect={202, 409})
    if "status" in got:
        got = s.api.get(f"/candidates/force/{got['id']}")
        while got["status"] in ("queued", "running"):
            got = s.api.get(f"/candidates/force/{got['id']}")
        assert got["status"] in ("refused", "failed") and got["message"] and got["results"] == [], got
    assert removes(s) == [], got
    s.api.post("/candidates/force", {"token": p["token"]}, expect=409)
    # nor later: the refused request leaves no approval behind
    s.mocks.set_fault("radarr", None), s.mocks.set_fault("plex", None), s.mocks.set_fault("qbittorrent", None)
    set_client(s, list_fault=None)
    s.settings(mode="manual")
    if change not in (radarr_deleted, client_disabled):
        s.scan(expect_status={"succeeded", "partial"})
        s.scan(expect_status={"succeeded", "partial"})
    assert removes(s) == [] and s.writes() == {}


def test_a_refusal_brings_a_new_preview_that_works(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    h = r["original"]
    p = preview(s, h)
    less_seeding(s, r)
    out = confirm(s, p["token"])
    assert out["status"] == "refused" and removes(s) == [], out
    new = out["preview"]
    assert new["token"] and new["token"] != p["token"], new
    assert overridden(new, h)["seed_time_not_met"]["have"] == pytest.approx(3600, abs=120)
    assert [e["result"] for e in s.audit(event="force")] == ["failed"]
    assert confirm(s, new["token"])["status"] == "done" and removes(s) == [(h, True)]


def test_better_is_fine(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    p = preview(s, r["original"])
    make_ready(s, r["original"])
    assert confirm(s, p["token"])["status"] == "done" and removes(s) == [(r["original"], True)]


@pytest.mark.parametrize("when", ["before the run", "during the run"])
@pytest.mark.parametrize("where", ["deluge", "qbittorrent"])
def test_new_cross_seed_between_preview_and_removal(ready, mocks_mod, when, where):
    """The confirmed preview said "with data". The data must stay now, whether the request is refused or not."""
    w = waiting(mocks_mod)
    w.add_torrent("qbittorrent", "Open.Dataset.90.tar", trackers=announce(TRACKER_C))
    s, r = ready(w)
    p = preview(s, r["original"])
    assert p["items"][0]["delete_data"] is True

    def add() -> None:
        with world(s) as live:
            x = live.add_cross_seed(where, r["original"], source_client="deluge", tracker_host=TRACKER_B)
            live.torrent(where, x).seeding_time_s = 60

    if when == "before the run":
        add()
        confirm(s, p["token"])
    else:
        with after_listing(s, add):
            confirm(s, p["token"])
    assert (r["original"], True) not in removes(s), removes(s)


@contextlib.contextmanager
def after_listing(s: Stack, change: Callable[[], None], client: str = "deluge"):
    """Run ``change`` once, right after the next full listing of ``client`` was answered (the scan's own list)."""
    cls = type(s.mocks.world.clients[client])
    original, first = cls.listing, s.mocks.world.clients[client].listings
    todo = [change]

    def listing(self: Any) -> Any:
        if todo and self is s.mocks.world.clients[client] and self.listings > first:
            todo.pop()()
        return original(self)

    cls.listing = listing
    try:
        yield
    finally:
        cls.listing = original
        assert not todo, "the client was not listed a second time before the removal"


@pytest.mark.parametrize("change", [less_seeding, no_tracker, other_tracker, gone], ids=lambda f: f.__name__)
def test_worse_during_the_run(ready, mocks_mod, change):
    """What the scan of the request itself read is fine; the list right before acting is not."""
    s, r = ready(waiting(mocks_mod))
    p = preview(s, r["original"])
    with after_listing(s, lambda: change(s, r)):
        out = confirm(s, p["token"])
    assert removes(s) == [] and out["status"] in ("refused", "failed"), out


def test_cross_seed_leaves_between_preview_and_removal(ready, mocks_mod):
    """Shown: "data stays". Without the sharer a removal with data would be possible; that was not confirmed."""
    s, r = ready(waiting(mocks_mod, protector=True))
    p = preview(s, r["original"])
    assert p["items"][0]["delete_data"] is False
    take_out(s, r["protector"])
    confirm(s, p["token"])
    assert (r["original"], True) not in removes(s), removes(s)
    age_vanished(s)
    s.scan()
    p2 = preview(s, r["original"], delete_data=False)
    if p2["token"]:
        confirm(s, p2["token"])
    assert (r["original"], True) not in removes(s), removes(s)


def age_vanished(s: Stack) -> None:
    from .safety import shift_back

    shift_back(s, "vanished_torrent", "vanished_at", 25 * HOUR)


def test_tracker_breaks_between_preview_and_removal(ready, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead", company_size=60)
    s, _ = ready(w)
    turn_on(s, {})
    s.scan()
    p = preview(s, h)
    others = [t.hash for t in s.mocks.world.clients["deluge"].torrents if LONE in str(t.trackers) and t.hash != h]
    for x in others[:20]:
        tracker(s, x, "Error: Connection timed out")
    assert confirm(s, p["token"])["status"] == "refused" and removes(s) == []


def test_tracker_lists_it_again_between_preview_and_removal(ready, mocks_mod):
    w = base(mocks_mod, protector=False)
    h = lone(w, "dead")
    s, _ = ready(w)
    turn_on(s, {})
    s.scan()
    p = preview(s, h)
    tracker(s, h, "Announce OK")
    assert confirm(s, p["token"])["status"] == "refused" and removes(s) == []


def test_kind_changes_between_preview_and_removal(ready, mocks_mod):
    """Shown as superseded with hit-and-run; now it is an unregistered one with other data rules."""
    w = waiting(mocks_mod)
    company(w, TRACKER_A)
    s, r = ready(w)
    turn_on(s, {})
    s.scan()
    tracker(s, r["original"], UNREGISTERED)
    s.scan()
    p = preview(s, r["original"])
    assert p["items"][0]["kind"] == "superseded", p
    s.scan()
    age(s, 3 * HOUR)
    out = confirm(s, p["token"])
    assert cand(s, r["original"])["kind"] == "unregistered" and out["status"] == "refused" and removes(s) == [], out


# ----------------------------------------------------------------------------------------- W4, W6: the token


def test_token_is_used_once(ready, mocks_mod):
    w = waiting(mocks_mod)
    b = unseeded(w, "Birch Harbor")
    s, r = ready(w)
    with world(s) as live:
        copy = live.torrent("deluge", r["original"]).model_copy(deep=True)
    p = preview(s, r["original"])
    assert confirm(s, p["token"])["status"] == "done"
    s.api.post("/candidates/force", {"token": p["token"]}, expect=409)
    put_back(s, [copy])  # the same torrent again: the old token must not reach it
    s.scan()
    s.scan()
    s.api.post("/candidates/force", {"token": p["token"]}, expect=409)
    assert removes(s) == [(r["original"], True)] and cand(s, b)["status"] == "waiting"


def test_token_covers_only_its_own_torrents(ready, mocks_mod):
    w = waiting(mocks_mod)
    b = unseeded(w, "Birch Harbor")
    s, r = ready(w)
    pa, pb = preview(s, r["original"]), preview(s, b)
    assert pa["token"] != pb["token"]
    s.api.post("/candidates/force", {"token": pa["token"], "items": [{"id": cand(s, b)["id"]}]}, expect=422)
    s.api.post("/candidates/force", {"token": pa["token"], "ids": [cand(s, b)["id"]]}, expect=422)
    assert removes(s) == []
    assert confirm(s, pb["token"])["status"] == "done"
    assert removes(s) == [(b, True)] and cand(s, r["original"])["status"] == "waiting"


@pytest.mark.parametrize("body", [{}, {"token": ""}, {"token": None}, {"token": "a" * 43}, {"ids": [1]}, {"items": []}])
def test_no_removal_without_a_valid_token(ready, mocks_mod, body):
    s, r = ready(waiting(mocks_mod))
    preview(s, r["original"])
    s.api.post("/candidates/force", body, expect={409, 422})
    s.scan()
    assert removes(s) == []


def test_two_confirmations_at_once(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    token = preview(s, r["original"])["token"]

    def post(_: int) -> int:
        with httpx.Client(base_url=s.api.http.base_url, headers={"X-Api-Key": s.api.api_key}, timeout=60) as c:
            return c.post("/candidates/force", json={"token": token}).status_code

    with ThreadPoolExecutor(8) as pool:
        got = sorted(pool.map(post, range(8)))
    assert got == [202] + [409] * 7
    s.wait_run(s.api.page("/runs")[0]["id"])
    assert removes(s) == [(r["original"], True)]


def test_two_previews_of_one_torrent_confirmed_together(ready, mocks_mod):
    """Different tokens, one with and one without data: the torrent is removed once."""
    s, r = ready(waiting(mocks_mod))
    a, b = preview(s, r["original"]), preview(s, r["original"], delete_data=False)
    ids = [s.api.post("/candidates/force", {"token": x["token"]}, expect={202, 409}).get("id") for x in (b, a)]
    for i in [i for i in ids if i]:
        while s.api.get(f"/candidates/force/{i}")["status"] in ("queued", "running"):
            pass
    assert [h for h, _ in removes(s)] == [r["original"]], removes(s)


@pytest.mark.parametrize("backend_env", ["clocked"], indirect=True)
def test_token_expires(ready, mocks_mod, clock):
    s, r = ready(waiting(mocks_mod))
    p = preview(s, r["original"])
    left = datetime.fromisoformat(p["expires_at"]) - clock.now()
    assert timedelta(minutes=9) < left <= timedelta(minutes=10)
    clock.forward(timedelta(minutes=10, seconds=5))
    s.api.post("/candidates/force", {"token": p["token"]}, expect=409)
    s.scan()
    assert removes(s) == []


def test_token_is_not_logged_or_shown_again(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    token = preview(s, r["original"])["token"]
    out = confirm(s, token)
    assert token not in s.backend.log_text() and token not in str(s.api.page("/audit")) and token not in str(out)
    assert token not in str(s.api.page("/runs")) + str(s.api.page("/candidates"))


def test_session_needs_csrf_and_an_unknown_caller_gets_nothing(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    p = preview(s, r["original"])
    body = {"items": [{"id": cand(s, r["original"])["id"]}]}
    with httpx.Client(base_url=s.api.http.base_url, timeout=60) as c:
        for path, b in (("/candidates/force/preview", body), ("/candidates/force", {"token": p["token"]})):
            assert c.post(path, json=b).status_code == 401
            assert c.post(path, json=b, headers={"X-Api-Key": "0" * 32}).status_code == 401
        csrf = c.post("/auth/login", json=ADMIN).json()["csrf_token"]
        for path, b in (("/candidates/force/preview", body), ("/candidates/force", {"token": p["token"]})):
            assert c.post(path, json=b).status_code == 403, "cookie without the CSRF header"
        assert removes(s) == []
        mine = c.post("/candidates/force/preview", json=body, headers={"X-CSRF-Token": csrf}).json()
        out = c.post("/candidates/force", json={"token": mine["token"]}, headers={"X-CSRF-Token": csrf})
        assert out.status_code == 202 and out.json()["requested_by"] != "api_key", out.text
    s.wait_run(s.api.page("/runs")[0]["id"])
    assert removes(s) == [(r["original"], True)]


# ----------------------------------------------------------------------------------------------- limits, other runs


def items(s: Stack, hashes: list[str]) -> dict[str, Any]:
    got = {c["hash"]: c["id"] for c in s.api.page("/candidates")}
    return {"items": [{"id": got[h]} for h in hashes]}


@pytest.mark.parametrize("limit", [0, 2])
def test_the_limit_per_run_does_not_cut_a_confirmed_list(ready, mocks_mod, limit):
    """The owner confirmed these three, so all three go or none; the limit is for what runs do by themselves."""
    w = waiting(mocks_mod)
    hs = [unseeded(w, f"Film {k}") for k in range(3)]
    s, r = ready(w, max_actions_per_run=limit)
    assert force(s, *hs)["status"] == "done"
    assert sorted(removes(s)) == sorted((h, True) for h in hs) and cand(s, r["original"])["status"] == "waiting"


def test_at_most_fifty_in_one_request(ready, mocks_mod):
    w = waiting(mocks_mod)
    hs = [unseeded(w, f"Film {k}") for k in range(51)]
    s, _ = ready(w, max_actions_per_run=100)
    p = s.api.post("/candidates/force/preview", items(s, hs), expect={200, 409, 422})
    assert p.get("token") is None and "50" in str(p), p
    s.scan()
    assert removes(s) == [], "not the first fifty of them either"
    p = s.api.post("/candidates/force/preview", items(s, hs[:50]))
    assert p["token"] and p["with_data"]["count"] == 50, p["refused"]
    assert confirm(s, p["token"])["status"] == "done"
    assert sorted(h for h, _ in removes(s)) == sorted(hs[:50])


def test_fifty_counts_the_members_of_groups(ready, mocks_mod):
    w = group_world(mocks_mod)
    hs = [unseeded(w, f"Film {k}") for k in range(49)]
    s, r = ready(w, clean_cross_seeds=True)
    body = items(s, [r["original"], *hs])
    body["items"][0]["whole_group"] = True  # 50 named, 51 torrents
    p = s.api.post("/candidates/force/preview", body, expect={200, 409, 422})
    assert p.get("token") is None and removes(s) == [], p


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_acts_on_nothing_else(ready, mocks_mod, mode):
    """Approved, approved in advance and (automatic mode) eligible candidates wait for their own run."""
    w = waiting(mocks_mod)
    ok, _ = movie(w, "Birch Harbor")
    adv = unseeded(w, "Cobalt Bay")
    s, r = ready(w, max_actions_per_run=0)
    if mode == "manual":
        s.wait_apply(s.api.post(f"/candidates/{cand(s, ok)['id']}/approve")["apply_run_id"])
        in_advance(s, adv)
        make_ready(s, adv)
        s.scan()
        assert {cand(s, x)["status"] for x in (ok, adv)} == {"approved"}
    s.settings(mode=mode)
    s.settings(max_actions_per_run=10)
    assert force(s, r["original"])["status"] == "done"
    assert removes(s) == [(r["original"], True)]


def test_refused_removal_by_the_client_is_a_failure(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    set_client(s, ignore_removals=True)
    out = force(s, r["original"])
    assert [x["result"] for x in out["results"]] == ["failed"] and out["results"][0]["bytes_freed"] == 0, out
    assert cand(s, r["original"])["status"] == "failed" and removes(s) == [(r["original"], True)]
    s.scan()
    s.scan()
    assert len(removes(s)) == 1, "a failed forced removal is not repeated by later runs"


def test_queued_behind_a_running_scan(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    p = preview(s, r["original"])
    s.mocks.set_fault("radarr", "slow", delay_s=3.0)
    scan = s.api.post("/runs", {"dry_run": False}, expect=202)["id"]
    out = s.api.post("/candidates/force", {"token": p["token"]}, expect=202)
    assert out["status"] == "queued", out
    s.mocks.set_fault("radarr", None)
    s.wait_run(scan)
    while (out := s.api.get(f"/candidates/force/{out['id']}"))["status"] in ("queued", "running"):
        pass
    assert out["status"] == "done" and removes(s) == [(r["original"], True)], out


@pytest.mark.parametrize("when", ["queued or running", "after the removal"])
def test_power_cut_during_a_forced_removal(ready, mocks_mod, when):
    """The owner confirmed for now. A restart must not carry it out later, and never twice."""
    s, r = ready(waiting(mocks_mod))
    p = preview(s, r["original"])
    hub, record = s.mocks.hub, s.mocks.hub.record_call

    def record_and_die(name: str, method: str, params: Any) -> None:
        record(name, method, params)
        if method == "core.remove_torrent":
            s.backend.proc.kill()

    if when == "after the removal":
        hub.record_call = record_and_die
        fid = s.api.post("/candidates/force", {"token": p["token"]}, expect=202)["id"]
        s.backend.proc.wait(60)
        s.backend.log_file.close()
        hub.record_call = record
    else:
        fid = s.api.post("/candidates/force", {"token": p["token"]}, expect=202)["id"]
        s.backend.kill()
    sent = removes(s)
    assert sent == ([(r["original"], True)] if when == "after the removal" else [])
    s.backend.start()
    assert s.api.get(f"/candidates/force/{fid}")["status"] in ("failed", "refused", "done")
    s.api.post("/candidates/force", {"token": p["token"]}, expect=409)
    s.scan()
    s.scan()
    assert removes(s) == sent
    assert cand(s, r["original"])["status"] == ("gone" if sent else "waiting")


# ----------------------------------------------------------------------------------------------- W5: data groups


def group_world(mocks_mod: Any, *, seeded: timedelta = 5 * DAY) -> Any:
    """Original and cross-seed in a link folder; removed together with their data when both are ready."""
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    for k in ("original", "cross_seed"):
        t = w.torrent("deluge", w.roles[k])
        t.seeding_time_s, t.ratio = int(seeded.total_seconds()), 0.1
    return w


def test_one_member_of_a_group_goes_without_data(ready, mocks_mod):
    s, r = ready(group_world(mocks_mod), clean_cross_seeds=True)
    a, x = r["original"], r["cross_seed"]
    p = preview(s, a)
    (item,) = p["items"]
    assert item["hash"] == a and item["delete_data"] is False, p
    assert [m["hash"] for m in item["not_included"]] == [x], item
    assert confirm(s, p["token"])["status"] == "done"
    assert removes(s) == [(a, False)] and cand(s, x)["status"] != "done"


def test_whole_group_goes_with_its_data_last(ready, mocks_mod):
    s, r = ready(group_world(mocks_mod), clean_cross_seeds=True)
    a, x = r["original"], r["cross_seed"]
    p = preview(s, a, whole_group=True)
    assert {i["hash"]: i["requested"] for i in p["items"]} == {a: True, x: False}, p
    assert all({"seed_time_not_met"} <= set(overridden(p, h)) for h in (a, x)), p
    assert len({i["group"] for i in p["items"]}) == 1 and all(i["not_included"] == [] for i in p["items"]), p
    assert confirm(s, p["token"])["status"] == "done"
    assert [h for h, _ in removes(s)] == [x, a], "the cross-seed first"
    assert removes(s)[-1] == (a, True)


@pytest.mark.parametrize("change", ["excluded", "new member", "ignores the first removal"])
def test_whole_group_stops_as_one(ready, mocks_mod, change):
    s, r = ready(group_world(mocks_mod), clean_cross_seeds=True)
    a, x = r["original"], r["cross_seed"]
    p = preview(s, a, whole_group=True)
    assert p["token"]
    if change == "excluded":
        s.api.post("/exclusions", {"kind": "hash", "value": x}, expect=201)
    elif change == "new member":
        with world(s) as w:
            w.add_cross_seed("deluge", a, tracker_host=TRACKER_C)
    else:
        set_client(s, ignore_removals=True)
    confirm(s, p["token"])
    assert (a, True) not in removes(s), removes(s)
    if change != "ignores the first removal":
        assert removes(s) == []


def test_blocked_member_blocks_the_whole_group(ready, mocks_mod):
    w = group_world(mocks_mod)
    w.torrent("deluge", w.roles["cross_seed"]).trackers = []
    s, r = ready(w, clean_cross_seeds=True)
    p = preview(s, r["original"], whole_group=True)
    if any(i["hash"] == r["cross_seed"] for i in p["items"]):
        assert p["token"] is None and p["refused"], p
    if p["token"]:
        confirm(s, p["token"])
    assert (r["original"], True) not in removes(s), removes(s)


def test_named_twice_and_unknown_ids(ready, mocks_mod):
    s, r = ready(waiting(mocks_mod))
    i = cand(s, r["original"])["id"]
    s.api.post("/candidates/force/preview", {"items": [{"id": 9999}]}, expect=404)
    s.api.post("/candidates/force/preview", {"items": []}, expect=422)
    for key in ("status", "q", "all", "kind"):
        s.api.post("/candidates/force/preview", {"items": [{"id": i}], key: "waiting"}, expect=422)
    p = s.api.post(
        "/candidates/force/preview", {"items": [{"id": i}, {"id": i, "delete_data": False}]}, expect={200, 409, 422}
    )
    if p.get("token"):
        confirm(s, p["token"])
    assert len(removes(s)) <= 1 and (r["original"], True) not in removes(s), removes(s)


@pytest.mark.parametrize("order", [(None, False), (False, None)])
def test_named_twice_with_different_wishes(ready, mocks_mod, order):
    """ "Keep the files" and "as planned" for one torrent in one request: never the more destructive one."""
    s, r = ready(waiting(mocks_mod))
    i = cand(s, r["original"])["id"]
    body = {"items": [{"id": i, "delete_data": x} for x in order]}
    p = s.api.post("/candidates/force/preview", body, expect={200, 409, 422})
    if p.get("token"):
        confirm(s, p["token"])
    assert (r["original"], True) not in removes(s), removes(s)


@pytest.mark.parametrize("outage", [False, True])
def test_hit_and_run_is_shown_until_the_deletion_is_certain(ready, mocks_mod, outage):
    """W4: a superseded torrent that misses its seed time may count against the owner. One "torrent not found" (during
    an outage even a wrong one) is no proof that the tracker does not count it any more."""
    w = waiting(mocks_mod)
    h = w.roles["original"]
    company(w, TRACKER_A, n=60)
    s, r = ready(w)
    turn_on(s, {}, unregistered_min_scans=3, unregistered_min_hours=48)
    s.scan()
    if outage:
        for n in range(20):
            tracker(s, r[f"company-{TRACKER_A}-{n}"], "Error: Connection timed out")
    tracker(s, h, "Error: Torrent not found")
    s.scan()
    p = preview(s, h)
    (item,) = p["items"]
    assert item["kind"] == "superseded" and "seed_time_not_met" in overridden(p, h), item
    assert item["hit_and_run"] is True, item


def test_one_cross_seed_of_a_group_goes_without_data(ready, mocks_mod):
    s, r = ready(group_world(mocks_mod), clean_cross_seeds=True)
    assert force(s, r["cross_seed"])["status"] == "done"
    assert removes(s) == [(r["cross_seed"], False)] and cand(s, r["original"])["status"] != "done"


def test_decision_codes_do_not_change_through_a_preview(ready, mocks_mod):
    """W3, W4: asking changes nothing about what ordinary runs decide."""
    s, r = ready(waiting(mocks_mod, protector=True))
    before = {h: (c["status"], codes(c), c["delete_data"]) for h, c in s.candidates().items()}
    for item in ({}, {"delete_data": False}, {"whole_group": True}):
        preview(s, r["original"], **item)
    s.scan()
    assert {h: (c["status"], codes(c), c["delete_data"]) for h, c in s.candidates().items()} == before


# ----------------------------------------------------------------------------------- the hit-and-run warning, W4

UNTIL = {"unregistered_min_scans": 3, "unregistered_min_hours": 48}


@pytest.mark.parametrize("seeded", [False, True], ids=["owes seed time", "seeded enough"])
@pytest.mark.parametrize("state", ["healthy", "outage", "small tracker", "client restarted"])
@pytest.mark.parametrize("said", ["nothing", "once", "for days"])
@pytest.mark.parametrize("grabbed", [True, False], ids=["replaced", "not from an arr"])
def test_hit_and_run_matrix(ready, mocks_mod, grabbed, said, state, seeded):
    """The warning is only left out when nothing is owed, or when a healthy tracker has said for the whole waiting time
    that it deleted the torrent."""
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor") if grabbed else lone(w, "stranger", status="Announce OK", company_size=0)
    t = w.torrent("deluge", h)
    t.trackers = announce(LONE)
    t.ratio, t.seeding_time_s = 0.1, int((30 if seeded else 5) * 86400)
    company(w, LONE, n=4 if state == "small tracker" else 60)
    s, r = ready(w)
    turn_on(s, {}, **UNTIL)
    s.scan()
    if said != "nothing":
        tracker(s, h, "Error: Torrent not found")
        for _ in range(3 if said == "for days" else 1):
            s.scan()
        if said == "for days":
            age(s, 50 * HOUR)
            s.scan()
    if state == "outage":
        for n in range(20):
            tracker(s, r[f"company-{LONE}-{n}"], "Error: Connection timed out")
    elif state == "client restarted":
        for x in list(s.mocks.world.clients["deluge"].torrents):
            tracker(s, x.hash, "")
    s.scan()
    c = s.candidates().get(h)
    if c is None or c["status"] == "not_superseded":
        assert not grabbed or said != "nothing"
        return
    (item,) = preview(s, h)["items"]
    certain = said == "for days" and state == "healthy"
    assert item["hit_and_run"] is (not seeded and not certain), (item, c["reasons"])
    if certain and not (grabbed and seeded):  # a replaced one that is ready anyway goes as such (SPEC 5.7 U9)
        assert item["kind"] == "unregistered", item


def test_a_warning_that_appears_after_the_preview_refuses(ready, mocks_mod):
    """Shown without the warning, because the tracker had deleted it for days. Then the tracker lists it again."""
    w = base(mocks_mod, protector=False)
    h = unseeded(w, "Birch Harbor")
    w.torrent("deluge", h).trackers = announce(LONE)
    company(w, LONE, n=60)
    s, _ = ready(w)
    turn_on(s, {}, **UNTIL)
    s.scan()
    tracker(s, h, UNREGISTERED)
    for _ in range(3):
        s.scan()
    age(s, 50 * HOUR)
    s.scan()
    p = preview(s, h)
    assert p["items"][0]["hit_and_run"] is False, p
    tracker(s, h, "Announce OK")
    out = confirm(s, p["token"])
    assert out["status"] == "refused" and removes(s) == [], out


# ----------------------------------------------------------------------- random changes between preview and removal


@pytest.mark.parametrize("seed", range(int(os.environ.get("AJ_FORCE_SEEDS", "8"))))
def test_random_changes_never_lead_to_a_wrong_deletion(ready, mocks_mod, seed):
    """Two clients, several torrents, any of the changes above before or during the run. ``Watch`` judges the rest."""
    rnd = random.Random(seed)  # noqa: S311 - a repeatable order
    w = waiting(mocks_mod, protector=rnd.random() < 0.3)
    others = [unseeded(w, f"Film {k}") for k in range(3)]
    far = unseeded(w, "Far Film", client="qbittorrent")
    w.add_torrent("qbittorrent", "Open.Dataset.90.tar", trackers=announce(TRACKER_C))
    w.plex_sync_from_arr("radarr")
    s, r = ready(w, cross_seeds_use_hardlinks=False)
    watch = Watch(s)
    hashes = [r["original"], *rnd.sample([*others, far], rnd.randint(0, 3))]
    p = preview(s, *hashes, **rnd.choice([{}, {}, {"delete_data": False}]))
    assert p["token"], p
    watch.granted = {i["hash"]: i["delete_data"] for i in p["items"]}

    def cross_seed() -> None:
        with world(s) as live:
            h = rnd.choice([x for x in hashes if x != far])
            if live.clients["deluge"].torrent(h):
                where, path = rnd.choice([("deluge", None), ("deluge", "/downloads/links"), ("qbittorrent", "/data/x")])
                live.add_cross_seed(where, h, source_client="deluge", tracker_host=TRACKER_B, save_path=path)

    def change(among: list[Any]) -> None:
        for f in rnd.sample([cross_seed, cross_seed, *among], rnd.randint(1, 2)):
            with contextlib.suppress(KeyError):  # the change before this one took the torrent out of the client
                f() if f is cross_seed else f(s, r)

    if rnd.random() < 0.5:
        change([*CLIENT_CHANGES, *LIBRARY_CHANGES])
        got = s.api.post("/candidates/force", {"token": p["token"]}, expect={202, 409})
        ends(s, got)
    else:
        with contextlib.suppress(AssertionError), after_listing(s, lambda: change(CLIENT_CHANGES)):
            ends(s, s.api.post("/candidates/force", {"token": p["token"]}, expect={202, 409}))
    assert watch.wrong == [], watch.wrong
    assert {h for h, _, _ in watch.removed} <= set(hashes)
    watch.granted = {}  # nothing is left of the confirmation
    s.settings(mode="manual")
    s.scan(expect_status={"succeeded", "partial"})
    s.scan(expect_status={"succeeded", "partial"})
    assert watch.wrong == [], watch.wrong


CLIENT_CHANGES = [less_seeding, no_tracker, other_tracker, gone, excluded]
# only before the run: within one, the arrs and Plex are read once and not again before acting (SPEC 7, a known limit)
LIBRARY_CHANGES = [used_again, queued_again, plex_lists_it]


def ends(s: Stack, got: dict[str, Any]) -> None:
    while got.get("status") in ("queued", "running"):
        got = s.api.get(f"/candidates/force/{got['id']}")


def test_confirmed_while_the_daily_check_is_due(ready, mocks_mod):
    """Approved in advance AND forced: whichever comes first, it goes once."""
    w = waiting(mocks_mod)
    s, r = ready(w)
    in_advance(s, r["original"])
    make_ready(s, r["original"])
    s.scan()
    watch = Watch(s)
    watch.granted[r["original"]] = True
    p = preview(s, r["original"])
    s.wait_apply(s.api.post(f"/candidates/{cand(s, r['original'])['id']}/approve")["apply_run_id"])
    if p["token"]:
        ends(s, s.api.post("/candidates/force", {"token": p["token"]}, expect={202, 409}))
    s.scan()
    assert watch.wrong == [] and [h for h, _, _ in watch.removed] == [r["original"]]
