"""E2E: superseded cross-seeds (SPEC 5.6, setting ``clean_cross_seeds``), real backend + localhost mocks.

Worlds are the mocks' D34-D41 scenarios (``arrjanitor_mocks.cross_seed_scenarios``) plus variants built here. The
default rule is set to what the scenario notes assume: 14 days seed time OR ratio 1.0, 96 h grace, remove with data.
Every test checks what the API reports and which write calls the mocks received.
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Any

import pytest

from .harness import Stack, remove_calls
from .safety import shift_back
from .test_scenarios import assert_no_writes

ACTIVE = {"eligible", "pending_approval", "approved", "waiting"}


# ----------------------------------------------------------------------------------------------- helpers


def scenario(mocks_mod: Any, name: str) -> Any:
    return importlib.import_module(f"{mocks_mod.__name__}.scenarios").SCENARIOS[name]()


def start(stack: Any, world: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
    roles = dict(world.roles)
    s: Stack = stack(world)
    rule = s.default_rule()
    s.api.patch(
        f"/rules/{rule['id']}",
        {"min_seed_time_hours": 336, "min_ratio": 1.0, "seed_requirement": "any", "grace_hours": 96},
    )
    s.settings(**{"clean_cross_seeds": True, **settings})
    return s, roles


def codes(x: dict[str, Any]) -> list[str]:
    return [r["code"] for r in x["reasons"]]


def group_hashes(c: dict[str, Any]) -> set[str]:
    return {m["hash"] for m in c["data_group"]}


def all_removes(s: Stack) -> list[tuple[str, bool]]:
    out: list[tuple[str, bool]] = []
    for k in s.kinds:
        if k in ("deluge", "qbittorrent", "transmission"):
            out += remove_calls(s, k)
    return out


def last_run(s: Stack) -> dict[str, Any]:
    return s.api.page("/runs")[0]


def restart(s: Stack) -> None:
    s.backend.stop()
    s.backend.start()


# ------------------------------------------------------------------------------- D51: setting off (default)


@pytest.mark.parametrize(
    "name",
    [
        "d34_single_file_cross_seed",
        "d34_cross_client",
        "d37_two_cross_seeds_two_trackers",
        "d41_parent_removed_by_hand_then_upgraded_stage1",
    ],
)
def test_setting_off_no_cross_seed_is_ever_a_candidate(stack, mocks_mod, name):
    world = scenario(mocks_mod, name)
    roles = dict(world.roles)
    s: Stack = stack(world)
    assert s.api.get("/settings")["clean_cross_seeds"] is False  # default off
    s.settings(mode="auto")
    s.scan()
    s.mocks.advance(days=30)  # every cross-seed would meet any rule by now
    s.scan()
    xs = {h for r, h in roles.items() if r.startswith("cross_seed")}
    cands, torrents = s.candidates(), s.torrents()
    for h in xs:
        assert h not in cands, cands.get(h)
        assert torrents[h]["is_cross_seed"] is False and torrents[h]["cross_seed_parents"] == [], torrents[h]
        assert torrents[h]["headline_reason"] == "not_grabbed_by_arr", torrents[h]
    assert not any(h in xs for h, _ in all_removes(s)), all_removes(s)
    assert s.api.page("/torrents", cross_seed="true") == []
    assert all(c["data_group"] == [] for c in cands.values())


# --------------------------------------------------------------------------------------------- D34 shapes


def test_d34_without_hardlinks_waits_and_removes_the_group_together(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"))
    a, x = r["original"], r["cross_seed"]
    s.scan()  # report mode
    c = s.candidates()
    assert c[x]["is_cross_seed"] is True and [p["hash"] for p in c[x]["cross_seed_parents"]] == [a], c[x]
    assert s.torrents()[x]["headline_reason"] == "superseded_cross_seed"
    assert c[x]["status"] == "eligible" and c[a]["status"] == "eligible", (c[x], c[a])
    assert c[x]["delete_data"] is True and c[a]["delete_data"] is True, (c[x], c[a])
    assert group_hashes(c[a]) == {x} and group_hashes(c[x]) == {a}
    assert s.api.page("/candidates", cross_seed="true")[0]["hash"] == x
    assert {t["hash"] for t in s.api.page("/torrents", cross_seed="true")} == {x}
    assert_no_writes(s)

    s.scan(dry_run=True)
    assert_no_writes(s)
    dry = last_run(s)["stats"]
    assert [g["result"] for g in dry["groups"]] == ["dry_run"], dry["groups"]

    s.settings(mode="auto")
    run = s.scan()
    assert all_removes(s) == [(x, True), (a, True)]  # cross-seed first, both with data, one run
    assert [g["result"] for g in run["stats"]["groups"]] == ["ok"] and run["stats"]["groups_aborted"] == 0
    acts = [e for e in s.audit() if e["event"] == "action" and not e["dry_run"]]
    gids = {e["group"] for e in acts}
    assert len(acts) == 2 and len(gids) == 1 and None not in gids, acts
    assert {e["hash"] for e in s.audit(group=gids.pop()) if e["event"] == "action" and not e["dry_run"]} == {a, x}


def test_d34_waiting_cross_seed_holds_the_original_then_both_go(stack, mocks_mod):
    """D45: parent eligible, cross-seed not yet (hardlinks not declared): parent WAITING group_waiting, nothing
    removed; both removed with data in the run where the cross-seed becomes eligible."""
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    x = w.roles["cross_seed"]
    t = w.torrent("deluge", x)
    t.seeding_time_s, t.ratio = 5 * 86400, 0.2  # 5 days seeded on its tracker
    s, r = start(stack, w, mode="auto")
    a = r["original"]
    s.scan()
    c = s.candidates()
    assert c[a]["status"] == "waiting" and "group_waiting" in codes(c[a]), c[a]
    assert c[x]["status"] == "waiting", c[x]
    m = next(m for m in c[a]["data_group"] if m["hash"] == x)
    assert m["waits_for"] is True and m["candidate_id"] == c[x]["id"], m
    assert all_removes(s) == []
    s.mocks.advance(days=10)
    s.scan()
    assert all_removes(s) == [(x, True), (a, True)]


def test_d34_with_hardlinks_each_deletes_its_own_data(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"), cross_seeds_use_hardlinks=True)
    a, x = r["original"], r["cross_seed"]
    s.scan()
    c = s.candidates()
    assert c[a]["delete_data"] is True and c[x]["delete_data"] is True, (c[a], c[x])
    assert c[a]["reclaimable_uncertain"] is True and c[x]["reclaimable_uncertain"] is True, (c[a], c[x])
    assert c[a]["data_group"] == [] and c[x]["data_group"] == [], (c[a]["data_group"], c[x]["data_group"])
    assert_no_writes(s)
    s.settings(mode="auto")
    s.scan()
    assert sorted(all_removes(s)) == sorted([(x, True), (a, True)])


def test_d34_cross_client_copy_is_removed_keep_data(stack, mocks_mod):
    """Manager decision: cross-client copies are removed keep-data (space not reclaimed, known limit)."""
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"))
    a, x = r["original"], r["cross_seed"]
    s.scan()
    c = s.candidates()
    assert c[x]["is_cross_seed"] is True, c.get(x)
    p = c[x]["cross_seed_parents"][0]
    assert p["hash"] == a and p["client_name"] == "deluge", p
    assert c[x]["client_name"] == "qbittorrent"
    s.settings(mode="auto")
    s.scan()
    # one group, cross-seed first: the copy in the other client is removed keeping its (linked) files, then the
    # original with data, once nothing else references it
    assert remove_calls(s, "qbittorrent") == [(x, False)], remove_calls(s, "qbittorrent")
    assert remove_calls(s, "deluge") == [(a, True)], remove_calls(s, "deluge")
    g = last_run(s)["stats"]["groups"]
    assert [(m["hash"], m["result"]) for m in g[0]["members"]] == [(x, "ok"), (a, "ok")], g


def test_cross_client_group_failure_never_touches_the_original(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"), mode="auto")
    a, x = r["original"], r["cross_seed"]
    s.mocks.set_fault("qbittorrent", "http500", ["/api/v2/torrents/delete"])
    run = s.scan()
    s.mocks.set_fault("qbittorrent", None)
    assert remove_calls(s, "deluge") == [] and remove_calls(s, "qbittorrent") == []
    g = run["stats"]["groups"][0]
    assert [(m["hash"], m["result"]) for m in g["members"]] == [(x, "failed"), (a, "aborted")], g
    assert len([e for e in s.audit() if e["event"] == "group_aborted"]) == 1


# -------------------------------------------------------------------------------------------- D35 / D36 / D39


def test_d35_pack_cross_seed_kept_while_the_pack_is_current(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d35_pack_cross_seed_parent_current"), mode="auto")
    s.scan()
    t = s.torrents()[r["cross_seed"]]
    assert t["superseded"] is False and t["headline_reason"] == "cross_seed_parent_not_superseded", t
    assert {p["hash"] for p in t["cross_seed_parents"]} == {r["pack"], r["single_e03"]}, t["cross_seed_parents"]
    assert r["cross_seed"] not in s.candidates()
    assert r["cross_seed"] not in {h for h, _ in all_removes(s)}
    # the superseded single shares E03 with the pack's cross-seed (linked copy) -> its data is never deleted
    assert (r["single_e03"], True) not in all_removes(s), all_removes(s)


def test_d36_partial_match_kept_unmatched(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d36_pack_cross_seed_partial_match"), mode="auto")
    s.mocks.advance(days=30)
    s.scan()
    t = s.torrents()[r["cross_seed_pack"]]
    assert t["headline_reason"] == "cross_seed_unmatched" and t["superseded"] is False, t
    msg = next(x["message"] for x in t["reasons"] if x["code"] == "cross_seed_unmatched")
    assert "3 of 6" in msg, msg
    assert r["cross_seed_pack"] not in s.candidates()
    removes = all_removes(s)
    for n in (1, 2, 3):  # the singles share their files with the kept pack: data must stay
        assert (r[f"single_e{n:02d}"], True) not in removes, removes


def test_d39_parent_never_imported_or_current_keeps_both(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d39_parent_not_superseded"), mode="auto")
    s.scan()
    t = s.torrents()
    for x, why in (
        ("cross_seed_of_never_imported", "never_imported"),
        ("cross_seed_of_still_current", "still_current"),
    ):
        tx = t[r[x]]
        assert tx["headline_reason"] == "cross_seed_parent_not_superseded", tx
        msg = next(m["message"] for m in tx["reasons"] if m["code"] == "cross_seed_parent_not_superseded")
        assert why.replace("_", " ") in msg.lower() or why in msg, msg
    assert s.candidates() == {} and all_removes(s) == []


# ----------------------------------------------------------------------------------------------------- D37


def test_d37_two_cross_seeds_each_under_its_own_rule(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d37_two_cross_seeds_two_trackers"))
    a, xb, xc = r["original"], r["cross_seed_b"], r["cross_seed_c"]
    s.scan()
    c = s.candidates()
    # B meets its own rule now but waits for the group; C waits for its own rule (8 more days)
    assert c[xb]["status"] == "waiting" and "group_waiting" in codes(c[xb]), c[xb]
    assert c[xc]["status"] == "waiting" and "group_waiting" not in codes(c[xc]), c[xc]
    waits = {m["hash"]: m["waits_for"] for m in c[a]["data_group"]}
    assert waits == {xb: False, xc: True}, c[a]["data_group"]
    # no hardlinks declared: all three share the data, so nothing goes until C meets its own rule
    assert c[a]["status"] == "waiting" and "group_waiting" in codes(c[a]), c[a]
    assert group_hashes(c[a]) == {xb, xc}
    s.settings(mode="auto")
    s.scan()
    assert all_removes(s) == []
    s.mocks.advance(days=9)  # the note says 8; 6 d + 8 d lands a hair under 14 d
    run = s.scan()
    removes = all_removes(s)
    assert removes[-1] == (a, True) and set(removes) == {(xb, True), (xc, True), (a, True)}, removes
    g = run["stats"]["groups"]
    assert len(g) == 1 and [m["hash"] for m in g[0]["members"]][-1] == a, g


def test_d37_with_hardlinks_b_goes_now_c_later(stack, mocks_mod):
    s, r = start(
        stack, scenario(mocks_mod, "d37_two_cross_seeds_two_trackers"), mode="auto", cross_seeds_use_hardlinks=True
    )
    a, xb, xc = r["original"], r["cross_seed_b"], r["cross_seed_c"]
    s.scan()
    assert sorted(all_removes(s)) == sorted([(a, True), (xb, True)]), all_removes(s)
    assert s.candidates()[xc]["status"] == "waiting"
    s.mocks.advance(days=9)  # the note says 8; 6 d + 8 d lands a hair under 14 d
    s.scan()
    assert all_removes(s)[-1] == (xc, True)


# ------------------------------------------------------------------------------------------- D38 / D40 / D41


def test_d38_parent_removed_restart_then_cross_seed_removed_on_its_own_rule(stack, mocks_mod):
    s, r = start(
        stack,
        scenario(mocks_mod, "d38_parent_removed_child_waiting_stage1"),
        mode="auto",
        cross_seeds_use_hardlinks=True,
    )
    a, x = r["original"], r["cross_seed"]
    s.scan()
    assert all_removes(s) == [(a, True)]
    assert s.candidates()[x]["status"] == "waiting"
    restart(s)
    s.scan()  # parent absent now, persisted link keeps the child a candidate
    c = s.candidates()[x]
    assert c["status"] == "waiting" and c["is_cross_seed"] is True, c
    assert [(p["hash"], p["present"], p["superseded"]) for p in c["cross_seed_parents"]] == [(a, False, True)], c
    assert all_removes(s) == [(a, True)]
    s.mocks.advance(days=5)
    s.scan()
    assert all_removes(s) == [(a, True), (x, True)]
    assert s.candidates()[x]["status"] == "done"


def test_d40_regrab_of_the_same_release_keeps_the_cross_seed(stack, mocks_mod):
    s, r = start(
        stack, scenario(mocks_mod, "d40_regrab_same_release_stage1"), mode="auto", cross_seeds_use_hardlinks=True
    )
    a, x = r["original"], r["cross_seed"]
    s.scan()
    assert all_removes(s) == [(a, True)]
    # stage 2 in the running mocks: 10 days later, the user deleted B's file, Radarr re-grabbed A's release
    stage2 = scenario(mocks_mod, "d40_regrab_same_release_stage2").rebased(s.mocks.world.anchor)
    s.mocks.set_world(stage2)
    s.scan()
    t = s.torrents()[x]
    assert t["headline_reason"] == "cross_seed_parent_not_superseded", t
    assert "same size" in " ".join(m["message"] for m in t["reasons"]), t["reasons"]
    assert s.candidates()[x]["status"] not in ACTIVE
    assert all_removes(s) == [(a, True)]


def test_d41_parent_removed_by_hand_then_upgraded_becomes_a_candidate(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d41_parent_removed_by_hand_then_upgraded_stage1"))
    a, x = r["original"], r["cross_seed"]
    s.scan()
    assert s.torrents()[x]["headline_reason"] == "cross_seed_parent_not_superseded"
    stage2 = scenario(mocks_mod, "d41_parent_removed_by_hand_then_upgraded_stage2").rebased(s.mocks.world.anchor)
    s.mocks.set_world(stage2)
    s.scan()
    # rc.5: the parent left the list just now and has the same data, so deleting waits a day (SPEC 6.4c)
    c = s.candidates()[x]
    assert c["status"] == "waiting" and "vanished_sharer" in codes(c), c
    shift_back(s, "vanished_torrent", "vanished_at", timedelta(hours=25))
    s.scan()
    c = s.candidates()[x]
    assert c["status"] == "eligible", c
    assert [(p["hash"], p["present"], p["superseded"]) for p in c["cross_seed_parents"]] == [(a, False, True)]
    assert_no_writes(s)


# --------------------------------------------------------------------------------------- X4 file lists


def test_file_lists_incomplete_blocks_cross_seed_candidates(stack, mocks_mod):
    """X4 / D42: one list per run (budget 1 x 1): while any list is unknown the cross-seed is never judged."""
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    s, r = start(stack, w, file_fetch_batch_size=1, file_fetch_max_batches=1, file_fetch_pause_ms=0)
    a, x = r["original"], r["cross_seed"]
    for _ in range(2):  # 1 of 3, then 2 of 3 lists indexed
        s.scan()
        assert s.api.get("/dashboard")["file_indexing"] != []
        t = s.torrents()[x]
        assert t["headline_reason"] == "file_lists_incomplete" and t["superseded"] is False, t
        assert x not in s.candidates()
        assert s.candidates()[a]["delete_data"] is False  # protective while the copy's files are unknown
    assert_no_writes(s)
    s.scan()  # all lists known
    assert s.api.get("/dashboard")["file_indexing"] == []
    assert s.torrents()[x]["headline_reason"] == "superseded_cross_seed"
    assert s.candidates()[x]["status"] == "eligible"
    assert_no_writes(s)


def test_failed_file_list_fetch_is_partial_and_acts_on_nothing(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"), mode="auto")
    s.mocks.set_fault("deluge", "http500", ["core.get_torrents_status"], after=1)  # listing OK, file lists fail
    run = s.scan(expect_status="partial")
    s.mocks.set_fault("deluge", None)
    assert any("file list" in f["error"] for f in run["failures"]), run["failures"]
    assert r["cross_seed"] not in s.candidates()
    assert_no_writes(s)


# --------------------------------------------------------------------------------- X10 / X11 groups


def test_group_abort_when_the_first_member_fails(stack, mocks_mod):
    w = scenario(mocks_mod, "d37_two_cross_seeds_two_trackers")
    s, r = start(stack, w)
    a, xb, xc = r["original"], r["cross_seed_b"], r["cross_seed_c"]
    s.mocks.advance(days=9)  # the note says 8; 6 d + 8 d lands a hair under 14 d
    s.settings(mode="auto")
    s.mocks.set_fault("deluge", "http500", ["core.remove_torrent"])
    run = s.scan(expect_status={"succeeded", "partial", "failed"})
    s.mocks.set_fault("deluge", None)
    assert all_removes(s) == []  # the failing call is not recorded as a removal; nothing else ran
    assert run["stats"]["groups_aborted"] == 1, run["stats"]
    aborted = [e for e in s.audit() if e["event"] == "group_aborted"]
    assert len(aborted) == 1 and aborted[0]["result"] == "aborted", aborted
    members = aborted[0]["details"]["members"]
    assert len(members) == 3, members
    acts = {e["hash"]: e["result"] for e in s.audit() if e["event"] == "action" and not e["dry_run"]}
    first = run["stats"]["groups"][0]["members"][0]["hash"]
    assert first in (xb, xc) and acts == {first: "failed", **{h: "aborted" for h in {a, xb, xc} - {first}}}, acts
    assert aborted[0]["hash"] == first and aborted[0]["details"]["cause"]["hash"] == first
    assert {e["group"] for e in s.audit() if e["event"] in ("action", "group_aborted")} == {
        aborted[0]["details"]["group"]
    }
    assert s.torrents().keys() >= {a, xb, xc}  # all still present
    # next run with the fault gone removes the whole group
    s.scan()
    assert all_removes(s)[-1] == (a, True) and len(all_removes(s)) == 3


def test_group_abort_mid_group_leaves_the_original(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d37_two_cross_seeds_two_trackers"))
    a = r["original"]
    s.mocks.advance(days=9)  # the note says 8; 6 d + 8 d lands a hair under 14 d
    s.settings(mode="auto")
    s.mocks.set_fault("deluge", "http500", ["core.remove_torrent"], after=1)  # first member OK, second fails
    run = s.scan(expect_status={"succeeded", "partial", "failed"})
    s.mocks.set_fault("deluge", None)
    xb, xc = r["cross_seed_b"], r["cross_seed_c"]
    assert all_removes(s) == [(xb, True)]  # B went; C's removal failed; the original was not attempted
    assert a in s.torrents() and xc in s.torrents()
    assert run["stats"]["groups_aborted"] == 1
    g = run["stats"]["groups"][0]
    assert [(m["hash"], m["result"]) for m in g["members"]] == [(xb, "ok"), (xc, "failed"), (a, "aborted")], g
    aborted = [e for e in s.audit() if e["event"] == "group_aborted"]
    assert len(aborted) == 1 and aborted[0]["hash"] == xc and aborted[0]["details"]["cause"]["hash"] == xc, aborted
    c = s.candidates()
    assert c[xb]["status"] == "done" and c[xc]["status"] == "failed" and c[a]["status"] == "eligible", c
    s.scan()  # the rest of the group goes next run
    assert all_removes(s) == [(xb, True), (xc, True), (a, True)]


def test_cap_smaller_than_the_group_defers_the_group(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d37_two_cross_seeds_two_trackers"), max_actions_per_run=2)
    s.mocks.advance(days=9)  # the note says 8; 6 d + 8 d lands a hair under 14 d
    s.settings(mode="auto")
    s.scan()
    assert all_removes(s) == []
    c = s.candidates()[r["original"]]
    msg = " ".join(x["message"] for x in c["reasons"])
    assert "cap_reached" in codes(c) and "3" in msg, c["reasons"]
    s.settings(max_actions_per_run=3)
    s.scan()
    assert len(all_removes(s)) == 3


def test_manual_mode_group_needs_every_member_approved(stack, mocks_mod):
    """D46: only the parent approved -> nothing runs; approve the cross-seed too -> both removed together."""
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"), mode="manual")
    a, x = r["original"], r["cross_seed"]
    s.scan()
    c = s.candidates()
    assert c[a]["status"] == c[x]["status"] == "pending_approval", (c[a], c[x])
    s.wait_apply(s.api.post(f"/candidates/{c[a]['id']}/approve")["apply_run_id"])
    assert all_removes(s) == []
    c = s.candidates()
    assert c[a]["status"] == "approved" and "group_incomplete" in codes(c[a]), c[a]
    assert "not_approved" in codes(c[x]), c[x]
    s.wait_apply(s.api.post(f"/candidates/{c[x]['id']}/approve")["apply_run_id"])
    assert all_removes(s) == [(x, True), (a, True)]


def test_report_mode_and_dry_run_plan_groups_but_call_nothing(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d37_two_cross_seeds_two_trackers"))
    s.mocks.advance(days=9)  # the note says 8; 6 d + 8 d lands a hair under 14 d
    s.scan()
    assert_no_writes(s)
    s.settings(mode="auto")
    run = s.scan(dry_run=True)
    assert_no_writes(s)
    assert [g["result"] for g in run["stats"]["groups"]] == ["dry_run"]
    assert len(run["stats"]["groups"][0]["members"]) == 3


# ------------------------------------------------------------------------------------------ break-hunting
# Every case asks one question: can data be deleted while a torrent that needs it remains, or can a cross-seed be
# removed while the library (arr / Plex) still uses its content?


def never_deletes_data_of(s: Stack, *hashes: str) -> None:
    removes = all_removes(s)
    for h in hashes:
        assert (h, True) not in removes, (h, removes)


def d34_variant(mocks_mod: Any, mutate: Any) -> Any:
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    mutate(w, w.roles["original"], w.roles["cross_seed"])
    return w


def test_same_size_different_name_is_not_a_cross_seed(stack, mocks_mod):
    def mut(w: Any, a: str, x: str) -> None:
        t = w.torrent("deluge", x)
        t.name = t.files[0].path = "Amber.Coast.2019.1080p.WEB-DL.DDP5.1.H.264-OTHER.mkv"

    s, r = start(stack, d34_variant(mocks_mod, mut), mode="auto")
    s.mocks.advance(days=30)
    s.scan()
    x = r["cross_seed"]
    assert s.torrents()[x]["headline_reason"] == "not_grabbed_by_arr" and x not in s.candidates()
    assert x not in {h for h, _ in all_removes(s)}


def test_same_name_different_size_is_not_a_cross_seed(stack, mocks_mod):
    def mut(w: Any, a: str, x: str) -> None:
        w.torrent("deluge", x).files[0].size += 1

    s, r = start(stack, d34_variant(mocks_mod, mut), mode="auto")
    s.mocks.advance(days=30)
    s.scan()
    x = r["cross_seed"]
    assert s.torrents()[x]["headline_reason"] == "not_grabbed_by_arr" and x not in s.candidates()
    assert x not in {h for h, _ in all_removes(s)}


def test_extra_sample_file_keeps_the_cross_seed_and_the_original_data(stack, mocks_mod):
    w = scenario(mocks_mod, "d37_two_cross_seeds_two_trackers")
    a = w.roles["original"]
    x = w.add_cross_seed(
        "deluge",
        a,
        tracker_host="tracker-d.example.org",
        save_path="/downloads/cross-seed/linkdir/TrackerD",
        extra_files=[("Sample/sample.mkv", 52_428_800)],
        ratio=2.0,
    )
    w.roles["cross_seed_d"] = x
    s, r = start(stack, w, mode="auto")
    s.mocks.advance(days=9)
    s.scan()
    t = s.torrents()[x]
    assert t["headline_reason"] == "cross_seed_unmatched", t
    assert x not in s.candidates()
    never_deletes_data_of(s, a)  # D still uses A's files
    assert x not in {h for h, _ in all_removes(s)}


def test_tiny_zero_byte_and_nfo_files_are_ignored(stack, mocks_mod):
    w = scenario(mocks_mod, "d37_two_cross_seeds_two_trackers")
    a = w.roles["original"]
    x = w.add_cross_seed(
        "deluge",
        a,
        tracker_host="tracker-d.example.org",
        save_path="/downloads/cross-seed/linkdir/TrackerD",
        extra_files=[("empty.txt", 0), ("tracker-d.nfo", 4096), ("Proof/proof.jpg", 900_000)],
        ratio=2.0,
    )
    s, r = start(stack, w)
    s.mocks.advance(days=9)
    s.scan()
    assert s.torrents()[x]["headline_reason"] == "superseded_cross_seed"
    assert s.candidates()[x]["status"] == "eligible"


@pytest.mark.parametrize("state", ["downloading", "paused_incomplete"])
def test_incomplete_cross_seed_is_kept_and_holds_the_data(stack, mocks_mod, state):
    def mut(w: Any, a: str, x: str) -> None:
        t = w.torrent("deluge", x)
        t.state, t.progress = ("downloading" if state == "downloading" else "paused"), 0.6

    s, r = start(stack, d34_variant(mocks_mod, mut), mode="auto")
    s.scan()
    a, x = r["original"], r["cross_seed"]
    assert x not in s.candidates()
    assert s.torrents()[x]["headline_reason"] == "not_complete", s.torrents()[x]
    never_deletes_data_of(s, a)
    assert x not in {h for h, _ in all_removes(s)}


def test_paused_complete_cross_seed(stack, mocks_mod):
    def mut(w: Any, a: str, x: str) -> None:
        w.torrent("deluge", x).state = "paused"

    s, r = start(stack, d34_variant(mocks_mod, mut), mode="auto")
    s.scan()
    a, x = r["original"], r["cross_seed"]
    removes = all_removes(s)
    # either both go together with data (cross-seed first) or the original keeps its data
    assert removes in ([(x, True), (a, True)], [(a, False)], []), removes


def test_cross_seed_excluded_by_label_keeps_the_data(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"))
    a, x = r["original"], r["cross_seed"]
    s.api.post("/exclusions", {"kind": "label", "value": "cross-seed"}, expect=201)
    s.settings(mode="auto")
    s.scan()
    assert s.candidates().get(x, {}).get("status") in (None, "kept"), s.candidates().get(x)
    assert all_removes(s) == [(a, False)], all_removes(s)  # 6.4: the original goes, its data stays


def test_cross_seed_excluded_by_hash_keeps_the_data(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"))
    a, x = r["original"], r["cross_seed"]
    s.scan()
    s.api.post(f"/candidates/{s.candidates()[x]['id']}/exclude")
    s.settings(mode="auto")
    s.scan()
    assert all_removes(s) == [(a, False)], all_removes(s)


def test_source_failure_mid_run_acts_on_nothing(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"), mode="auto")
    s.mocks.set_fault("qbittorrent", "http500", ["/api/v2/"])  # the copy's client is down for the whole run
    run = s.scan(expect_status="partial")
    s.mocks.set_fault("qbittorrent", None)
    assert run["failures"], run
    assert_no_writes(s)
    s.mocks.set_fault("radarr", "http500", ["/api/v3/history"])
    s.scan(expect_status="partial")
    s.mocks.set_fault("radarr", None)
    assert_no_writes(s)


def test_client_disabled_between_runs(stack, mocks_mod):
    """Cross-client pair seen in run 1; the cross-seed's client is disabled before run 2. Its torrents are unread, but
    the last listing still counts (SPEC 6.4b): the original is removed WITHOUT data, reason unread_client_data_kept.
    (2.0.0-rc.2 before the fix deleted the data here.)"""
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"))
    a, x = r["original"], r["cross_seed"]
    s.scan()
    s.api.patch(f"/download-clients/{s.ids['qbittorrent']}", {"enabled": False})
    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s, "qbittorrent") == []
    assert remove_calls(s, "deluge") == [(a, False)], remove_calls(s, "deluge")
    c = s.candidates()[a]
    assert "unread_client_data_kept" in codes(c), c["reasons"]
    assert c["delete_data"] is False and c["reclaimable_bytes"] == 0, c
    assert x in {u["hash"] for u in c["shares_data_with_unread_clients"]}, c["shares_data_with_unread_clients"]


def test_parent_re_added_by_hand(stack, mocks_mod):
    s, r = start(
        stack,
        scenario(mocks_mod, "d38_parent_removed_child_waiting_stage1"),
        mode="auto",
        cross_seeds_use_hardlinks=True,
    )
    a, x = r["original"], r["cross_seed"]
    saved = s.mocks.world.torrent("deluge", a).model_copy(deep=True)
    s.scan()
    assert all_removes(s) == [(a, True)]
    with s.mocks.hub.lock:  # the user re-adds A (same hash) by hand
        s.mocks.hub.world.clients["deluge"].torrents.append(saved)
    s.scan()
    assert all_removes(s) == [(a, True)]  # a done candidate is terminal: the re-added original is not removed again
    assert s.candidates()[x]["status"] == "waiting"
    s.mocks.advance(days=5)
    s.scan()
    # hardlinks declared: the cross-seed's link files are its own, removing them leaves the re-added original intact
    assert all_removes(s) == [(a, True), (x, True)]
    assert a in s.torrents()


def test_plex_still_listing_the_cross_seed_file_keeps_it(stack, mocks_mod):
    """D44: Plex lists a file with the cross-seed's name + size (e.g. a library pointed at the link folder)."""
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    x = w.roles["cross_seed"]
    t = w.torrent("deluge", x)
    w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
    w.plex_add_movie("Amber Coast", 2019, [(f"/data/cross-seed/TrackerB/{t.files[0].path}", t.files[0].size)])
    s, r = start(stack, w, mode="auto")
    s.scan()
    tx = s.torrents()[x]
    # same name + size as the original's file, so the original is kept by Plex too and blocks the proof first
    assert tx["headline_reason"] in {"still_in_media_server", "cross_seed_parent_not_superseded"}, tx
    assert tx["superseded"] is False
    assert s.torrents()[r["original"]]["headline_reason"] == "still_in_media_server"
    assert x not in s.candidates()
    never_deletes_data_of(s, r["original"])
    assert x not in {h for h, _ in all_removes(s)}


