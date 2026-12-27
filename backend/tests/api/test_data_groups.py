"""SPEC 5.6 X9-X11 data groups, runner/API side: CandidateOut.data_group, the torrents cross_seed filter,
group ids in run results and the audit log, one group_aborted entry per stopped group, all-or-none holding.

The engine decides the groups (tests/engine); here a scripted engine reports them."""

from __future__ import annotations

from datetime import UTC, datetime

from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import ActionPlan, CrossSeedParent, PlannedAction
from arrjanitor.services.runner import _defer_blocked

from .conftest import Harness
from .fakes import torrent

PARENT, CHILD, OTHER, SOLO = "aa" * 20, "cc" * 20, "dd" * 20, "ee" * 20  # synthetic
GROUP = "1:" + CHILD
T_SUP = datetime(2026, 11, 1, tzinfo=UTC)
T_ELIG = datetime(2026, 12, 30, tzinfo=UTC)
FILES = {"files": ("Movie.2024.720p/movie.720p.mkv",), "file_sizes": (4_000_000,)}


def _world(h: Harness, *, parent: c.DecisionStatus = c.DecisionStatus.ELIGIBLE) -> int:
    """PARENT (arr-grabbed) and CHILD (its cross-seed) form one data group; OTHER is a torrent that is no
    candidate; SOLO is an ungrouped candidate."""
    _, cid = h.add_sources()
    h.world.torrents[cid] = [
        torrent(PARENT, client_id=cid, name="Movie.2024.720p", **FILES),
        torrent(CHILD, client_id=cid, name="Movie.2024.720p", save_path="/links", **FILES),
        torrent(OTHER, client_id=cid, name="Other"),
        torrent(SOLO, client_id=cid, name="Solo"),
    ]
    h.engine.decisions = {PARENT: parent, CHILD: c.DecisionStatus.ELIGIBLE, SOLO: c.DecisionStatus.ELIGIBLE}
    parent_ref = CrossSeedParent(
        (cid, PARENT), "Movie.2024.720p", True, True, T_SUP, c.ReasonCode.SUPERSEDED, files_matched=1
    )
    h.engine.assess_extra = {CHILD: {"cross_seed_parents": (parent_ref,)}}
    h.engine.extra = {
        CHILD: {"data_group": ((cid, PARENT),)},
        PARENT: {"data_group": ((cid, CHILD),), "eligible_at": T_ELIG},
    }
    h.engine.groups = {CHILD: GROUP, PARENT: GROUP}
    h.patch("/api/v1/settings", {"clean_cross_seeds": True})
    return cid


def _audit(h: Harness, **params) -> list[dict]:  # noqa: ANN003
    return h.client.get("/api/v1/audit", params={"page_size": 200, **params}).json()["items"]


def test_torrents_cross_seed_filter(h: Harness) -> None:
    _world(h, parent=c.DecisionStatus.WAITING)
    h.scan()
    get = h.client.get
    assert [x["hash"] for x in get("/api/v1/torrents", params={"cross_seed": "true"}).json()["items"]] == [CHILD]
    rest = get("/api/v1/torrents", params={"cross_seed": "false"}).json()
    assert sorted(x["hash"] for x in rest["items"]) == sorted([PARENT, OTHER, SOLO]) and rest["total"] == 3


def test_candidate_data_group_members_and_waits_for(h: Harness) -> None:
    cid = _world(h, parent=c.DecisionStatus.WAITING)
    h.engine.decisions[CHILD] = c.DecisionStatus.WAITING
    h.engine.extra[CHILD] = {"data_group": ((cid, PARENT), (cid, OTHER)), "group_waiting_for": ((cid, PARENT),)}
    h.scan()
    by_hash = {x["hash"]: x for x in h.candidates()}
    parent_id = by_hash[PARENT]["id"]
    expected = [
        {
            "client_id": cid,
            "client_name": "deluge",
            "hash": PARENT,
            "name": "Movie.2024.720p",
            "candidate_id": parent_id,
            "status": "waiting",
            "eligible_at": "2026-12-30T00:00:00Z",
            "waits_for": True,
            "present": True,
        },
        {
            "client_id": cid,
            "client_name": "deluge",
            "hash": OTHER,
            "name": "Other",
            "candidate_id": None,
            "status": None,
            "eligible_at": None,
            "waits_for": False,
            "present": True,
        },
    ]
    assert by_hash[CHILD]["data_group"] == expected
    single = h.client.get(f"/api/v1/candidates/{by_hash[CHILD]['id']}").json()
    assert single["data_group"] == expected  # list and detail agree
    assert by_hash[SOLO]["data_group"] == []
    assert [m["hash"] for m in by_hash[PARENT]["data_group"]] == [CHILD]

    # no longer superseded: the stored group goes with the verdict
    del h.engine.decisions[CHILD]
    h.engine.extra.pop(CHILD)
    h.scan()
    child = {x["hash"]: x for x in h.candidates()}[CHILD]
    assert child["status"] == "not_superseded" and child["data_group"] == []


