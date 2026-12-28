"""E2E: two-phase torrent file lists (SPEC 4.4, Engine holes 1-3) through the real backend and the Deluge mock.

- hole 1: a same-client cross-seed whose top folder was renamed is invisible until its file list is indexed; no
  data is deleted while any list is unknown, and once it is known the candidate is downgraded to keep data;
- indexing budget and progress on a large client, never asking the mock for more heavy rows than it can serve;
- hole 2: a hash missing from a file-list answer fails the client unless a fresh listing shows the torrent gone;
- hole 3: lists of planned torrents are refetched right before acting; a failed refetch makes the run partial.

The mock logs every request before it applies a fault, and the "slow" fault sleeps outside the world lock, so the
timing tests below change the world while a specific request is held.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from . import scenarios
from .harness import Stack, remove_calls
from .test_scenarios import assert_no_writes

DAY = timedelta(days=1)
STATUS = "core.get_torrents_status"


def status_requests(s: Stack, name: str = "deluge") -> list[dict[str, Any]]:
    return [r for r in s.mocks.requests(name) if r.get("rpc") == STATUS]


def fetches(s: Stack, since: int = 0) -> list[dict[str, Any]]:
    """File-list requests (status calls that ask for "files"), from the ``since``-th status request on."""
    return [r for r in status_requests(s)[since:] if "files" in (r.get("keys") or [])]


def reasons(c: dict[str, Any]) -> list[str]:
    return [r["code"] for r in c["reasons"]]


def indexing(s: Stack) -> list[dict[str, Any]]:
    return s.api.get("/dashboard")["file_indexing"]


# ------------------------------------------------------------------------------------------------------ hole 1


def renamed_folder_cross_seed(world_cls: Any) -> scenarios.Built:
    """D1, plus X: a cross-seed of A in the same Deluge whose name is ``<A>.REPACK`` while its files still sit in A's
    folder (top folder renamed in the client). Its reported content_path (save_path/name) does not overlap A's."""
    b = scenarios.d1(world_cls)
    x = b.world.add_cross_seed("deluge", b.h["dune_old"])
    t = b.world.torrent("deluge", x)
    t.name = t.name + ".REPACK"
    b.h["xseed"] = x
    return b


def test_hole1_unindexed_sharer_blocks_data_delete_then_keeps_data(stack, new_world):
    b = renamed_folder_cross_seed(new_world)
    s = stack(b.world)
    s.settings(mode="auto", file_fetch_batch_size=1, file_fetch_max_batches=1, file_fetch_pause_ms=0)
    a = b.h["dune_old"]

    run = s.scan()  # 3 torrents, 1 file list per run; the superseded A is indexed first
    reqs = fetches(s)
    assert [r["ids"] for r in reqs] == [1], reqs
    assert_no_writes(s)
    c = s.candidates()[a]
    assert "file_lists_incomplete" in reasons(c), c["reasons"]
    assert c["status"] == "eligible" and c["delete_data"] is True, c
    assert run["stats"]["waiting_for_indexing"] == 1, run["stats"]
    assert [(p["client_name"], p["indexed"], p["total"]) for p in indexing(s)] == [("deluge", 1, 3)]
    dash = s.api.get("/dashboard")
    assert dash["ready_bytes"] == 0 and dash["ready_after_indexing_bytes"] > 0, dash

    for run_no in (2, 3):
        s.scan()
        removes = remove_calls(s)
        assert (a, True) not in removes, removes  # data is never deleted out from under X
        prog = indexing(s)
        # a run that is about to act lists the client again and may use the budget once more (SPEC 7)
        assert prog == [] or (run_no == 2 and (prog[0]["indexed"], prog[0]["total"]) == (2, 3)), prog
        if removes:  # only possible once X's list is known: the engine then sees X uses A's files
            assert b.h["xseed"] in s.candidates()[a]["shares_data_with"]
    # every file-list call respected the batch size, including the refetch right before acting
    assert all(r["ids"] == 1 for r in fetches(s)), fetches(s)
    # the listing (no id filter) never asks for files
    assert all("files" not in (r.get("keys") or []) for r in status_requests(s) if r.get("ids") is None)

    assert remove_calls(s) == [(a, False)], s.writes()  # torrent removed, X's data kept
    c = s.candidates()[a]
    assert c["status"] == "done" and c["delete_data"] is False, c
    assert b.h["xseed"] in c["shares_data_with"], c
    assert "cross_seed_data_kept" in reasons(c), c["reasons"]
    s.scan()
    assert b.h["xseed"] in s.torrents()


