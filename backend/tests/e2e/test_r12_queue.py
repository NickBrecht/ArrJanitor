"""E2E: in-place upgrades with a media server (SPEC 5.5 R12: D28, D29, D33 from the Integrations scenarios),
torrents kept by a media server being visible, and the queue following a mode change (SPEC 6.6) without a scan."""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from . import scenarios
from .harness import Stack, remove_calls
from .test_scenarios import assert_no_writes

MAPPINGS = {
    "plex": [
        {"server_prefix": "/data/movies", "arr_prefix": "/media/movies"},
        {"server_prefix": "/data/tv", "arr_prefix": "/media/tv"},
    ]
}
GB = 1_000_000_000


@pytest.fixture
def scenario(mocks_mod):
    try:
        sc = importlib.import_module(f"{mocks_mod.__name__}.scenarios").SCENARIOS
    except (ImportError, AttributeError):
        sc = {}
    if "d28_inplace_upgrade_plex_rescanned" not in sc:
        pytest.skip("WAITING: R12 scenarios (Integrations) not in arrjanitor_mocks")
    return lambda name: sc[name]()


def hashes(s: Stack, part: str) -> set[str]:
    return {t.hash for t in s.world.clients["deluge"].torrents if part in t.name}


def set_plex_sizes(s: Stack, size: int, *, only: str | None = None) -> None:
    """Plex rescans: every listed part (or those whose path ends with ``only``) now has ``size``."""
    with s.mocks.hub.lock:
        for srv in s.mocks.hub.world.plex:
            for sec in srv.sections:
                for item in sec.items:
                    for media in item.media:
                        for part in media:
                            if only is None or part.file.endswith(only):
                                part.size = size


def kept_by_plex(s: Stack) -> set[str]:
    return {t["hash"] for t in s.api.page("/torrents", reason="still_in_media_server")}


def test_d28_inplace_upgrade_plex_rescanned_is_removed(stack, scenario):
    s = stack(scenario("d28_inplace_upgrade_plex_rescanned"), path_mappings=MAPPINGS)
    old = hashes(s, ".720p.")
    assert len(old) == 2  # one movie, one episode, each upgraded in place
    s.settings(mode="auto")
    run = s.scan()
    assert run["stats"]["kept_by_media_server"] == 0, run["stats"]
    assert sorted(remove_calls(s)) == sorted((h, True) for h in old)
    for h in old:
        checks = s.candidates()[h]["media_server_checks"]
        assert [c["listed"] for c in checks] == [False], checks
    assert hashes(s, ".1080p.") <= set(s.torrents())  # the replacements are untouched


def test_d29_inplace_upgrade_plex_stale_kept_and_visible_until_rescan(stack, scenario):
    s = stack(scenario("d29_inplace_upgrade_plex_stale"), path_mappings=MAPPINGS)
    old = hashes(s, ".720p.")
    s.settings(mode="auto")
    run = s.scan()
    assert run["stats"]["kept_by_media_server"] == 2, run["stats"]
    assert_no_writes(s)
    assert not old & set(s.candidates())
    # visible: listed by reason, counted on the dashboard and in the run summary
    assert kept_by_plex(s) == old
    for t in s.api.page("/torrents", reason="still_in_media_server"):
        assert t["superseded"] is False and t["headline_reason"] == "still_in_media_server", t
    assert s.api.get("/dashboard")["kept_by_media_server"] == 2
    fin = [a for a in s.audit(event="run_finished") if a.get("run_id") == run["id"]]
    assert fin and "2 kept by media server" in fin[0]["message"], fin

    s.scan()  # still stale: still kept
    assert_no_writes(s)

    set_plex_sizes(s, 6 * GB)  # Plex rescans: it now lists the new files' size at the same paths
    run = s.scan()
    assert sorted(remove_calls(s)) == sorted((h, True) for h in old)
    assert run["stats"]["kept_by_media_server"] == 0
    assert kept_by_plex(s) == set()


def test_d33_inplace_pack_kept_while_one_episode_not_rescanned(stack, scenario):
    s = stack(scenario("d33_inplace_pack_one_not_rescanned"), path_mappings=MAPPINGS)
    (pack,) = hashes(s, ".S01.720p.")
    s.settings(mode="auto")
    s.scan()
    assert kept_by_plex(s) == {pack}
    t = s.torrents()[pack]
    assert t["superseded"] is False, t
    assert_no_writes(s)

    set_plex_sizes(s, 3 * GB, only="S01E04.mkv")  # Plex rescans the last episode
    s.scan()
    assert remove_calls(s) == [(pack, True)]


# ------------------------------------------------------------------------------------- mode change re-plan


def statuses(s: Stack) -> dict[str, str]:
    return {h: c["status"] for h, c in s.candidates().items()}


def runs(s: Stack) -> int:
    return s.api.get("/runs")["total"]


def test_mode_change_replans_queue_without_scan_or_writes(stack, new_world):
    b = scenarios.two_upgrades(new_world)
    s = stack(b.world)
    dune, heat = b.h["dune_old"], b.h["heat_old"]
    s.scan()  # report: both eligible
    assert statuses(s) == {dune: "eligible", heat: "eligible"}
    n = runs(s)

    s.settings(mode="manual")
    assert statuses(s) == {dune: "pending_approval", heat: "pending_approval"}
    msgs = [a["message"] for a in s.audit(event="candidate_status")]
    assert any("mode changed to manual" in m and "2 candidate(s) re-planned" in m for m in msgs), msgs[:5]

    # approving one starts an apply run (that is the approve path); hold it by approving while in manual
    s.settings(max_actions_per_run=0)  # cap 0: the apply run executes nothing, the approval stays
    cand = s.candidates()[dune]
    s.wait_apply(s.api.post(f"/candidates/{cand['id']}/approve")["apply_run_id"])
    assert statuses(s) == {dune: "approved", heat: "pending_approval"}
    assert_no_writes(s)
    n = runs(s)

    s.settings(mode="auto")  # pending/approved -> eligible, nothing executes until the next run
    assert statuses(s) == {dune: "eligible", heat: "eligible"}
    assert runs(s) == n
    assert_no_writes(s)

    s.settings(mode="manual")  # the old approval is not restored
    assert statuses(s) == {dune: "pending_approval", heat: "pending_approval"}
    assert s.candidates()[dune]["decided_by"] is None

    s.settings(mode="report")
    assert statuses(s) == {dune: "eligible", heat: "eligible"}
    assert runs(s) == n
    assert_no_writes(s)


def test_kept_candidates_are_not_touched_by_mode_change(stack, new_world: Any):
    b = scenarios.d12(new_world)
    s = stack(b.world)
    s.settings(cross_seed_policy="skip")
    s.scan()
    assert statuses(s) == {b.h["dune_old"]: "kept"}
    for mode in ("manual", "auto", "report"):
        s.settings(mode=mode)
        assert statuses(s) == {b.h["dune_old"]: "kept"}, mode
    assert_no_writes(s)