def test_group_runs_together_and_is_in_run_results_and_audit(h: Harness) -> None:
    cid = _world(h)
    h.set_mode("auto")
    run = h.scan()
    assert run["stats"]["groups_aborted"] == 0
    # the grab check, not the headline: PARENT and SOLO were grabbed, CHILD is a cross-seed, OTHER neither
    assert (run["stats"]["arr_grabbed"], run["stats"]["cross_seeds"]) == (2, 1)
    (group,) = run["stats"]["groups"]
    assert group["group"] == GROUP and group["result"] == "ok" and group["cause"] is None
    assert [(m["hash"], m["result"]) for m in group["members"]] == [(PARENT, "ok"), (CHILD, "ok")]
    actions = _audit(h, event="action", run_id=run["id"])
    by_hash = {a["hash"]: a for a in actions}
    assert by_hash[PARENT]["group"] == GROUP and by_hash[CHILD]["group"] == GROUP
    assert by_hash[CHILD]["details"]["group"] == GROUP and by_hash[SOLO]["group"] is None
    assert sorted(a["hash"] for a in _audit(h, group=GROUP)) == sorted([PARENT, CHILD])
    assert _audit(h, event="group_aborted") == []
    assert set(h.world.clients[cid].torrents) == {OTHER}


def test_dry_run_group_is_listed_and_nothing_is_removed(h: Harness) -> None:
    cid = _world(h)
    h.set_mode("auto")
    run = h.scan(dry_run=True)
    (group,) = run["stats"]["groups"]
    assert group["result"] == "dry_run" and {m["result"] for m in group["members"]} == {"dry_run"}
    assert _audit(h, event="group_aborted") == []
    assert set(h.world.clients[cid].torrents) == {PARENT, CHILD, OTHER, SOLO}


def test_failed_member_aborts_the_group_as_one_audit_event(h: Harness) -> None:
    cid = _world(h)
    h.set_mode("auto")
    h.engine.fail = {PARENT: "permission denied"}  # first in plan order (superseded_at, key)
    run = h.scan()
    assert run["stats"]["groups_aborted"] == 1
    assert (run["stats"]["actions_failed"], run["stats"]["actions_aborted"]) == (1, 1)  # not attempted != failed
    (group,) = run["stats"]["groups"]
    assert group["result"] == "aborted"
    assert group["cause"] == "Movie.2024.720p: failed (permission denied)"
    assert [(m["hash"], m["result"]) for m in group["members"]] == [(PARENT, "failed"), (CHILD, "aborted")]
    (event,) = _audit(h, event="group_aborted")
    assert event["group"] == GROUP and event["result"] == "aborted" and event["run_id"] == run["id"]
    assert event["hash"] == PARENT and event["client_id"] == cid
    assert event["details"]["cause"] == {
        "client_id": cid,
        "hash": PARENT,
        "name": "Movie.2024.720p",
        "result": "failed",
        "error": "permission denied",
    }
    assert [m["hash"] for m in event["details"]["members"]] == [PARENT, CHILD]
    assert "1 not attempted, 0 already done" in event["message"]
    assert {PARENT, CHILD} <= set(h.world.clients[cid].torrents)  # nothing of the group was removed
    assert SOLO not in h.world.clients[cid].torrents  # other actions still ran
    statuses = {x["hash"]: x["status"] for x in h.candidates()}
    assert statuses[PARENT] == "failed"


def _pa(key: tuple[int, str], *, delete_data: bool, group: str | None) -> PlannedAction:
    action = c.RuleAction.REMOVE_WITH_DATA if delete_data else c.RuleAction.REMOVE_KEEP_DATA
    return PlannedAction(key, key[1], action, delete_data, None, 1, 1 if delete_data else 0, 1, T_SUP, group)


def test_a_held_member_holds_its_whole_group() -> None:
    """SPEC 4.4 + 5.6 X10: a data-deleting member in a client still indexing holds back every member of its group
    (here a keep-data member in another client), never just itself; other actions are not affected."""
    a = _pa((1, PARENT), delete_data=True, group="g")
    b = _pa((2, CHILD), delete_data=False, group="g")
    solo = _pa((2, SOLO), delete_data=False, group=None)
    out = _defer_blocked(ActionPlan((b, a, solo), ()), {1: "still indexing file lists"})
    assert out.actions == (solo,)
    held = {d.key: d.reason for d in out.deferred}
    assert set(held) == {(1, PARENT), (2, CHILD)}
    assert {r.code for r in held.values()} == {c.ReasonCode.FILE_LISTS_INCOMPLETE}
    assert held[(1, PARENT)].message == "still indexing file lists"
    assert "group waits" in held[(2, CHILD)].message


def test_action_audit_rows_follow_execution_order(h: Harness) -> None:
    """The cross-seed runs first here (earlier superseded_at) although it sorts after the original by key."""
    from datetime import timedelta

    _world(h)
    h.set_mode("auto")
    h.engine.assess_extra[CHILD]["superseded_at"] = datetime(2026, 1, 1, tzinfo=UTC) - timedelta(days=30)
    run = h.scan()
    order = [m["hash"] for m in run["stats"]["groups"][0]["members"]]
    assert order == [CHILD, PARENT]
    rows = sorted(_audit(h, group=GROUP, event="action"), key=lambda a: a["id"])
    assert [a["hash"] for a in rows] == order
