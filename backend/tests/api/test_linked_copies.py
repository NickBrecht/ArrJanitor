"""SPEC 6.4 possible linked copies: setting, contract plumbing, uncertain space, approval escalation guard."""

from __future__ import annotations

from datetime import timedelta

from arrjanitor.contracts import models as c

from .conftest import Harness
from .fakes import torrent
from .test_real_engine import OLD, OLD_HASH, _movie_world, rh  # noqa: F401 - rh is a fixture

COPY_HASH = "0c" * 20  # synthetic


def _add_symlink_style_copy(rh: Harness, cid: int) -> None:  # noqa: F811
    """A cross-seed of the old torrent in another directory of the same client (same name and size)."""
    rh.world.torrents[cid].append(
        torrent(
            COPY_HASH,
            client_id=cid,
            name="Movie.720p",
            size=5_000,
            save_path="/links",
            content_path="/links/Movie.720p",
            completed_at=OLD + timedelta(hours=1),
            category="cross-seed",
        )
    )


# ------------------------------------------------------------------------------------------- real engine


def test_default_keeps_data_of_a_possible_linked_copy(rh: Harness) -> None:  # noqa: F811
    _, cid = _movie_world(rh, trackers=("https://tracker.example.org/announce",))
    _add_symlink_style_copy(rh, cid)
    assert rh.client.get("/api/v1/settings").json()["cross_seeds_use_hardlinks"] is False
    rh.set_mode("auto")
    rh.scan()
    assert rh.world.clients[cid].calls == [("remove", OLD_HASH, {"delete_data": False})]
    cand = rh.candidates()[0]
    assert cand["delete_data"] is False and cand["reclaimable_bytes"] == 0
    assert cand["possible_linked_copies"] == [COPY_HASH] and cand["reclaimable_uncertain"] is False
    assert "possible_linked_copy" in [r["code"] for r in cand["reasons"]]


def test_declared_hardlinks_delete_the_data(rh: Harness) -> None:  # noqa: F811
    _, cid = _movie_world(rh, trackers=("https://tracker.example.org/announce",))
    _add_symlink_style_copy(rh, cid)
    assert rh.patch("/api/v1/settings", {"cross_seeds_use_hardlinks": True}).json()["cross_seeds_use_hardlinks"]
    rh.scan()  # report mode first: the owner sees the candidate and the space caveat
    cand = rh.candidates()[0]
    assert cand["delete_data"] is True and cand["possible_linked_copies"] == [COPY_HASH]
    assert cand["reclaimable_bytes"] == 5_000
    rh.set_mode("auto")
    rh.scan()
    assert rh.world.clients[cid].calls == [("remove", OLD_HASH, {"delete_data": True})]


# ------------------------------------------------------------------------------------------- scripted engine


