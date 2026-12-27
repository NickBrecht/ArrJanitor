"""Runner + candidates + audit + dashboard, with ScriptedEngine and fake integrations."""

from __future__ import annotations

from arrjanitor.contracts.errors import ServiceUnreachableError
from arrjanitor.contracts.models import DecisionStatus as D

from .conftest import Harness
from .fakes import torrent


def _setup(h: Harness, decisions: dict[str, D]) -> int:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent(x, client_id=cid) for x in ("aaa", "bbb", "ccc", "ddd")]
    h.engine.decisions = dict(decisions)
    return cid


def _calls(h: Harness, cid: int) -> list:
    fc = h.world.clients.get(cid)
    return fc.calls if fc else []


def test_report_mode_is_default_and_never_acts(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.WAITING, "ccc": D.KEEP})
    run = h.scan()
    assert run["status"] == "succeeded" and run["mode"] == "report"
    assert run["stats"]["torrents_seen"] == 4 and run["stats"]["superseded"] == 3
    assert run["stats"]["eligible"] == 1 and run["stats"]["actions_planned"] == 0
    assert _calls(h, cid) == []
    st = {c["hash"]: c["status"] for c in h.candidates()}
    assert st == {"aaa": "eligible", "bbb": "waiting", "ccc": "kept"}
    aaa = next(c for c in h.candidates() if c["hash"] == "aaa")
    assert aaa["client_name"] == "deluge" and aaa["planned_action"] == "remove_with_data"
    assert "report_mode" in [r["code"] for r in aaa["reasons"]]
    t = h.client.get("/api/v1/torrents", params={"superseded": True}).json()
    assert t["total"] == 3 and t["items"][0]["tracker_hosts"] == ["tracker.example.org"]
    assert "SECRETPASSKEY" not in h.client.get("/api/v1/torrents").text
    assert h.client.get("/api/v1/torrents", params={"arr_only": True}).json()["total"] == 3
    dash = h.client.get("/api/v1/dashboard").json()
    assert dash["ready_bytes"] == 1000 and dash["candidate_counts"]["eligible"] == 1
    assert dash["last_run"]["id"] == run["id"]
    assert dash["next_run_at"] is None  # ARRJANITOR_SCHEDULER=false in tests: no scheduler, no next run


def test_dry_run_plans_as_auto_and_calls_nothing(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.ELIGIBLE})
    run = h.scan(dry_run=True)
    assert run["stats"]["actions_dry_run"] == 2 and run["stats"]["bytes_freed"] == 0
    assert _calls(h, cid) == []
    assert "execute:dry_run=True" in h.engine.calls
    audit = h.client.get("/api/v1/audit", params={"event": "action"}).json()["items"]
    assert len(audit) == 2 and all(a["dry_run"] and a["result"] == "dry_run" for a in audit)
    assert {c["status"] for c in h.candidates()} == {"eligible"}  # statuses follow the real mode (report)


def test_auto_mode_executes_with_cap_and_audit(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.ELIGIBLE, "ccc": D.ELIGIBLE})
    h.set_mode("auto")
    assert h.patch("/api/v1/settings", {"max_actions_per_run": 2}).status_code == 200
    run = h.scan()
    assert run["stats"]["actions_ok"] == 2 and run["stats"]["bytes_freed"] == 2000
    assert [c[0] for c in _calls(h, cid)] == ["remove", "remove"]
    assert all(c[2] == {"delete_data": True} for c in _calls(h, cid))
    st = {c["hash"]: c["status"] for c in h.candidates()}
    assert sorted(st.values()) == ["done", "done", "eligible"]
    deferred = next(c for c in h.candidates() if c["status"] == "eligible")
    assert "cap_reached" in [r["code"] for r in deferred["reasons"]]
    h.scan()  # next run removes the third; removed ones are absent and stay done
    assert sorted(c["status"] for c in h.candidates()) == ["done", "done", "done"]
    dash = h.client.get("/api/v1/dashboard").json()
    assert dash["freed_bytes_total"] == 3000 and len(dash["recent_actions"]) == 3