def test_plex_unavailable_freezes_cross_seed_groups(stack, mocks_mod):
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
    s, r = start(stack, w, mode="auto")
    s.mocks.set_fault("plex", "http500")
    s.scan(expect_status="partial")
    s.mocks.set_fault("plex", None)
    assert_no_writes(s)


# ------------------------------------------------- bad file lists (D2: unknown sizes, unusable lists, SPEC 4.4 step 8)


def break_files(s: Stack, client: str, h: str, fault: str | None, index: int = 0) -> None:
    r = s.mocks.control(client, "POST", "/break_files", json={"hash": h, "fault": fault, "index": index})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("bad", ["negative_size", "missing_name"])
def test_one_odd_file_list_holds_only_that_torrent(stack, mocks_mod, bad, clean):
    """The cross-seed of D34 reports one bad file entry (mock switch). The scan still succeeds, every other torrent is
    handled, and the copy whose files are unknown still protects the original's data. (Before the fix every scan was
    partial with zero actions.)"""
    s, r = start(stack, scenario(mocks_mod, "d34_single_file_cross_seed"), mode="auto", clean_cross_seeds=clean)
    a, x = r["original"], r["cross_seed"]
    break_files(s, "deluge", x, bad)
    for _ in range(2):
        run = s.scan()  # "succeeded": a partial run fails here
        assert run["failures"] == [], run["failures"]
    assert all_removes(s) == [(a, False)], all_removes(s)  # the original went, its data stayed for the copy
    tx = s.torrents()[x]
    assert x not in s.candidates()
    if bad == "missing_name":
        assert tx["file_list_problem"] and "without a name" in tx["file_list_problem"], tx
    if clean:
        assert tx["headline_reason"] == "cross_seed_unmatched", tx


