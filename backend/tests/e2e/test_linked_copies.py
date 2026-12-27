"""E2E: same-client possible linked copies (SPEC 6.4) and approval scope (SPEC 6.6), real backend + Deluge mock.

World: D1 (Dune A superseded by B) plus X, a cross-seed of A in the SAME Deluge with the same name, files and sizes
but saved under ``/links`` (what a cross-seed tool that links into its own folder produces). The paths do not
overlap, so only the name+size match ties X to A. Whether X is a symlink (deleting A's data breaks X), a hardlink or
a copy (deleting is safe) is invisible through the client API; ``cross_seeds_use_hardlinks`` decides.
"""

from __future__ import annotations

from typing import Any

from . import scenarios
from .harness import Stack, remove_calls
from .test_scenarios import assert_no_writes


def linked_copy_world(world_cls: Any) -> scenarios.Built:
    b = scenarios.d1(world_cls)
    x = b.world.add_cross_seed("deluge", b.h["dune_old"])
    b.world.torrent("deluge", x).save_path = "/links"
    b.h["link"] = x
    return b


def reasons(c: dict[str, Any]) -> list[str]:
    return [r["code"] for r in c["reasons"]]


def setup(stack: Any, new_world: Any) -> tuple[Stack, scenarios.Built, str, str]:
    b = linked_copy_world(new_world)
    s = stack(b.world)
    return s, b, b.h["dune_old"], b.h["link"]


def test_default_keeps_the_data_of_a_possible_linked_copy(stack, new_world):
    s, _, a, x = setup(stack, new_world)
    assert s.api.get("/settings")["cross_seeds_use_hardlinks"] is False  # protective default

    s.scan()  # report mode: listed, nothing written
    c = s.candidates()[a]
    assert c["status"] == "eligible" and c["delete_data"] is False, c
    assert "possible_linked_copy" in reasons(c), c["reasons"]
    assert c["possible_linked_copies"] == [x] and c["reclaimable_uncertain"] is False, c
    assert c["reclaimable_bytes"] == 0, c
    assert x not in s.candidates()  # the cross-seed itself was never grabbed by an arr: never a candidate
    assert_no_writes(s)

    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s) == [(a, False)]  # torrent removed, data kept for the possible symlink
    assert x in s.torrents()  # the cross-seed keeps seeding


def test_declared_hardlinks_delete_the_data_with_an_uncertain_reclaimable(stack, new_world):
    s, _, a, x = setup(stack, new_world)
    s.settings(cross_seeds_use_hardlinks=True)
    s.scan()
    c = s.candidates()[a]
    assert c["status"] == "eligible" and c["delete_data"] is True, c
    assert c["reclaimable_uncertain"] is True and c["possible_linked_copies"] == [x], c
    assert c["reclaimable_bytes"] > 0  # full size, an upper bound
    dash = s.api.get("/dashboard")
    assert dash["reclaimable_uncertain_bytes"] == c["reclaimable_bytes"] <= dash["reclaimable_bytes"], dash
    assert_no_writes(s)

    s.settings(mode="auto")
    s.scan()
    assert remove_calls(s) == [(a, True)]
    assert x in s.torrents()  # the linked copy is never touched


def test_approval_never_covers_a_more_destructive_action(stack, new_world):
    s, _, a, _x = setup(stack, new_world)
    s.settings(mode="manual", max_actions_per_run=0)  # cap 0 keeps the approval pending in the queue
    s.scan()
    c = s.candidates()[a]
    assert c["status"] == "pending_approval" and c["delete_data"] is False, c

    s.wait_apply(s.api.post(f"/candidates/{c['id']}/approve")["apply_run_id"])
    c = s.candidates()[a]
    assert c["status"] == "approved" and c["approval_revoked"] is None, c
    assert_no_writes(s)

    # the owner declares hardlinks: the same candidate would now delete data, which the approval did not cover
    s.settings(cross_seeds_use_hardlinks=True, max_actions_per_run=10)
    s.scan()
    c = s.candidates()[a]
    assert c["status"] == "pending_approval" and c["delete_data"] is True, c
    rev = c["approval_revoked"]
    assert rev and rev["from_action"] == "remove_keep_data" and rev["to_action"] == "remove_with_data", rev
    assert c["decided_by"] is None, c
    assert_no_writes(s)  # nothing executed in that scan although the cap allowed it
    msgs = [e.get("message") or "" for e in s.audit()]
    assert any("approval revoked" in m.lower() for m in msgs), msgs[:20]

    s.scan()  # still nothing without a new approval
    assert_no_writes(s)

    s.wait_apply(s.api.post(f"/candidates/{c['id']}/approve")["apply_run_id"])
    assert remove_calls(s) == [(a, True)]
    c = s.candidates()[a]
    assert c["status"] == "done" and c["approval_revoked"] is None, c
    s.scan()
    assert remove_calls(s) == [(a, True)]  # exactly once