def test_partial_run_executes_nothing_and_freezes_candidates(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.WAITING})
    h.set_mode("manual")
    h.scan()
    by = {x["hash"]: x for x in h.candidates()}
    assert by["aaa"]["status"] == "pending_approval"
    iid = h.client.get("/api/v1/instances").json()[0]["id"]
    h.world.arr_fail[iid] = ServiceUnreachableError("Sonarr 'tv' unreachable")
    h.engine.decisions = {}  # even if detection now says "nothing superseded", nothing may change
    r = h.post(f"/api/v1/candidates/{by['aaa']['id']}/approve")  # starts an apply run during the outage
    assert r.status_code == 200
    h.wait()
    run = h.client.get(f"/api/v1/runs/{r.json()['apply_run_id']}").json()
    assert run["status"] == "partial" and run["failures"][0]["error"] == "Sonarr 'tv' unreachable"
    assert run["stats"]["actions_ok"] == 0 and _calls(h, cid) == []
    assert run["stats"]["evaluated"] is False  # the UI says "not evaluated", not "0 superseded"
    done = h.client.get("/api/v1/audit", params={"event": "run_finished", "run_id": run["id"]}).json()["items"][0]
    assert "not evaluated" in done["message"] and "tv" in done["message"]
    after = {x["hash"]: x for x in h.candidates()}
    assert after["aaa"]["status"] == "approved" and after["bbb"]["status"] == "waiting"
    assert after["aaa"]["reasons"] == by["aaa"]["reasons"]
    assert h.client.get(f"/api/v1/instances/{iid}").json()["last_error"] == "Sonarr 'tv' unreachable"
    # recovery: the approved candidate is executed by the next good run
    del h.world.arr_fail[iid]
    h.engine.decisions = {"aaa": D.ELIGIBLE, "bbb": D.WAITING}
    assert h.scan()["status"] == "succeeded"
    assert _calls(h, cid) == [("remove", "aaa", {"delete_data": True})]


def test_partial_run_creates_no_candidates(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE})
    h.set_mode("auto")
    iid = h.client.get("/api/v1/instances").json()[0]["id"]
    h.world.arr_fail[iid] = ServiceUnreachableError("down")
    run = h.scan()
    assert run["status"] == "partial" and run["stats"]["eligible"] == 1
    assert h.candidates() == [] and _calls(h, cid) == []


def test_invalid_policy_fails_run(h: Harness) -> None:
    _setup(h, {"aaa": D.ELIGIBLE})

    def bad(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise ValueError("rule 3 has action 'tag' but no action_tag")

    h.engine.evaluate = bad
    run = h.scan()
    assert run["status"] == "failed" and run["error"] == "invalid rules: rule 3 has action 'tag' but no action_tag"


def test_client_failure_leaves_its_candidates_untouched(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.WAITING})
    h.scan()
    h.world.client_fail[cid] = ServiceUnreachableError("Deluge unreachable")
    h.world.torrents[cid] = []
    run = h.scan()
    assert run["status"] == "partial"
    assert h.candidates()[0]["status"] == "waiting"  # not marked gone: the client could not be read


def test_manual_mode_approve_flow(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.ELIGIBLE})
    cands = h.candidates()
    assert cands == []
    h.scan()
    approve_report = h.post(f"/api/v1/candidates/{h.candidates()[0]['id']}/approve")
    assert approve_report.status_code == 409  # report mode
    h.set_mode("manual")
    h.scan()
    cands = {c["hash"]: c for c in h.candidates()}
    assert {c["status"] for c in cands.values()} == {"pending_approval"}
    assert _calls(h, cid) == []
    r = h.post(f"/api/v1/candidates/{cands['aaa']['id']}/approve")
    assert r.status_code == 200 and r.json()["candidate"]["status"] == "approved"
    assert r.json()["apply_run_id"] is not None
    h.wait()
    assert _calls(h, cid) == [("remove", "aaa", {"delete_data": True})]
    st = {c["hash"]: c["status"] for c in h.candidates()}
    assert st == {"aaa": "done", "bbb": "pending_approval"}
    apply_run = h.client.get(f"/api/v1/runs/{r.json()['apply_run_id']}").json()
    assert apply_run["trigger"] == "apply" and apply_run["stats"]["actions_ok"] == 1
    decisions = h.client.get("/api/v1/audit", params={"event": "user_decision"}).json()["items"]
    assert decisions[0]["actor"] == "user:admin" and decisions[0]["details"]["verb"] == "approve"


def test_approval_revoked_when_no_longer_eligible(h: Harness) -> None:
    _setup(h, {"aaa": D.ELIGIBLE})
    h.set_mode("manual")
    h.scan()
    cid_ = h.candidates()[0]["id"]
    h.engine.decisions["aaa"] = D.WAITING
    h.post(f"/api/v1/candidates/{cid_}/approve")
    h.wait()
    assert h.client.get(f"/api/v1/candidates/{cid_}").json()["status"] == "waiting"
    msgs = [a["message"] for a in h.client.get("/api/v1/audit", params={"event": "candidate_status"}).json()["items"]]
    assert any("approval revoked" in m for m in msgs)


