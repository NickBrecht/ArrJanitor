from __future__ import annotations

from .conftest import Harness

RULE = {"name": "PTP", "tracker_patterns": ["Passthepopcorn.me"], "min_seed_time_hours": 240, "grace_hours": 24}


def test_default_rule_constraints(h: Harness) -> None:
    rules = h.client.get("/api/v1/rules").json()
    assert len(rules) == 1 and rules[0]["is_default"]
    did = rules[0]["id"]
    assert h.patch(f"/api/v1/rules/{did}", {"enabled": False}).status_code == 409
    assert h.patch(f"/api/v1/rules/{did}", {"tracker_patterns": ["x.org"]}).status_code == 409
    assert h.delete(f"/api/v1/rules/{did}").status_code == 409
    r = h.patch(f"/api/v1/rules/{did}", {"min_ratio": None, "grace_hours": 12})
    assert r.status_code == 200 and r.json()["min_ratio"] is None and r.json()["grace_hours"] == 12


def test_rule_crud_and_order(h: Harness) -> None:
    a = h.post("/api/v1/rules", {**RULE, "priority": 50}).json()
    assert a["tracker_patterns"] == ["passthepopcorn.me"]
    b = h.post("/api/v1/rules", {**RULE, "name": "BTN", "tracker_patterns": ["*.broadcasthe.net"], "priority": 10})
    assert b.status_code == 201
    assert [r["name"] for r in h.client.get("/api/v1/rules").json()] == ["BTN", "PTP", "Default"]
    assert h.post("/api/v1/rules", RULE).status_code == 409
    assert h.post("/api/v1/rules", {**RULE, "name": "x", "tracker_patterns": []}).status_code == 422
    assert h.post("/api/v1/rules", {**RULE, "name": "x", "tracker_patterns": ["http://bad/"]}).status_code == 422
    r = h.post("/api/v1/rules", {**RULE, "name": "t", "action": "tag"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "action_tag"]
    assert h.patch(f"/api/v1/rules/{a['id']}", {"tracker_patterns": []}).status_code == 422
    assert h.delete(f"/api/v1/rules/{a['id']}").status_code == 204


def test_exclusions(h: Harness) -> None:
    r = h.post("/api/v1/exclusions", {"kind": "label", "value": " Keep "})
    assert r.status_code == 201 and r.json()["value"] == "keep"
    assert h.post("/api/v1/exclusions", {"kind": "label", "value": "KEEP"}).status_code == 409
    assert len(h.client.get("/api/v1/exclusions").json()) == 1
    assert h.delete(f"/api/v1/exclusions/{r.json()['id']}").status_code == 204
