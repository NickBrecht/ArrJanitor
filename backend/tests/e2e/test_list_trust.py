"""E2E: incomplete or wrong torrent lists, vanished and returning torrents, removals that did not work
(SPEC 4.6, 6.1, 6.4c, 6.6 "Reappeared", 7 "Before acting" and step 6).

The library (``safety.base``): ``original`` is superseded and eligible; ``protector`` is a cross-seed that uses the
same data. With a correct list ArrJanitor removes the original WITHOUT data. A list that lost the protector makes the
data look unused, so the one thing that must never happen in most of these tests is ``(original, True)``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from .harness import Stack, remove_calls
from .safety import (
    CLIENTS,
    DAY,
    HOUR,
    TRACKER_C,
    announce,
    base,
    client_out,
    codes,
    full_listings,
    movie,
    need,
    only_removals,
    put_back,
    removes,
    scenario,
    set_client,
    shift_back,
    start,
    take_out,
    world,
)


@pytest.fixture
def trust(stack):
    """``trust(world, **settings)``: a started stack whose backend implements SPEC 4.6."""

    def make(w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
        s, r = start(stack, w, **settings)
        need(s, "accept_list")
        return s, r

    return make


def held(s: Stack, reason: str, *, known: int, listed: int, missing: int, client: str = "deluge") -> dict[str, Any]:
    """A held list as the owner sees it: on the client, on the dashboard, in the run and once in the audit log."""
    hold = client_out(s, client)["list_hold"]
    assert hold is not None, client_out(s, client)
    got = {k: hold[k] for k in ("reason", "known", "listed", "missing")}
    assert got == {"reason": reason, "known": known, "listed": listed, "missing": missing}, hold
    assert client_out(s, client)["last_error"], "the hold is not named in last_error"
    dash = s.api.get("/dashboard")["client_list_holds"]
    assert [(h["client_id"], h["hold"]["reason"]) for h in dash] == [(s.ids[client], reason)], dash
    run = s.api.page("/runs")[0]
    assert run["status"] == "partial" and reason in str(run["failures"]), run
    return hold


def frozen(s: Stack, before: tuple[dict[str, Any], dict[str, Any]]) -> None:
    """A partial run leaves every torrent row and every candidate decision as it was."""
    t, c = before
    assert set(s.torrents()) == set(t)
    now = {h: (x["status"], x["delete_data"], codes(x)) for h, x in s.candidates().items()}
    assert now == {h: (x["status"], x["delete_data"], codes(x)) for h, x in c.items()}


# ------------------------------------------------------------------------------------------ L1: rejected lists


@pytest.mark.parametrize("client", CLIENTS)
def test_empty_list_is_refused_and_nothing_acts(trust, mocks_mod, client):
    s, r = trust(base(mocks_mod, client))
    s.scan()  # report mode: 7 torrents known
    before = (s.torrents(), s.candidates())
    assert len(before[0]) == 7 and before[1][r["original"]]["delete_data"] is False
    s.settings(mode="auto")
    set_client(s, client, list_fault="empty")

    s.scan(expect_status="partial")
    s.scan(expect_status="partial")
    held(s, "list_empty", known=7, listed=0, missing=7, client=client)
    frozen(s, before)
    assert removes(s) == []
    assert len(s.audit(event="client_list_held")) == 1, "one entry per hold, not one per run"

    set_client(s, client, list_fault=None)
    s.scan()
    assert client_out(s, client)["list_hold"] is None and client_out(s, client)["last_error"] is None
    assert s.api.get("/dashboard")["client_list_holds"] == []
    assert removes(s) == [(r["original"], False)]
    only_removals(s)


@pytest.mark.parametrize("fault", ["malformed_row", "missing_hash", "missing_save_path"])
@pytest.mark.parametrize("client", CLIENTS)
def test_malformed_row_fails_the_whole_list(trust, mocks_mod, client, fault):
    """The unreadable row is the protector: skipping just that row would delete its data."""
    s, r = trust(base(mocks_mod, client))
    s.scan()
    before = (s.torrents(), s.candidates())
    s.settings(mode="auto")
    set_client(s, client, list_fault=fault)
    run = s.scan(expect_status="partial")
    assert len(run["failures"]) == 1 and client_out(s, client)["last_error"], run
    frozen(s, before)
    assert removes(s) == []
    set_client(s, client, list_fault=None)
    s.scan()
    assert removes(s) == [(r["original"], False)]


def test_half_loaded_list_that_grows_never_deletes_data(trust, mocks_mod):
    """2, 4, then all 7 torrents. 5 missing of 7 is below the absolute floor of L1, so 6.4c has to catch it."""
    w = scenario(mocks_mod, "safety_half_loaded_list")
    w.clients["deluge"].load_steps = []
    s, r = trust(w)
    s.scan()
    s.settings(mode="auto")
    set_client(s, load_steps=[2])
    s.scan(expect_status={"succeeded", "partial"})
    assert removes(s) == [], removes(s)
    set_client(s, load_steps=[4])
    s.scan(expect_status={"succeeded", "partial"})
    assert removes(s) == [], removes(s)
    s.scan()
    assert removes(s) == [(r["original"], False)]


def test_first_contact_with_a_loading_client(trust, mocks_mod):
    """Nothing is known yet, so only the stable-list rule (L4) can notice: the first list lacks the protector."""
    s, r = trust(scenario(mocks_mod, "safety_row_missing_once"), mode="auto")
    s.scan(expect_status={"succeeded", "partial"})
    s.scan()
    assert removes(s) == [(r["original"], False)]
    assert full_listings(s) >= 3


def test_row_missing_from_the_list_read_before_acting(trust, mocks_mod):
    """The scan's list is complete, the next one lacks the protector, later ones are complete again."""
    s, r = trust(base(mocks_mod))
    s.scan()
    s.settings(mode="auto")
    set_client(s, load_steps=[7, 6])
    s.scan()
    assert removes(s) == [(r["original"], False)]
    assert client_out(s)["list_hold"] is None