def test_skip_and_exclude_are_never_executed_in_auto(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.ELIGIBLE, "ccc": D.WAITING})
    h.scan()
    by = {c["hash"]: c["id"] for c in h.candidates()}
    assert h.post(f"/api/v1/candidates/{by['aaa']}/skip").json()["candidate"]["status"] == "skipped"
    assert h.post(f"/api/v1/candidates/{by['bbb']}/exclude").json()["candidate"]["status"] == "excluded"
    ex = h.client.get("/api/v1/exclusions").json()
    assert [(e["kind"], e["value"]) for e in ex] == [("hash", "bbb")]
    assert h.post(f"/api/v1/candidates/{by['aaa']}/approve").status_code == 409
    h.set_mode("auto")
    h.scan()
    assert _calls(h, cid) == []
    # reset an exclusion removes the hash exclusion; the next run acts on it
    assert h.post(f"/api/v1/candidates/{by['bbb']}/reset").json()["candidate"]["status"] == "waiting"
    assert h.client.get("/api/v1/exclusions").json() == []
    h.scan()
    assert _calls(h, cid) == [("remove", "bbb", {"delete_data": True})]
    assert h.post(f"/api/v1/candidates/{by['ccc']}/reset").status_code == 409


def test_bulk_and_errors(h: Harness) -> None:
    _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.WAITING})
    h.set_mode("manual")
    h.scan()
    by = {c["hash"]: c["id"] for c in h.candidates()}
    r = h.post("/api/v1/candidates/bulk", {"ids": [by["aaa"], by["bbb"], 9999], "verb": "approve"}).json()
    assert r["updated"] == [by["aaa"]]
    assert {e["id"]: e["code"] for e in r["errors"]} == {by["bbb"]: "conflict", 9999: "not_found"}
    h.wait()
    assert r["apply_run_id"] is not None


def test_not_superseded_and_gone(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.WAITING, "bbb": D.WAITING})
    h.scan()
    del h.engine.decisions["aaa"]
    h.world.clients[cid].torrents.pop("bbb")
    h.scan()
    st = {c["hash"]: c["status"] for c in h.candidates()}
    assert st == {"aaa": "not_superseded", "bbb": "gone"}


