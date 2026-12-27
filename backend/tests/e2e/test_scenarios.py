"""E2E: starred SPEC 5.3 cases through the real backend process and localhost mocks, API only.

Every test asserts both what the API reports and which write calls the mocks received. Report mode and dry
runs must produce zero writes.
"""

from __future__ import annotations

import httpx
import pytest

from . import scenarios
from .harness import Stack, remove_calls

ACTIVE = {"eligible", "pending_approval", "approved", "waiting"}


def assert_no_writes(s: Stack) -> None:
    assert s.writes() == {}, f"unexpected write calls: {s.writes()}"


# ------------------------------------------------------------------------------- report mode (default)


def test_d1_movie_upgrade_reported_without_writes(stack, new_world):
    b = scenarios.d1(new_world)
    s: Stack = stack(b.world)
    assert s.api.get("/settings")["mode"] == "report"

    run = s.scan()
    assert run["mode"] == "report" and run["dry_run"] is False
    t = s.torrents()
    old, new = t[b.h["dune_old"]], t[b.h["dune_new"]]
    assert old["superseded"] is True and old["headline_reason"] == "superseded"
    assert new["superseded"] is False and new["headline_reason"] == "still_current"
    c = s.candidates()
    assert set(c) == {b.h["dune_old"]}
    assert c[b.h["dune_old"]]["status"] == "eligible"
    assert c[b.h["dune_old"]]["reclaimable_bytes"] == old["size_bytes"]
    assert run["stats"]["superseded"] == 1 and run["stats"]["actions_ok"] == 0
    assert_no_writes(s)


def test_d2_season_pack_kept_while_one_episode_uses_it(stack, new_world):
    b = scenarios.d2(new_world)
    s = stack(b.world)
    s.scan()
    t = s.torrents()
    assert t[b.h["pack"]]["superseded"] is False
    assert t[b.h["pack"]]["headline_reason"] == "still_current"
    assert b.h["pack"] not in s.candidates()
    assert all(t[b.h[f"single{n}"]]["headline_reason"] == "still_current" for n in range(1, 10))
    assert_no_writes(s)


def test_d4_replacement_not_imported_keeps_old(stack, new_world):
    b = scenarios.d4(new_world)
    s = stack(b.world)
    s.scan()
    t = s.torrents()
    for key in ("failed", "queued", "blocked"):
        assert t[b.h[f"{key}_old"]]["superseded"] is False, key
        assert t[b.h[f"{key}_old"]]["headline_reason"] == "still_current", key
        assert t[b.h[f"{key}_new"]]["superseded"] is False, key
    assert t[b.h["queued_new"]]["headline_reason"] in {"not_complete", "in_arr_queue"}
    assert t[b.h["failed_new"]]["headline_reason"] == "never_imported"
    assert t[b.h["blocked_new"]]["headline_reason"] == "never_imported"
    assert s.candidates() == {}
    assert_no_writes(s)


def test_d12_cross_seed_never_candidate_and_data_kept(stack, new_world):
    b = scenarios.d12(new_world)
    s = stack(b.world)
    s.scan()
    t = s.torrents()
    assert t[b.h["xseed"]]["headline_reason"] == "not_grabbed_by_arr"
    assert t[b.h["xseed"]]["superseded"] is False
    c = s.candidates()
    assert set(c) == {b.h["dune_old"]}
    cand = c[b.h["dune_old"]]
    assert cand["status"] == "eligible"
    assert cand["reclaimable_bytes"] == 0  # data shared with the cross-seed stays on disk
    assert cand.get("delete_data") in (False, None)
    assert_no_writes(s)


# ----------------------------------------------------------------------------------------- dry run


@pytest.mark.parametrize("mode", ["report", "manual", "auto"])
def test_dry_run_never_writes_in_any_mode(stack, new_world, mode):
    b = scenarios.d12(new_world)
    s = stack(b.world)
    s.settings(mode=mode)
    run = s.scan(dry_run=True)
    assert run["dry_run"] is True
    assert run["stats"]["actions_ok"] == 0
    assert run["stats"]["actions_dry_run"] >= 1
    actions = [a for a in s.audit(include_dry_run=True, run_id=run["id"]) if a["event"] == "action"]
    assert actions and all(a["dry_run"] is True and a["result"] == "dry_run" for a in actions)
    assert_no_writes(s)
    # the torrent is still there
    assert b.h["dune_old"] in s.torrents()


# ------------------------------------------------------------------------------- manual approval