def test_list_that_never_settles_is_unstable_and_cannot_be_accepted(trust, mocks_mod):
    s, r = trust(base(mocks_mod))
    s.scan()
    before = (s.torrents(), s.candidates())
    s.settings(mode="auto")
    n = full_listings(s)
    set_client(s, load_steps=[7, 6, 7, 6])
    s.scan(expect_status="partial")
    assert full_listings(s) - n == 4, "at most 4 lists"
    hold = client_out(s)["list_hold"]
    assert hold["reason"] == "list_unstable" and hold["can_accept"] is False, hold
    s.api.post(f"/download-clients/{s.ids['deluge']}/accept-list", {"listed": hold["listed"]}, expect=409)
    assert removes(s) == [] and set(s.candidates()) == set(before[1])
    set_client(s, load_steps=[])
    s.scan()
    assert removes(s) == [(r["original"], False)] and client_out(s)["list_hold"] is None


def test_report_mode_and_dry_run_do_not_list_twice(trust, mocks_mod):
    s, _ = trust(base(mocks_mod))
    for dry in (False, True):
        n = full_listings(s)
        s.scan(dry_run=dry)
        assert full_listings(s) - n == 1
    assert removes(s) == []


def test_ten_missing_is_refused_nine_is_not(trust, mocks_mod):
    s, r = trust(base(mocks_mod, extra=20))
    s.scan()
    s.settings(mode="auto", max_actions_per_run=0)
    out = take_out(s, *(r[f"extra{n}"] for n in range(1, 11)))
    s.scan(expect_status="partial")
    held(s, "list_dropped", known=23, listed=13, missing=10)
    put_back(s, out[:1])
    s.scan()
    assert client_out(s)["list_hold"] is None and len(s.torrents()) == 14
    assert removes(s) == []


def test_slow_loss_adds_up(trust, mocks_mod):
    """Six torrents missing per scan: vanished ones stay known for 24 h, so the second scan is refused."""
    s, r = trust(base(mocks_mod, extra=20))
    s.scan()
    take_out(s, *(r[f"extra{n}"] for n in range(1, 7)))
    s.scan()
    take_out(s, *(r[f"extra{n}"] for n in range(7, 13)))
    s.scan(expect_status="partial")
    held(s, "list_dropped", known=23, listed=11, missing=12)