FAULTS = ["missing_size", "negative_size", "text_size", "missing_name", "not_a_list"]


def pair_in(world_cls: Any, client: str) -> tuple[Any, str, str]:
    """A superseded original A (two files: movie + nfo) and its cross-seed X in a link folder of the same client."""
    w = world_cls()
    now = w.anchor
    m = w.add_movie("Quartz Bay", 2020)
    a = w.add_torrent(
        client,
        "Quartz.Bay.2020.1080p.WEB-DL-GRPA",
        files=[("Quartz.Bay.2020.1080p.WEB-DL-GRPA.mkv", 5_432_109_876), ("Quartz.Bay.nfo", 4_096)],
        added_at=now - 40 * 86400 * _S,
        ratio=2.0,
    )
    w.grab("radarr", a, m, at=now - 40 * 86400 * _S)
    w.import_("radarr", a, m, at=now - 40 * 86400 * _S + 3600 * _S)
    b = w.add_torrent(client, "Quartz.Bay.2020.2160p-GRPB", added_at=now - 20 * 86400 * _S, ratio=0.1)
    w.grab("radarr", b, m, at=now - 20 * 86400 * _S)
    w.import_("radarr", b, m, at=now - 20 * 86400 * _S + 3600 * _S)
    x = w.add_cross_seed(client, a, save_path="/downloads/cross-seed/linkdir/TrackerB", ratio=2.0)
    return w, a, x