# ------------------------------------------------------------------------------------------- indexing budget


def large_client(world_cls: Any, n_filler: int) -> scenarios.Built:
    b = scenarios.d1(world_cls)
    w, now = b.world, b.world.anchor
    for i in range(n_filler):
        w.add_torrent("deluge", f"Linux.Distro.{i:03d}.iso", added_at=now - 5 * DAY, label="manual")
    w.clients["deluge"].max_heavy_torrents = 100  # asking for more file lists at once times out like the real one
    return b


def test_indexing_budget_progress_and_mock_limit(stack, new_world):
    b = large_client(new_world, 348)  # 350 torrents
    s = stack(b.world)
    s.settings(mode="auto", file_fetch_batch_size=100, file_fetch_max_batches=2, file_fetch_pause_ms=0)
    client = s.ids["deluge"]

    run = s.scan()
    assert run["status"] == "succeeded", run
    reqs = fetches(s)
    assert [r["ids"] for r in reqs] == [100, 100], reqs
    assert_no_writes(s)
    assert [(p["indexed"], p["total"]) for p in indexing(s)] == [(200, 350)]
    cl = s.api.get(f"/download-clients/{client}")
    assert (cl["file_lists_indexed"], cl["file_lists_total"]) == (200, 350), cl
    c = s.candidates()[b.h["dune_old"]]
    assert "file_lists_incomplete" in reasons(c), c["reasons"]
    msg = next(r["message"] for r in c["reasons"] if r["code"] == "file_lists_incomplete")
    assert "200" in msg and "350" in msg, msg

    seen = len(status_requests(s))
    run = s.scan()
    assert run["status"] == "succeeded", run
    assert indexing(s) == []
    assert remove_calls(s) == [(b.h["dune_old"], True)]
    new = fetches(s, seen)
    assert new and all(0 < r["ids"] <= 100 for r in new), new
    # the mock never had to serve more heavy rows than it can (it fails such a call; the run succeeded)
    assert all((r.get("ids") or 0) <= 100 for r in fetches(s))

    seen = len(status_requests(s))
    s.scan()  # fully indexed: a later scan lists once and fetches nothing (cache valid)
    assert fetches(s, seen) == []


# ------------------------------------------------------------------------------------------------------ hole 2


def hold_and_mutate(
    s: Stack, *, nth_status: int, action: Callable[[], None], timeout: float = 20.0
) -> threading.Thread:
    """Run ``action`` as soon as the mock has logged its ``nth_status`` status request (0-based)."""

    def watch() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(status_requests(s)) > nth_status:
                action()
                return
            time.sleep(0.02)

    th = threading.Thread(target=watch, daemon=True)
    th.start()
    return th


def take_torrent(s: Stack, h: str) -> Any:
    with s.mocks.hub.lock:
        c = s.mocks.hub.world.clients["deluge"]
        t = c.torrent(h)
        c.torrents.remove(t)
        return t


def put_torrent(s: Stack, t: Any) -> None:
    with s.mocks.hub.lock:
        s.mocks.hub.world.clients["deluge"].torrents.append(t)


def hole2_setup(stack: Callable[..., Stack], new_world: Any) -> tuple[Stack, scenarios.Built, str, int]:
    b = scenarios.d1(new_world)
    s = stack(b.world)
    s.settings(file_fetch_pause_ms=0)
    s.scan()  # index A and B
    assert indexing(s) == []
    with s.mocks.hub.lock:  # a new torrent appears: the next scan must fetch its list
        w = s.mocks.hub.world
        x = w.add_torrent("deluge", "Some.Linux.iso", added_at=w.anchor - DAY, label="manual")
    base = len(status_requests(s))
    # next scan: listing (base), file fetch (base+1), confirming re-listing (base+2); hold the last two 1.5 s each
    s.mocks.set_fault("deluge", "slow", [STATUS], after=1, count=2, delay_s=1.5)
    return s, b, x, base