def test_manual_approve_removes_with_data(stack, new_world):
    b = scenarios.d1(new_world)
    s = stack(b.world)
    s.settings(mode="manual")
    s.scan()
    cand = s.candidates()[b.h["dune_old"]]
    assert cand["status"] == "pending_approval"
    assert_no_writes(s)  # nothing happens before approval

    out = s.api.post(f"/candidates/{cand['id']}/approve")
    run = s.wait_apply(out["apply_run_id"])
    assert run["status"] == "succeeded", run
    assert remove_calls(s) == [(b.h["dune_old"], True)]
    assert set(s.writes()) == {"deluge"}
    assert s.candidates()[b.h["dune_old"]]["status"] == "done"
    acts = [a for a in s.audit(hash=b.h["dune_old"]) if a["event"] == "action" and not a["dry_run"]]
    assert [a["result"] for a in acts] == ["ok"]
    # the replacement is untouched; the removed torrent is gone from the client
    s.scan()
    t = s.torrents()
    assert b.h["dune_old"] not in t and b.h["dune_new"] in t
    assert remove_calls(s) == [(b.h["dune_old"], True)]  # no second removal


def test_manual_approve_cross_seed_removes_torrent_only(stack, new_world):
    b = scenarios.d12(new_world)
    s = stack(b.world)
    s.settings(mode="manual", cross_seed_policy="remove_torrent_only")
    s.scan()
    cand = s.candidates()[b.h["dune_old"]]
    run = s.wait_apply(s.api.post(f"/candidates/{cand['id']}/approve")["apply_run_id"])
    assert run["status"] == "succeeded", run
    assert remove_calls(s) == [(b.h["dune_old"], False)]  # never delete data the cross-seed uses
    s.scan()
    assert b.h["xseed"] in s.torrents()


def test_skip_and_cross_seed_skip_policy_write_nothing(stack, new_world):
    b = scenarios.d12(new_world)
    s = stack(b.world)
    s.settings(mode="auto", cross_seed_policy="skip")
    s.scan()
    assert s.candidates()[b.h["dune_old"]]["status"] == "kept"
    assert_no_writes(s)


# ---------------------------------------------------------------------------------------- auto mode


def test_auto_mode_respects_cap(stack, new_world):
    b = scenarios.two_upgrades(new_world)
    s = stack(b.world)
    s.settings(mode="auto", max_actions_per_run=1)
    run = s.scan()
    assert run["stats"]["actions_ok"] == 1
    # ordered by superseded_at: Dune was replaced first
    assert remove_calls(s) == [(b.h["dune_old"], True)]
    assert s.candidates()[b.h["heat_old"]]["status"] == "eligible"


def test_source_failure_blocks_all_actions(stack, new_world):
    b = scenarios.d1(new_world)
    s = stack(b.world)
    s.settings(mode="auto")
    r = httpx.put(f"{s.mocks.url('radarr')}/__mock__/faults", json={"mode": "auth", "paths": []}, timeout=5)
    assert r.status_code < 300, r.text
    run = s.scan(expect_status="partial")
    assert run["failures"], run
    assert_no_writes(s)


# --------------------------------------------------------------------------------------- secrets


def test_secrets_never_leave_the_backend(stack, new_world, mocks_mod):
    b = scenarios.d12(new_world)
    s = stack(b.world)
    s.settings(mode="manual")
    s.scan()
    secrets = {i.api_key for i in s.world.instances.values()} | {c.password for c in s.world.clients.values()}
    secrets |= {s.api.api_key}
    fragments = mocks_mod.world.fake_passkey_fragments(s.world) if hasattr(mocks_mod, "world") else set()
    fragments = {f for f in fragments if "." not in f}  # tracker host names are allowed; passkeys are not
    assert fragments, "scenario has no passkeys to look for"
    bodies = [
        s.api.http.get(p, headers={"X-Api-Key": s.api.api_key}).text
        for p in (
            "/instances",
            "/download-clients",
            "/settings",
            "/torrents",
            "/candidates",
            "/audit?include_dry_run=true",
            "/dashboard",
            "/runs",
        )
    ]
    log = s.backend.log_text()
    for secret in secrets | fragments:
        assert secret and secret not in log, "secret in backend log"
        for body in bodies:
            assert secret not in body, "secret in API response"


# ------------------------------------------------------------------------------ F3: cross-seed in another client


def test_cross_seed_in_other_client_under_other_mount_keeps_data(stack, new_world):
    b = scenarios.two_clients_same_data(new_world)
    s = stack(b.world)
    s.settings(mode="manual")
    s.scan()
    t = s.torrents()
    assert t[b.h["qbit_xseed"]]["headline_reason"] == "not_grabbed_by_arr"
    assert t[b.h["qbit_xseed"]]["content_path"] != t[b.h["dune_old"]]["content_path"]  # paths differ
    cand = s.candidates()[b.h["dune_old"]]
    assert cand["delete_data"] is False and cand["reclaimable_bytes"] == 0, cand
    assert [x["hash"] for x in cand["shares_data_with_other_clients"]] == [b.h["qbit_xseed"]]
    run = s.wait_apply(s.api.post(f"/candidates/{cand['id']}/approve")["apply_run_id"])
    assert run["status"] == "succeeded", run
    assert remove_calls(s, "deluge") == [(b.h["dune_old"], False)]
    assert s.writes().keys() == {"deluge"}  # nothing touched in qBittorrent