def test_same_count_with_other_torrents_is_refused(trust, mocks_mod):
    """12 torrents replaced by 12 others: the count is right, the list is another one."""
    s, r = trust(base(mocks_mod, extra=12))
    s.scan()
    s.settings(mode="auto")
    take_out(s, *(r[f"extra{n}"] for n in range(1, 13)))
    with world(s) as w:
        for n in range(12):
            w.add_torrent("deluge", f"Other.Dataset.{n:02d}.tar", trackers=announce(TRACKER_C))
    s.scan(expect_status="partial")
    held(s, "list_dropped", known=15, listed=15, missing=12)
    assert removes(s) == []


# ----------------------------------------------------------------------------------------- two Deluge daemons


def test_other_deluge_daemon_is_held_until_accepted(trust, mocks_mod):
    w = scenario(mocks_mod, "safety_two_deluge_hosts")
    a, b = (h.id for h in w.clients["deluge"].hosts)
    w.clients["deluge"].daemon_connected, w.clients["deluge"].connected_host = True, a
    s, r = trust(w)
    s.scan()
    before = (s.torrents(), s.candidates())
    s.settings(mode="auto")
    set_client(s, connected_host=b)
    s.scan(expect_status="partial")
    hold = held(s, "daemon_changed", known=7, listed=7, missing=0)
    frozen(s, before)
    assert hold["can_accept"] is True and removes(s) == []
    s.api.post(f"/download-clients/{s.ids['deluge']}/accept-list", {"listed": 7})
    s.scan()
    assert client_out(s)["list_hold"] is None
    assert removes(s) == [(r["original"], False)]
    s.scan()  # the new daemon is the stored one now
    set_client(s, connected_host=a)
    s.scan(expect_status="partial")
    assert client_out(s)["list_hold"]["reason"] == "daemon_changed"


def test_disconnected_web_ui_with_two_daemons_is_left_alone(trust, mocks_mod):
    """Choosing a daemon is the owner's decision: the scan fails and says where to connect one."""
    w = scenario(mocks_mod, "safety_two_deluge_hosts")
    w.clients["deluge"].daemon_connected = True
    s, _ = trust(w)
    s.scan()
    s.settings(mode="auto")
    set_client(s, daemon_connected=False, connected_host=None)
    s.scan(expect_status="partial")
    res = s.api.post(f"/download-clients/{s.ids['deluge']}/test")
    assert res["ok"] is False and "Connection Manager" in str(res), res
    assert "Connection Manager" in client_out(s)["last_error"]
    assert not [q for q in s.mocks.requests("deluge") if q.get("rpc") == "web.connect"]
    assert s.mocks.world.clients["deluge"].daemon_connected is False and removes(s) == []


# --------------------------------------------------------------------------------------------- short arr queue


@pytest.mark.parametrize(
    ("fault", "status"),
    [("short_page", "partial"), ("changes_always", "partial"), ("changes_once", "succeeded"), (None, "succeeded")],
)
def test_short_queue_page(trust, mocks_mod, fault, status):
    """The original's own queue record is on page 2: with a complete queue it is kept, with a short one nothing acts."""
    w = scenario(mocks_mod, "safety_short_queue_page")
    w.instances["radarr"].queue_fault = fault
    s, r = trust(w, mode="auto")
    run = s.scan(expect_status=status)
    assert removes(s) == [], run
    if status == "partial":
        assert "radarr" in str(run["failures"]).lower(), run
    else:
        assert s.torrents()[r["original"]]["headline_reason"] == "in_arr_queue"


# --------------------------------------------------------------------------------- cross-seed added during the run


@pytest.mark.parametrize("mode", ["auto", "manual"])
def test_cross_seed_added_between_scan_and_action(trust, mocks_mod, mode):
    s, r = trust(scenario(mocks_mod, "safety_cross_seed_added_late"))
    if mode == "manual":  # the approval's own run is the one in which the protector joins
        with world(s) as w:
            late, w.clients["deluge"].late_torrents = w.clients["deluge"].late_torrents, []
        s.settings(mode="manual")
        s.scan()
        c = s.candidates()[r["original"]]
        assert c["status"] == "pending_approval" and c["delete_data"] is True, c
        with world(s) as w:
            late[0].after_listings = w.clients["deluge"].listings + 1
            w.clients["deluge"].late_torrents = late
        s.wait_apply(s.api.post(f"/candidates/{c['id']}/approve")["apply_run_id"])
    else:
        s.settings(mode="auto")
        s.scan()
    assert r["protector"] in {t.hash for t in s.mocks.world.clients["deluge"].torrents}
    # keeping the data is less destructive than what was approved, so the approval covers it
    assert removes(s) == [(r["original"], False)]