from datetime import timedelta as _td  # noqa: E402

_S = _td(seconds=1)


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("role", ["original", "cross_seed"])
@pytest.mark.parametrize("client", ["deluge", "qbittorrent", "transmission"])
def test_bad_file_list_is_held_and_clears(stack, new_world, client, role, fault):
    """D2 end to end, every fault type, per client, on either side of a cross-seed pair (hardlinks not declared):
    the scan succeeds, the faulty torrent is never a proven cross-seed or a proving parent, no data is deleted that it
    may share, the problem is visible, and everything is normal again once the client reports the list properly."""
    w, a, x = pair_in(new_world, client)
    s: Stack = stack(w)
    rule = s.default_rule()
    s.api.patch(f"/rules/{rule['id']}", {"min_seed_time_hours": 1, "min_ratio": None, "seed_requirement": "any"})
    s.settings(clean_cross_seeds=True, file_fetch_pause_ms=0)
    bad = a if role == "original" else x
    break_files(s, client, bad, fault)
    run = s.scan()
    assert run["failures"] == [], run["failures"]
    t, c = s.torrents(), s.candidates()
    assert x not in c or c[x]["status"] not in ACTIVE, c.get(x)  # never a proven cross-seed
    assert t[x]["headline_reason"] != "superseded_cross_seed", t[x]
    assert c[a]["delete_data"] is False, c[a]  # A's data may be X's
    if fault.endswith("_size"):
        assert t[bad]["file_sizes_unknown"] == 1, t[bad]  # shown on the torrent
    if fault in ("missing_name", "not_a_list"):
        assert t[bad]["file_list_problem"], t[bad]
        if role == "original":
            assert "file_list_unusable" in codes(c[a]), c[a]["reasons"]
    break_files(s, client, bad, None)  # the client reports the list properly again
    s.scan()
    t, c = s.torrents(), s.candidates()
    assert t[bad]["file_list_problem"] is None, t[bad]
    assert t[bad]["file_sizes_unknown"] == 0, t[bad]  # D2b: refetched every scan until the sizes are known
    assert t[x]["headline_reason"] == "superseded_cross_seed", t[x]
    assert c[a]["delete_data"] is True and c[x]["delete_data"] is True, (c[a], c[x])  # whole group again
    assert_no_writes(s)