def test_run_conflict_and_failed_engine(h: Harness) -> None:
    h.add_sources()
    mgr = h.client.app.state.runs
    mgr._running_id = 12345  # simulate a run in progress
    r = h.post("/api/v1/runs", {})
    assert r.status_code == 409 and r.json()["error"]["details"] == {"run_id": 12345}
    mgr._running_id = None

    def boom(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise NotImplementedError("engine.detect")

    h.engine.detect = boom
    run = h.scan()
    assert run["status"] == "failed" and "not implemented" in run["error"]
    runs = h.client.get("/api/v1/runs").json()
    assert runs["total"] == 1 and runs["items"][0]["id"] == run["id"]


def test_pagination_and_audit_filters(h: Harness) -> None:
    _setup(h, {"aaa": D.WAITING, "bbb": D.WAITING, "ccc": D.WAITING})
    h.scan()
    p = h.client.get("/api/v1/candidates", params={"page": 2, "page_size": 2}).json()
    assert p["total"] == 3 and len(p["items"]) == 1 and p["page"] == 2
    assert h.client.get("/api/v1/candidates", params={"status": ["waiting", "kept"]}).json()["total"] == 3
    assert h.client.get("/api/v1/candidates", params={"q": "torrent-a"}).json()["total"] == 1
    assert h.client.get("/api/v1/candidates", params={"q": "%"}).json()["total"] == 0
    a = h.client.get("/api/v1/audit", params={"hash": "AAA"}).json()
    assert a["total"] >= 1 and all(x["hash"] == "aaa" for x in a["items"])


def test_next_run_at_when_the_scheduler_runs(env) -> None:  # noqa: ANN001
    from fastapi.testclient import TestClient

    from arrjanitor.app import create_app

    from .conftest import setup_admin

    with TestClient(create_app(env.model_copy(update={"scheduler": True})), base_url="http://127.0.0.1") as cl:
        csrf = {"X-CSRF-Token": setup_admin(cl)["csrf_token"]}
        assert cl.get("/api/v1/dashboard").json()["next_run_at"] is None  # no sources yet: nothing scheduled
        for url, body in (
            ("/api/v1/instances", {"name": "tv", "kind": "sonarr", "url": "http://127.0.0.1:18989", "api_key": "k1"}),
            ("/api/v1/download-clients", {"name": "d", "kind": "deluge", "url": "http://127.0.0.1:1", "password": "p"}),
        ):
            assert cl.post(url, json=body, headers=csrf).status_code == 201
        assert cl.get("/api/v1/dashboard").json()["next_run_at"] is not None
        assert cl.patch("/api/v1/settings", json={"scheduler_enabled": False}, headers=csrf).status_code == 200
        assert cl.get("/api/v1/dashboard").json()["next_run_at"] is None


def test_mode_change_replans_the_queue_without_a_scan(h: Harness) -> None:
    cid = _setup(h, {"aaa": D.ELIGIBLE, "bbb": D.ELIGIBLE, "ccc": D.WAITING})
    assert h.patch("/api/v1/settings", {"max_actions_per_run": 0}).status_code == 200  # approvals never execute
    h.scan()

    def status() -> dict[str, str]:
        return {x["hash"]: x["status"] for x in h.candidates()}

    assert status() == {"aaa": "eligible", "bbb": "eligible", "ccc": "waiting"}
    runs_before = h.client.get("/api/v1/runs").json()["total"]

    h.set_mode("manual")
    assert status() == {"aaa": "pending_approval", "bbb": "pending_approval", "ccc": "waiting"}
    aaa = next(x for x in h.candidates() if x["hash"] == "aaa")
    assert h.post(f"/api/v1/candidates/{aaa['id']}/approve").status_code == 200
    h.wait()
    assert status()["aaa"] == "approved"
    runs_before += 1  # the apply run started by the approval

    h.set_mode("report")  # report clears approvals
    assert status() == {"aaa": "eligible", "bbb": "eligible", "ccc": "waiting"}
    h.set_mode("manual")
    assert status()["aaa"] == "pending_approval"  # the old approval does not come back
    h.set_mode("auto")  # nothing stays misleadingly "pending approval"
    assert status() == {"aaa": "eligible", "bbb": "eligible", "ccc": "waiting"}
    assert h.client.get("/api/v1/runs").json()["total"] == runs_before  # no scan was needed
    assert _calls(h, cid) == []  # a mode change never executes anything
    notes = [n["message"] for n in h.client.get("/api/v1/audit", params={"event": "candidate_status"}).json()["items"]]
    assert any(m.startswith("mode changed to manual: 2 candidate(s) re-planned") for m in notes)


def test_status_on_mode_change_table() -> None:
    from arrjanitor.api.schemas import CandidateStatus as S
    from arrjanitor.contracts.models import Mode
    from arrjanitor.services.lifecycle import status_on_mode_change as f

    for st in S:
        expected = {
            Mode.MANUAL: S.PENDING_APPROVAL if st is S.ELIGIBLE else st,
            Mode.AUTO: S.ELIGIBLE if st in (S.PENDING_APPROVAL, S.APPROVED) else st,
            Mode.REPORT: S.ELIGIBLE if st in (S.PENDING_APPROVAL, S.APPROVED) else st,
        }
        for mode, want in expected.items():
            assert f(st, mode) is want, (st, mode)


def test_a_run_shown_finished_has_freed_the_slot(h: Harness, monkeypatch) -> None:  # noqa: ANN001
    """POST /runs right after GET /runs/{id} reads the run finished is accepted, even when the run thread still has
    work to do after its last commit (simulated here by a pause)."""
    import time as _time

    from arrjanitor.services.runner import RunManager

    h.add_sources()
    real_run = RunManager._run

    def slow_tail(self, run_id):  # noqa: ANN001, ANN202
        real_run(self, run_id)
        _time.sleep(0.5)

    monkeypatch.setattr(RunManager, "_run", slow_tail)
    r = h.post("/api/v1/runs", {"dry_run": True})
    assert r.status_code == 202
    run_id = r.json()["id"]
    deadline = _time.monotonic() + 10
    while h.client.get(f"/api/v1/runs/{run_id}").json()["status"] == "running":
        assert _time.monotonic() < deadline
        _time.sleep(0.01)
    again = h.post("/api/v1/runs", {"dry_run": True})
    assert again.status_code == 202, again.text
    h.wait()