# ------------------------------------------------------------------------------------------- 6.4c: vanished sharer


@pytest.mark.parametrize("where", ["deluge", "qbittorrent"])
def test_vanished_cross_seed_blocks_data_for_24_hours(trust, mocks_mod, where):
    w = base(mocks_mod, protector=where == "deluge")
    if where == "qbittorrent":
        x = w.add_cross_seed("qbittorrent", w.roles["original"], source_client="deluge", added_at=w.anchor - 50 * DAY)
        w.torrent("qbittorrent", x).save_path = "/data/torrents/complete"
        w.add_torrent("qbittorrent", "Open.Dataset.90.tar", trackers=announce(TRACKER_C))
        w.roles["protector"] = x
    s, r = trust(w)
    s.scan()
    assert s.candidates()[r["original"]]["delete_data"] is False
    s.settings(mode="auto")
    take_out(s, r["protector"], client=where)
    t0 = datetime.now(UTC)
    for _ in range(2):
        s.scan()
        c = s.candidates()[r["original"]]
        assert c["status"] == "waiting" and "vanished_sharer" in codes(c), c
        (v,) = c["shares_data_with_vanished"]
        assert v["hash"] == r["protector"] and v["client_id"] == s.ids[where], v
        until, seen = (datetime.fromisoformat(v[k]) for k in ("hold_until", "last_seen_at"))
        assert until - seen >= timedelta(hours=24) and seen <= t0
        assert datetime.fromisoformat(c["eligible_at"]) >= until
    assert removes(s) == []

    assert shift_back(s, "vanished_torrent", "vanished_at", 23 * HOUR) == 1
    s.scan()
    assert removes(s) == []
    shift_back(s, "vanished_torrent", "vanished_at", 2 * HOUR)
    s.scan()
    assert removes(s) == [(r["original"], True)]


def test_hold_runs_from_the_first_scan_without_it_not_from_the_last_one_with_it(trust, mocks_mod):
    """ArrJanitor was off for three days: 24 h "after it was last seen" would already be over at the first scan."""
    s, r = trust(base(mocks_mod))
    s.scan()
    s.settings(mode="auto")
    shift_back(s, "torrent", "last_seen_at", 3 * DAY)
    take_out(s, r["protector"])
    s.scan()
    s.scan()
    assert s.candidates()[r["original"]]["status"] == "waiting" and removes(s) == []


def test_vanished_sharer_withdraws_an_approval(trust, mocks_mod):
    s, r = trust(base(mocks_mod), mode="manual", max_actions_per_run=0)
    h = r["original"]
    s.scan()
    s.wait_apply(s.api.post(f"/candidates/{s.candidates()[h]['id']}/approve")["apply_run_id"])
    assert s.candidates()[h]["status"] == "approved"
    s.settings(max_actions_per_run=10)
    gone = take_out(s, r["protector"])
    s.scan()
    c = s.candidates()[h]
    assert c["status"] == "waiting" and c["decided_by"] is None, c
    assert c["approval_revoked"]["cause"] == "vanished_sharer" and c["approval_revoked"]["to_action"] is None, c
    assert "approv" in c["summary"].lower(), c["summary"]
    put_back(s, gone)
    s.scan()
    assert s.candidates()[h]["status"] == "pending_approval" and removes(s) == []


def test_vanished_cross_seed_that_returns_keeps_its_data(trust, mocks_mod):
    s, r = trust(base(mocks_mod))
    s.scan()
    s.settings(mode="auto")
    gone = take_out(s, r["protector"])
    s.scan()
    assert removes(s) == []
    put_back(s, gone)
    s.scan()
    assert removes(s) == [(r["original"], False)]