@pytest.mark.parametrize("fault", FAULTS)
def test_bad_file_list_in_auto_mode_never_deletes_shared_data(stack, new_world, fault):
    w, a, x = pair_in(new_world, "deluge")
    s: Stack = stack(w)
    rule = s.default_rule()
    s.api.patch(f"/rules/{rule['id']}", {"min_seed_time_hours": 1, "min_ratio": None, "seed_requirement": "any"})
    s.settings(clean_cross_seeds=True, file_fetch_pause_ms=0, mode="auto")
    break_files(s, "deluge", x, fault)
    s.scan()
    s.scan()
    assert all_removes(s) == [(a, False)], all_removes(s)


# ------------------------------------------------------------------------- unread clients (D3, SPEC 6.4b)


def test_removed_client_protects_for_30_days(stack, mocks_mod):
    """The cross-seed's client is deleted: its last listing protects the original's data for 30 days."""
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"))
    a, x = r["original"], r["cross_seed"]
    s.scan()
    s.api.request("DELETE", f"/download-clients/{s.ids['qbittorrent']}", expect={200, 204})
    s.scan()
    c = s.candidates()[a]
    assert c["delete_data"] is False and "unread_client_data_kept" in codes(c), c
    u = c["shares_data_with_unread_clients"]
    assert [m["hash"] for m in u] == [x], u
    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s, "deluge") == [(a, False)]


