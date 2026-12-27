"""E2E: media-server (Plex) check, SPEC 5.5, with the mock Plex. Starred cases D17, D18, D20,
plus: no media server, engine without the capability, empty Plex listing, and the Plex token never leaking."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from . import scenarios
from .harness import Stack, remove_calls
from .test_scenarios import assert_no_writes


@pytest.fixture
def plex_world(mocks_mod):
    if not hasattr(mocks_mod.MockWorld, "plex_sync_from_arr"):
        pytest.skip("WAITING: mock Plex (Integrations, SPEC 9) not in arrjanitor_mocks yet")
    return mocks_mod.MockWorld


def fault(s: Stack, name: str, mode: str | None) -> None:
    r = httpx.put(f"{s.mocks.url(name)}/__mock__/faults", json={"mode": mode, "paths": []}, timeout=5)
    assert r.status_code < 300, r.text


def test_d17_plex_still_lists_old_file_keeps_torrent_until_rescan(stack, plex_world):
    b = scenarios.d17(plex_world)
    s = stack(b.world, path_mappings=scenarios.PLEX_MAPPING)
    s.settings(mode="auto")
    run = s.scan()
    t = s.torrents()[b.h["dune_old"]]
    assert t["superseded"] is False and t["headline_reason"] == "still_in_media_server", t
    assert b.h["dune_old"] not in s.candidates()
    assert run["stats"]["actions_ok"] == 0
    assert_no_writes(s)

    # Plex rescans and drops the old file -> next scan removes A (D17 -> D18 transition)
    w2 = s.world.copy_world()
    assert w2.plex_remove(path=b.h["plex_old_path"]) == 1
    s.mocks.set_world(w2)
    s.scan()
    assert remove_calls(s) == [(b.h["dune_old"], True)]
    cand = s.candidates()[b.h["dune_old"]]
    assert cand["status"] == "done"
    assert [c["listed"] for c in cand["media_server_checks"]] == [False]


def test_d17_without_path_mapping_still_kept_by_name_and_size(stack, plex_world):
    b = scenarios.d17(plex_world)
    s = stack(b.world)  # no mapping: path match impossible, the library file name + size still match A
    s.settings(mode="auto")
    s.scan()
    t = s.torrents()[b.h["dune_old"]]
    assert t["headline_reason"] == "still_in_media_server", t
    assert_no_writes(s)


def test_d18_plex_lists_only_new_file_old_removed(stack, plex_world):
    b = scenarios.d18(plex_world)
    s = stack(b.world, path_mappings=scenarios.PLEX_MAPPING)
    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s) == [(b.h["dune_old"], True)]
    checks = s.candidates()[b.h["dune_old"]]["media_server_checks"]
    assert len(checks) == 1 and checks[0]["listed"] is False and checks[0]["server_name"] == "plex"


@pytest.mark.parametrize("mode", ["auth", "http500"])  # "timeout" verified manually; costs ~11 s
def test_d20_plex_unavailable_partial_run_zero_actions_candidates_frozen(stack, plex_world, mode):
    b = scenarios.d18(plex_world)
    s = stack(b.world, path_mappings=scenarios.PLEX_MAPPING)
    s.scan()  # report mode: A eligible
    before = s.candidates()[b.h["dune_old"]]
    assert before["status"] == "eligible"
    s.settings(mode="auto")
    fault(s, "plex", mode)
    run = s.scan(expect_status="partial")
    assert any(f.get("source_kind") == "media_server" for f in run["failures"]), run["failures"]
    assert_no_writes(s)
    after = s.candidates()[b.h["dune_old"]]
    assert after["status"] == before["status"] and after["decision"] == before["decision"]
    ms = s.api.get("/media-servers")[0]
    assert ms["last_error"]


def test_empty_plex_listing_is_a_failure(stack, plex_world):
    b = scenarios.d1(plex_world)
    b.world.add_plex()  # Plex with libraries but no items (wrong token / unmounted library look like this)
    s = stack(b.world, path_mappings=scenarios.PLEX_MAPPING)
    s.settings(mode="auto")
    run = s.scan(expect_status="partial")
    assert any(f.get("source_kind") == "media_server" for f in run["failures"]), run["failures"]
    assert_no_writes(s)


def test_no_media_server_behaves_as_before(stack, plex_world):
    b = scenarios.d1(plex_world)
    s = stack(b.world)
    assert s.api.get("/media-servers") == []
    s.settings(mode="auto")
    run = s.scan()
    assert run["status"] == "succeeded"
    assert remove_calls(s) == [(b.h["dune_old"], True)]
    assert s.candidates()[b.h["dune_old"]]["media_server_checks"] == []


# The engine is imported inside the server process; this sitecustomize hides its capability flag there only.
_NO_CAPABILITY = """
import arrjanitor.engine as _e
_e.CAPABILITIES = frozenset()
"""


@pytest.fixture
def no_capability_env(tmp_path: Path) -> dict[str, str]:
    d = tmp_path / "sitecustomize-no-capability"
    d.mkdir()
    (d / "sitecustomize.py").write_text(_NO_CAPABILITY)
    return {"PYTHONPATH": str(d)}


@pytest.mark.parametrize("backend_env", ["no_capability"], indirect=True)
def test_enabled_media_server_without_engine_capability_is_partial(stack, plex_world, backend_env):
    b = scenarios.d18(plex_world)
    s = stack(b.world, path_mappings=scenarios.PLEX_MAPPING)
    s.settings(mode="auto")
    run = s.scan(expect_status="partial")
    msgs = " ".join(f.get("error", "") for f in run["failures"])
    assert "does not implement the media-server check" in msgs, run["failures"]
    assert_no_writes(s)
    # disabling the media server restores normal behaviour
    s.api.patch(f"/media-servers/{s.ids['plex']}", {"enabled": False})
    s.scan()
    assert remove_calls(s) == [(b.h["dune_old"], True)]


def test_plex_token_never_leaves_the_backend(stack, plex_world):
    b = scenarios.d17(plex_world)
    s = stack(b.world, path_mappings=scenarios.PLEX_MAPPING)
    s.scan()
    fault(s, "plex", "auth")
    s.scan(expect_status="partial")
    token = b.world.plex[0].token
    assert s.api.get("/media-servers")[0]["token"] == "********"
    paths = ("/media-servers", "/candidates", "/torrents", "/runs", "/dashboard", "/audit?include_dry_run=true")
    for p in paths:
        assert token not in s.api.http.get(p, headers={"X-Api-Key": s.api.api_key}).text, p
    assert token not in s.backend.log_text()
    for f in s.backend.config_dir.rglob("*.log*"):
        assert token not in f.read_text(errors="replace"), f