def test_vanished_member_makes_a_data_group_wait(trust, mocks_mod):
    """clean_cross_seeds: original and cross-seed would go together with data; a second sharer just vanished."""
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    a = w.roles["original"]
    second = w.add_cross_seed("deluge", a, tracker_host=TRACKER_C, added_at=w.anchor - DAY, ratio=0.0)
    s, r = trust(w, clean_cross_seeds=True)
    s.scan()
    s.settings(mode="auto")
    take_out(s, second)
    s.scan()
    c = s.candidates()
    assert {c[r[k]]["status"] for k in ("original", "cross_seed")} == {"waiting"}, c
    assert removes(s) == []


# ----------------------------------------------------------------------------------------------- L3: accept-list


def test_accept_list_flow(trust, mocks_mod):
    s, r = trust(base(mocks_mod, extra=16))
    s.scan()
    s.settings(mode="auto")
    # a real mass removal, protector included
    take_out(s, r["protector"], *(r[f"extra{n}"] for n in range(1, 13)))
    s.scan(expect_status="partial")
    hold = held(s, "list_dropped", known=19, listed=6, missing=13)
    assert hold["can_accept"] is True and hold["accepted"] is False
    url = f"/download-clients/{s.ids['deluge']}/accept-list"
    s.api.post(url, {"listed": 7}, expect=409)
    s.api.post(url, {"listed": -1}, expect=422)
    runs = len(s.api.page("/runs"))
    out = s.api.post(url, {"listed": 6})
    assert out["list_hold"]["accepted"] is True, out
    assert len(s.api.page("/runs")) == runs and removes(s) == [], "accepting starts nothing"
    assert len(s.audit(event="client_list_accepted")) == 1

    s.scan()
    assert client_out(s)["list_hold"] is None and len(s.torrents()) == 6 - 1
    # the owner said the torrents are gone: no vanished rows, so the data is no longer shared
    assert removes(s) == [(r["original"], True)]
    s.api.post(url, {"listed": 6}, expect=409)  # not held any more


def test_accepted_count_does_not_cover_a_further_loss(trust, mocks_mod):
    s, r = trust(base(mocks_mod, extra=16))
    s.scan()
    s.settings(mode="auto")
    take_out(s, r["protector"], *(r[f"extra{n}"] for n in range(1, 13)))
    s.scan(expect_status="partial")
    s.api.post(f"/download-clients/{s.ids['deluge']}/accept-list", {"listed": 6})
    set_client(s, list_fault="empty")
    s.scan(expect_status="partial")
    assert client_out(s)["list_hold"]["listed"] == 0
    assert removes(s) == [] and len(s.torrents()) == 19


def test_nothing_to_accept(trust, mocks_mod):
    s, _ = trust(base(mocks_mod))
    s.scan()
    s.api.post(f"/download-clients/{s.ids['deluge']}/accept-list", {"listed": 7}, expect=409)
    s.api.post("/download-clients/999/accept-list", {"listed": 7}, expect=404)


# --------------------------------------------------------------------------------- 7 step 6: confirming removals


@pytest.mark.parametrize("client", CLIENTS)
def test_removal_answered_ok_but_still_listed(trust, mocks_mod, client):
    s, r = trust(base(mocks_mod, client, protector=False))
    h = r["original"]
    s.scan()
    size = s.candidates()[h]["reclaimable_bytes"]
    assert size > 0
    s.settings(mode="auto")
    set_client(s, client, ignore_removals=True)
    run = s.scan()
    c = s.candidates()[h]
    assert removes(s) == [(h, True)]
    assert c["status"] == "failed" and "still lists" in c["result_message"], c
    assert run["stats"]["actions_ok"] == 0 and s.api.get("/dashboard")["freed_bytes_total"] == 0, run
    a = [x for x in s.audit(event="action", hash=h) if not x["dry_run"]]
    assert [x["result"] for x in a] == ["failed"] and not a[0]["bytes_freed"], a

    set_client(s, client, ignore_removals=False)
    s.scan()
    c = s.candidates()[h]
    assert c["status"] == "done" and c["removal_confirmed"] is True, c
    assert s.api.get("/dashboard")["freed_bytes_total"] == size