def test_removed_client_older_than_30_days_no_longer_protects(stack, mocks_mod, backend):
    """After 30 days the removed client's torrents are forgotten (retired); the original then follows 6.4 alone."""
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"))
    a = r["original"]
    s.scan()
    s.api.request("DELETE", f"/download-clients/{s.ids['qbittorrent']}", expect={200, 204})
    s.scan()
    assert s.candidates()[a]["delete_data"] is False
    # age the retired rows by 31 days directly in the database (the app has no clock control)
    import sqlite3

    db = sqlite3.connect(backend.config_dir / "arrjanitor.db")
    tables = [t for (t,) in db.execute("select name from sqlite_master where type='table'")]
    assert "retired_torrent" in tables, tables
    cols = [c[1] for c in db.execute("pragma table_info(retired_torrent)")]
    tcol = next(c for c in ("retired_at", "removed_at", "last_seen_at") if c in cols)
    db.execute(f"update retired_torrent set {tcol} = datetime({tcol}, '-31 days')")  # noqa: S608 - test-only column name
    db.commit()
    db.close()
    s.scan()
    c = s.candidates()[a]
    assert "unread_client_data_kept" not in codes(c), c["reasons"]
    assert c["shares_data_with_unread_clients"] == []


def test_re_enabled_client_is_read_again(stack, mocks_mod):
    s, r = start(stack, scenario(mocks_mod, "d34_cross_client"))
    a, x = r["original"], r["cross_seed"]
    s.scan()
    cid = s.ids["qbittorrent"]
    s.api.patch(f"/download-clients/{cid}", {"enabled": False})
    s.scan()
    assert "unread_client_data_kept" in codes(s.candidates()[a])
    s.api.patch(f"/download-clients/{cid}", {"enabled": True})
    s.scan()
    c = s.candidates()
    assert "unread_client_data_kept" not in codes(c[a]) and c[a]["shares_data_with_unread_clients"] == []
    assert c[x]["is_cross_seed"] is True and group_hashes(c[a]) == {x}  # the group is back
    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s, "qbittorrent") == [(x, False)] and remove_calls(s, "deluge") == [(a, True)]