def test_setting_reaches_the_policy_and_is_audited(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.engine.decisions = {"aaa": c.DecisionStatus.WAITING}
    h.scan()
    assert h.engine.policies[-1].cross_seeds_use_hardlinks is False
    h.patch("/api/v1/settings", {"cross_seeds_use_hardlinks": True})
    h.scan()
    assert h.engine.policies[-1].cross_seeds_use_hardlinks is True
    entries = h.client.get("/api/v1/audit", params={"event": "config_changed"}).json()["items"]
    assert any("cross_seeds_use_hardlinks" in (e["details"] or {}).get("fields", []) for e in entries)


def test_uncertain_space_reaches_candidate_and_dashboard(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aaa", client_id=cid, size=700), torrent("bbb", client_id=cid, size=300)]
    h.engine.decisions = {"aaa": c.DecisionStatus.ELIGIBLE, "bbb": c.DecisionStatus.WAITING}
    h.engine.extra = {
        "aaa": {"possible_linked_copies": ("ccc",), "reclaimable_uncertain": True},
        "bbb": {"reclaimable_uncertain": True},
    }
    h.scan()
    by_hash = {x["hash"]: x for x in h.candidates()}
    assert by_hash["aaa"]["reclaimable_uncertain"] is True and by_hash["aaa"]["possible_linked_copies"] == ["ccc"]
    dash = h.client.get("/api/v1/dashboard").json()
    assert dash["reclaimable_bytes"] == 1000 and dash["reclaimable_uncertain_bytes"] == 1000
    assert dash["ready_bytes"] == 700 and dash["ready_uncertain_bytes"] == 700


def test_uncertain_is_ignored_without_data_deletion(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.engine.decisions = {"aaa": c.DecisionStatus.ELIGIBLE}
    h.engine.action = c.RuleAction.REMOVE_KEEP_DATA
    h.engine.extra = {"aaa": {"reclaimable_uncertain": True}}
    h.scan()
    assert h.candidates()[0]["reclaimable_uncertain"] is False
    assert h.client.get("/api/v1/dashboard").json()["reclaimable_uncertain_bytes"] == 0


def _approved_keep_data(h: Harness) -> tuple[int, int]:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.engine.decisions = {"aaa": c.DecisionStatus.ELIGIBLE}
    h.engine.action = c.RuleAction.REMOVE_KEEP_DATA
    h.set_mode("manual")
    h.patch("/api/v1/settings", {"max_actions_per_run": 0})  # approval stays queued
    h.scan()
    cand = h.candidates()[0]
    assert cand["status"] == "pending_approval" and cand["delete_data"] is False
    h.post(f"/api/v1/candidates/{cand['id']}/approve")
    h.wait()
    assert h.candidates()[0]["status"] == "approved" and h.world.clients[cid].calls == []
    h.patch("/api/v1/settings", {"max_actions_per_run": 10})
    return cid, cand["id"]


def test_approval_does_not_cover_a_more_destructive_action(h: Harness) -> None:
    """Approved 'remove, keep data'; then the action becomes 'remove with data' (e.g. hardlinks declared):
    nothing is deleted on the old approval, the candidate asks again, and a new approval acts."""
    cid, cand_id = _approved_keep_data(h)
    h.engine.action = c.RuleAction.REMOVE_WITH_DATA
    run = h.scan()
    assert h.world.clients[cid].calls == []
    cand = h.candidates()[0]
    assert cand["status"] == "pending_approval" and cand["delete_data"] is True and cand["decided_by"] is None
    revoked = cand["approval_revoked"]
    assert revoked["from_action"] == "remove_keep_data" and revoked["to_action"] == "remove_with_data"
    assert revoked["at"] is not None
    assert h.client.get(f"/api/v1/candidates/{cand_id}").json()["approval_revoked"] == revoked
    assert run["stats"]["actions_ok"] == 0
    msgs = [e["message"] for e in h.client.get("/api/v1/audit", params={"event": "candidate_status"}).json()["items"]]
    assert any("approval revoked: the action is now remove with data" in m for m in msgs)
    h.post(f"/api/v1/candidates/{cand_id}/approve")
    h.wait()
    assert h.world.clients[cid].calls == [("remove", "aaa", {"delete_data": True})]
    assert h.client.get(f"/api/v1/candidates/{cand_id}").json()["approval_revoked"] is None  # owner decided again


def test_approval_revoked_is_cleared_by_any_owner_decision(h: Harness) -> None:
    _, cand_id = _approved_keep_data(h)
    h.engine.action = c.RuleAction.REMOVE_WITH_DATA
    h.scan()
    assert h.client.get(f"/api/v1/candidates/{cand_id}").json()["approval_revoked"] is not None
    h.scan()  # stays while the owner has not decided
    assert h.client.get(f"/api/v1/candidates/{cand_id}").json()["approval_revoked"] is not None
    assert h.post(f"/api/v1/candidates/{cand_id}/skip").status_code == 200
    assert h.client.get(f"/api/v1/candidates/{cand_id}").json()["approval_revoked"] is None


def test_approval_covers_a_less_destructive_action(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.engine.decisions = {"aaa": c.DecisionStatus.ELIGIBLE}
    h.set_mode("manual")
    h.patch("/api/v1/settings", {"max_actions_per_run": 0})
    h.scan()
    h.post(f"/api/v1/candidates/{h.candidates()[0]['id']}/approve")
    h.wait()
    h.patch("/api/v1/settings", {"max_actions_per_run": 10})
    h.engine.action = c.RuleAction.REMOVE_KEEP_DATA  # e.g. a cross-seed appeared: data is now kept
    h.scan()
    assert h.world.clients[cid].calls == [("remove", "aaa", {"delete_data": False})]
    assert h.candidates()[0]["approval_revoked"] is None