def test_group_stops_when_the_first_removal_does_not_work(trust, mocks_mod):
    """5.6 X10: the member that deletes the data comes last and must not run while the cross-seed is still there."""
    s, r = trust(scenario(mocks_mod, "d34_single_file_cross_seed"), clean_cross_seeds=True)
    s.scan()
    set_client(s, ignore_removals=True)
    s.settings(mode="auto")
    s.scan()
    got = removes(s)
    assert got and {h for h, _ in got} == {r["cross_seed"]}, got
    assert s.candidates()[r["original"]]["status"] != "done"
    assert s.api.get("/dashboard")["freed_bytes_total"] == 0


def test_unconfirmed_removal_is_settled_by_the_next_scan(trust, mocks_mod):
    """The client stops answering right after the removal: the action stays ok, but is marked unconfirmed."""
    s, r = trust(base(mocks_mod, protector=False))
    h = r["original"]
    s.scan()
    hub, record = s.mocks.hub, s.mocks.hub.record_call

    def record_then_fail(name: str, method: str, params: Any) -> None:
        record(name, method, params)
        if method == "core.remove_torrent":
            s.mocks.set_fault("deluge", "http500", ["core.get_torrents_status"])

    hub.record_call = record_then_fail
    s.settings(mode="auto")
    run = s.scan(expect_status={"succeeded", "partial"})
    c = s.candidates()[h]
    assert removes(s) == [(h, True)]
    assert c["status"] == "done" and c["removal_confirmed"] is False, c
    assert run["stats"]["removals_unconfirmed"] == 1, run["stats"]
    hub.record_call = record
    s.mocks.set_fault("deluge", None)
    s.scan()
    c = s.candidates()[h]
    assert c["status"] == "done" and c["removal_confirmed"] is True, c
    assert removes(s) == [(h, True)]


# -------------------------------------------------------------------------------------------- 6.6: reappeared


def test_gone_torrent_that_returns_does_not_use_its_old_approval(trust, mocks_mod):
    s, r = trust(base(mocks_mod), mode="manual", max_actions_per_run=0)
    h = r["original"]
    s.scan()
    # cap 0: approved, but not executed
    s.wait_apply(s.api.post(f"/candidates/{s.candidates()[h]['id']}/approve")["apply_run_id"])
    c = s.candidates()[h]
    assert c["status"] == "approved" and c["decided_by"] and removes(s) == [], c
    out = take_out(s, h)
    s.scan()
    assert s.candidates()[h]["status"] == "gone"
    s.settings(max_actions_per_run=10)
    put_back(s, out)
    s.scan()
    c = s.candidates()[h]
    assert c["status"] == "waiting" and "grace_not_elapsed" in codes(c), c
    assert c["reappeared_at"] and c["decided_by"] is None and c["decided_at"] is None, c
    grace = datetime.fromisoformat(c["eligible_at"]) - datetime.fromisoformat(c["reappeared_at"])
    assert grace == timedelta(hours=96), c
    assert removes(s) == []

    # past the new grace it asks again; the old approval still does nothing
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"grace_hours": 0})
    s.scan()
    assert s.candidates()[h]["status"] == "pending_approval" and removes(s) == []
    s.wait_apply(s.api.post(f"/candidates/{c['id']}/approve")["apply_run_id"])
    assert removes(s) == [(h, False)]


def test_removed_torrent_added_again_is_not_removed_at_once(trust, mocks_mod):
    """Automatic mode removed it; the owner adds the same torrent again (it must get the full grace period)."""
    s, r = trust(base(mocks_mod))
    h = r["original"]
    s.scan()
    with world(s) as w:
        copy = w.torrent("deluge", h).model_copy(deep=True)
    s.settings(mode="auto")
    s.scan()
    assert removes(s) == [(h, False)] and s.candidates()[h]["status"] == "done"
    put_back(s, [copy])
    s.scan()
    s.scan()
    c = s.candidates()[h]
    assert c["status"] == "waiting" and c["reappeared_at"], c
    assert c["executed_at"] is None and c["result_message"] is None and c["removal_confirmed"] is None, c
    assert removes(s) == [(h, False)]


