"""E2E: real removals through qBittorrent and Transmission on the approve path (Deluge is covered in
test_scenarios), and the scheduler waiting for setup and sources (SPEC 7)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from . import scenarios
from .harness import Api, BackendProcess, Stack, remove_calls

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def upgrade_in(world_cls: Any, client: str) -> scenarios.Built:
    """Two Radarr upgrades whose old torrents live in ``client``: Dune (default rule: delete data) and Heat (rule
    for its tracker: remove the torrent, keep data)."""
    b = scenarios.Built(world_cls())
    w, now = b.world, b.world.anchor
    for key, title, tracker in (("dune", "Dune", None), ("heat", "Heat", "keep.example.org")):
        m = w.add_movie(title, 2021)
        trackers = [f"https://{tracker}/0123456789abcdef/announce"] if tracker else None
        a = w.add_torrent(client, f"{title}.2021.1080p-OLD", added_at=now - 30 * DAY, ratio=2.0, trackers=trackers)
        w.grab("radarr", a, m, at=now - 30 * DAY)
        w.import_("radarr", a, m, at=now - 30 * DAY + HOUR)
        n = w.add_torrent(client, f"{title}.2021.2160p-NEW", added_at=now - 10 * DAY)
        w.grab("radarr", n, m, at=now - 10 * DAY)
        w.import_("radarr", n, m, at=now - 10 * DAY + HOUR)
        b.h[f"{key}_old"], b.h[f"{key}_new"] = a, n
    return b


@pytest.mark.parametrize("client", ["qbittorrent", "transmission"])
def test_approve_removes_through_client_with_right_delete_flag(stack, new_world, client):
    b = upgrade_in(new_world, client)
    s: Stack = stack(b.world)
    rule = {
        "name": "keep data tracker",
        "priority": 10,
        "tracker_patterns": ["keep.example.org"],
        "min_seed_time_hours": None,
        "min_ratio": 1.0,
        "seed_requirement": "any",
        "grace_hours": 96,
        "action": "remove_keep_data",
        "enabled": True,
    }
    s.api.post("/rules", rule, expect=201)
    s.settings(mode="manual")
    s.scan()
    cands = s.candidates()
    assert {h: c["status"] for h, c in cands.items()} == {
        b.h["dune_old"]: "pending_approval",
        b.h["heat_old"]: "pending_approval",
    }
    assert s.writes() == {}

    one = cands[b.h["dune_old"]]
    assert s.wait_apply(s.api.post(f"/candidates/{one['id']}/approve")["apply_run_id"])["status"] == "succeeded"
    assert remove_calls(s, client) == [(b.h["dune_old"], True)]

    other = cands[b.h["heat_old"]]
    out = s.api.post("/candidates/bulk", {"ids": [other["id"]], "verb": "approve"})
    assert s.wait_apply(out["apply_run_id"])["status"] == "succeeded"
    assert remove_calls(s, client) == [(b.h["dune_old"], True), (b.h["heat_old"], False)]
    assert set(s.writes()) == {client}  # removals only, nothing else written

    s.scan()
    t = s.torrents()
    assert b.h["dune_old"] not in t and b.h["heat_old"] not in t
    assert b.h["dune_new"] in t and b.h["heat_new"] in t
    assert {s.candidates()[h]["status"] for h in (b.h["dune_old"], b.h["heat_old"])} == {"done"}


# ------------------------------------------------------------------------------------------------- scheduler

FIRST_RUN_DELAY = 60  # SPEC 7: first scheduled run 60 s after start
POLL = 15  # scheduler poll interval


def wait_until(t: float) -> None:
    time.sleep(max(0.0, t - time.monotonic()))


def test_scheduler_waits_for_setup_and_an_instance_and_a_client(tmp_path: Path, mocks_mod):
    """Slow (~2 min): the scheduler must not scan before setup or with only an instance, and must scan on its own
    once an instance and a client exist."""
    b = scenarios.d1(mocks_mod.MockWorld)
    proc = BackendProcess(tmp_path / "config", extra_env={"ARRJANITOR_SCHEDULER": "true"})
    started = time.monotonic()
    proc.start()
    api = Api(proc.base_url)
    try:
        with mocks_mod.start_mocks(b.world.rebased(datetime.now(UTC)), names=("radarr", "deluge")) as mocks:
            wait_until(started + FIRST_RUN_DELAY + POLL + 3)  # the first run would have been due before setup
            api.bootstrap(proc.setup_token())
            assert api.get("/runs")["total"] == 0
            dash = api.get("/dashboard")
            assert dash["next_run_at"] is None and dash["last_run"] is None, dash

            inst = b.world.instances["radarr"]
            api.post(
                "/instances",
                {"name": "radarr", "kind": "radarr", "url": mocks.url("radarr"), "api_key": inst.api_key},
                expect=201,
            )
            time.sleep(POLL + 2)  # an instance alone is not enough
            assert api.get("/runs")["total"] == 0
            assert api.get("/dashboard")["next_run_at"] is None

            c = b.world.clients["deluge"]
            api.post(
                "/download-clients",
                {"name": "deluge", "kind": "deluge", "url": mocks.url("deluge"), "password": c.password},
                expect=201,
            )
            assert api.get("/dashboard")["next_run_at"] is not None
            deadline = time.monotonic() + POLL + 15
            while time.monotonic() < deadline and api.get("/runs")["total"] == 0:
                time.sleep(0.5)
            items = api.get("/runs")["items"]
            assert [r["trigger"] for r in items] == ["scheduled"], items
            run = items[0]
            while run["status"] == "running":
                time.sleep(0.2)
                run = api.get(f"/runs/{run['id']}")
            assert run["status"] == "succeeded" and run["mode"] == "report", run
            assert run["stats"]["superseded"] == 1
            assert mocks.calls("deluge") == []
    finally:
        api.close()
        proc.stop()