def test_single_live_client_plus_a_disabled_one(stack, new_world):
    """Only Deluge is read; the disabled qBittorrent last listed the same data under another mount: keep data."""
    from . import scenarios

    b = scenarios.two_clients_same_data(new_world)
    s: Stack = stack(b.world)
    s.scan()
    s.api.patch(f"/download-clients/{s.ids['qbittorrent']}", {"enabled": False})
    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s, "deluge") == [(b.h["dune_old"], False)], remove_calls(s, "deluge")
    assert "unread_client_data_kept" in codes(s.candidates()[b.h["dune_old"]])


def test_group_member_matching_an_unread_torrent_keeps_all_data(stack, mocks_mod):
    """D34 group (Deluge) plus a third copy in qBittorrent, which is then disabled: no member deletes data."""
    w = scenario(mocks_mod, "d34_single_file_cross_seed")
    a = w.roles["original"]
    q = w.add_cross_seed(
        "qbittorrent", a, source_client="deluge", save_path="/data/torrents/cross-seed/linkdir/TrackerC"
    )
    s, r = start(stack, w)
    x = r["cross_seed"]
    s.scan()
    s.api.patch(f"/download-clients/{s.ids['qbittorrent']}", {"enabled": False})
    s.settings(mode="auto")
    s.scan()
    removes = remove_calls(s, "deluge")
    assert all(d is False for _, d in removes), removes
    assert remove_calls(s, "qbittorrent") == []
    assert {h for h, _ in removes} <= {a, x}
    assert q not in {h for h, _ in removes}