def test_reappeared_with_grace_zero_needs_one_more_scan(trust, mocks_mod):
    s, r = trust(base(mocks_mod), max_actions_per_run=0)
    s.api.patch(f"/rules/{s.default_rule()['id']}", {"grace_hours": 0})
    s.settings(mode="auto")
    s.scan()
    out = take_out(s, r["original"])
    s.scan()
    s.settings(max_actions_per_run=10)
    put_back(s, out)
    s.scan()
    c = s.candidates()[r["original"]]
    assert c["status"] == "waiting" and "grace_not_elapsed" in codes(c) and removes(s) == [], c
    s.scan()
    assert removes(s) == [(r["original"], False)]


@pytest.mark.parametrize(("verb", "status"), [("skip", "skipped"), ("exclude", "excluded")])
def test_skip_and_exclude_survive_an_absence(trust, mocks_mod, verb, status):
    s, r = trust(base(mocks_mod), mode="manual")
    h = r["original"]
    s.scan()
    s.api.post(f"/candidates/{s.candidates()[h]['id']}/{verb}")
    out = take_out(s, h)
    s.scan()
    put_back(s, out)
    s.settings(mode="auto")
    s.scan()
    assert s.candidates()[h]["status"] == status and removes(s) == []


# ----------------------------------------------------------------------------------------- 6.1: no tracker host


def test_torrent_without_a_tracker_waits(trust, mocks_mod):
    w = base(mocks_mod, protector=False)
    w.torrent("deluge", w.roles["original"]).trackers = []
    s, r = trust(w, mode="auto")
    s.scan()
    c = s.candidates()[r["original"]]
    assert c["status"] == "waiting" and "no_tracker_host" in codes(c), c
    assert c["eligible_at"] is None and c["tracker_host"] is None
    assert removes(s) == []


def test_two_clients_one_held_list_stops_both(trust, mocks_mod):
    """An untrusted list in one client blocks actions in the other one too (6.4: data is shared across clients)."""
    w = base(mocks_mod, protector=False)
    q, _ = movie(w, "Birch Harbor", client="qbittorrent")
    s, r = trust(w)
    s.scan()
    s.settings(mode="auto")
    set_client(s, "deluge", list_fault="empty")
    s.scan(expect_status="partial")
    assert removes(s) == []
    set_client(s, "deluge", list_fault=None)
    s.scan()
    assert remove_calls(s, "deluge") == [(r["original"], True)] and remove_calls(s, "qbittorrent") == [(q, True)]


# ------------------------------------------------------------------- 5.8: video files that no import accounts for


def test_pack_with_files_that_were_never_imported_needs_an_approval(trust, new_world):
    """A pack of 10 of which 8 episodes were imported and all 8 replaced: it may hold the only copy of the other 2."""
    w = new_world()
    now = w.anchor
    eps = w.add_episodes(w.add_series("Quiet Harbor"), 1, 10)
    files = [(f"Quiet.Harbor.S01E{n:02d}.1080p-PACK.mkv", 1_000_000_000 + n) for n in range(1, 11)]
    pack = w.add_torrent("deluge", "Quiet.Harbor.S01.1080p-PACK", files=files, added_at=now - 40 * DAY, ratio=2.0)
    w.grab("sonarr", pack, eps, at=now - 40 * DAY)
    for e in eps[:8]:
        w.import_("sonarr", pack, e, at=now - 40 * DAY + HOUR)
    for n, e in enumerate(eps[:8], 1):
        t = w.add_torrent("deluge", f"Quiet.Harbor.S01E{n:02d}.2160p-ONE", added_at=now - 20 * DAY, size=5 * 10**9 + n)
        w.grab("sonarr", t, e, at=now - 20 * DAY)
        w.import_("sonarr", t, e, at=now - 20 * DAY + HOUR)
    w.roles = {"pack": pack}
    s, _ = trust(w, mode="auto")
    s.scan()
    s.scan()
    c = s.candidates()[pack]
    assert c["status"] == "pending_approval" and c["requires_approval"] is True, c
    assert c["unaccounted_files"] == 2 and "unaccounted_files" in codes(c) and c["delete_data"] is True, c
    assert removes(s) == []
    s.wait_apply(s.api.post(f"/candidates/{c['id']}/approve")["apply_run_id"])
    assert removes(s) == [(pack, True)]