def test_hole2_torrent_gone_between_listing_and_fetch_is_not_a_failure(stack, new_world):
    s, b, x, base = hole2_setup(stack, new_world)
    th = hold_and_mutate(s, nth_status=base + 1, action=lambda: take_torrent(s, x))
    run = s.scan(expect_status="succeeded")
    th.join(5)
    reqs = status_requests(s)[base:]
    assert len(reqs) >= 3 and "files" in reqs[1]["keys"], reqs  # listing, fetch (omits x), re-listing
    assert x not in s.torrents()
    assert run["failures"] == [], run
    assert_no_writes(s)


def test_hole2_hash_missing_from_answer_but_still_listed_fails_client(stack, new_world):
    s, b, x, base = hole2_setup(stack, new_world)
    held: dict[str, Any] = {}
    th1 = hold_and_mutate(s, nth_status=base + 1, action=lambda: held.setdefault("t", take_torrent(s, x)))
    th2 = hold_and_mutate(s, nth_status=base + 2, action=lambda: put_torrent(s, held["t"]))
    s.settings(mode="auto")
    run = s.scan(expect_status="partial")
    th1.join(5)
    th2.join(5)
    assert [f["source_kind"] for f in run["failures"]] == ["client"], run["failures"]
    assert "file list" in run["failures"][0]["error"], run["failures"]
    cl = s.api.get(f"/download-clients/{s.ids['deluge']}")
    assert "file list" in (cl["last_error"] or ""), cl
    assert_no_writes(s)  # A is eligible in auto mode, but nothing executes in a partial run
    s.scan()  # the next run fetches x's list normally and acts
    assert remove_calls(s) == [(b.h["dune_old"], True)]


# ------------------------------------------------------------------------------------------------------ hole 3


def renamed_inside_planned(world_cls: Any) -> scenarios.Built:
    """D1 plus X (a separate release of the same movie, name ``Dune.REPACK``, file ``Dune.REPACK/Dune.mkv``)."""
    b = scenarios.d1(world_cls)
    w = b.world
    size = w.torrent("deluge", b.h["dune_old"]).size
    b.h["x"] = w.add_torrent("deluge", "Dune.REPACK", files=[("Dune.mkv", size)], added_at=w.anchor - 30 * DAY)
    return b


def rename_files_of_a_into_x(s: Stack, b: scenarios.Built) -> None:
    """Inside the client, A's top folder is renamed to X's, so A and X now share one file. A's name, size,
    save_path (and so its reported content_path) stay the same: its cached file list is stale."""
    with s.mocks.hub.lock:
        w = s.mocks.hub.world
        a, x = w.torrent("deluge", b.h["dune_old"]), w.torrent("deluge", b.h["x"])
        a.files[0].path = x.files[0].path


def test_hole3_planned_torrent_refetched_before_acting(stack, new_world):
    b = renamed_inside_planned(new_world)
    s = stack(b.world)
    s.settings(file_fetch_pause_ms=0)
    s.scan()  # report mode: everything indexed, A eligible to remove with data
    assert s.candidates()[b.h["dune_old"]]["delete_data"] is True
    rename_files_of_a_into_x(s, b)
    s.settings(mode="auto")
    base = len(status_requests(s))
    s.scan()
    reqs = status_requests(s)[base:]
    fresh = [r for r in reqs if "files" in (r.get("keys") or [])]
    assert fresh, reqs  # A's list was fetched again although its cache key did not change
    assert remove_calls(s) == [(b.h["dune_old"], False)], s.writes()  # data now shared with X: kept
    c = s.candidates()[b.h["dune_old"]]
    assert b.h["x"] in c["shares_data_with"], c


def test_hole3_failed_refetch_before_acting_is_partial(stack, new_world):
    b = renamed_inside_planned(new_world)
    s = stack(b.world)
    s.settings(file_fetch_pause_ms=0)
    s.scan()
    s.settings(mode="auto")
    # the auto run lists (passes), then refetches A's list before acting (fails, with the client's retries)
    s.mocks.set_fault("deluge", "http500", [STATUS], after=1, count=3)  # every retry of the refetch fails
    run = s.scan(expect_status="partial")
    assert any("before acting" in f["error"] for f in run["failures"]), run["failures"]
    assert_no_writes(s)
    s.scan()  # fault consumed: the next run acts normally
    assert remove_calls(s) == [(b.h["dune_old"], True)]
