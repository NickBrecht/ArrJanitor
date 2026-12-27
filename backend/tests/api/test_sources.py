from __future__ import annotations

from .conftest import Harness

SONARR = {"name": "tv", "kind": "sonarr", "url": "http://127.0.0.1:18989/", "api_key": "sonarr-secret-key"}
MASK = "********"


def test_instance_crud_and_masking(h: Harness) -> None:
    r = h.post("/api/v1/instances", SONARR)
    assert r.status_code == 201
    inst = r.json()
    assert inst["api_key"] == MASK and inst["url"] == "http://127.0.0.1:18989"
    assert h.post("/api/v1/instances", SONARR).json()["error"]["code"] == "conflict"
    iid = inst["id"]
    # same-origin change keeps the stored key; MASK means unchanged
    r = h.patch(f"/api/v1/instances/{iid}", {"url": "http://127.0.0.1:18989/sonarr", "api_key": MASK})
    assert r.status_code == 200 and r.json()["url"] == "http://127.0.0.1:18989/sonarr"
    # origin change without re-entering the key is refused (secret exfiltration guard)
    r = h.patch(f"/api/v1/instances/{iid}", {"url": "http://10.9.9.9:8989"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    r = h.patch(f"/api/v1/instances/{iid}", {"url": "http://127.0.0.2:8989", "api_key": "new-key"})
    assert r.status_code == 200
    assert h.patch(f"/api/v1/instances/{iid}", {"enabled": False}).json()["enabled"] is False
    assert [i["name"] for i in h.client.get("/api/v1/instances").json()] == ["tv"]
    assert h.delete(f"/api/v1/instances/{iid}").status_code == 204
    assert h.client.get(f"/api/v1/instances/{iid}").status_code == 404
    # no secret ever appears in any response or the audit log
    texts = [h.client.get(u).text for u in ("/api/v1/instances", "/api/v1/audit?page_size=500")]
    assert not any("sonarr-secret-key" in t or "new-key" in t for t in texts)


def test_instance_url_validation(h: Harness) -> None:
    for url in ("http://user:pw@127.0.0.1", "http://169.254.169.254", "http://127.0.0.1/?apikey=1"):
        r = h.post("/api/v1/instances", {**SONARR, "url": url})
        assert r.status_code == 422, url
        assert r.json()["error"]["details"][0]["loc"] == ["body", "url"]
        assert "pw" not in r.text
    assert h.post("/api/v1/instances", {**SONARR, "api_key": MASK}).json()["error"]["code"] == "secret_required"


def test_instance_connection_tests(h: Harness) -> None:
    iid = h.post("/api/v1/instances", SONARR).json()["id"]
    r = h.post(f"/api/v1/instances/{iid}/test")
    assert r.json() == {"ok": True, "message": "ok", "version": "fake"}
    # unsaved form with MASK + id + same origin uses the stored key
    r = h.post("/api/v1/instances/test", {**SONARR, "api_key": MASK, "id": iid})
    assert r.json()["ok"] is True
    assert h.world.seen_arr_configs[-1].api_key == "sonarr-secret-key"
    # MASK against another origin is refused before anything is contacted
    n = len(h.world.seen_arr_configs)
    r = h.post("/api/v1/instances/test", {**SONARR, "url": "http://127.0.0.9:1", "api_key": MASK, "id": iid})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    assert len(h.world.seen_arr_configs) == n
    # names that resolve to link-local are refused at use time
    h.world.blocked_targets.add("evil.example")
    r = h.post("/api/v1/instances/test", {**SONARR, "url": "http://evil.example"})
    assert r.json()["ok"] is False and "blocked" in r.json()["message"]


def test_failing_test_reports_sanitized_message(h: Harness) -> None:
    from arrjanitor.contracts.errors import AuthenticationError

    iid = h.post("/api/v1/instances", SONARR).json()["id"]
    h.world.arr_fail[iid] = AuthenticationError("401 from Sonarr 'tv'")
    assert h.post(f"/api/v1/instances/{iid}/test").json() == {
        "ok": False,
        "message": "401 from Sonarr 'tv'",
        "version": None,
    }


def test_download_client_crud(h: Harness) -> None:
    body = {"name": "deluge", "kind": "deluge", "url": "http://127.0.0.1:18112", "password": "deluge-secret-pw"}
    c = h.post("/api/v1/download-clients", body).json()
    assert c["password"] == MASK and c["username"] is None
    cid = c["id"]
    assert (
        h.patch(f"/api/v1/download-clients/{cid}", {"url": "http://127.0.0.3:8112"}).json()["error"]["code"]
        == "secret_required"
    )
    assert h.patch(f"/api/v1/download-clients/{cid}", {"password": ""}).json()["password"] is None
    # without a stored password, origin changes are fine
    assert h.patch(f"/api/v1/download-clients/{cid}", {"url": "http://127.0.0.3:8112"}).status_code == 200
    q = h.post(
        "/api/v1/download-clients",
        {
            "name": "qb",
            "kind": "qbittorrent",
            "url": "http://127.0.0.1:18080",
            "username": "admin",
            "password": "qb-pw",
        },
    ).json()
    assert h.post(f"/api/v1/download-clients/{q['id']}/test").json()["ok"] is True
    assert h.world.seen_client_configs[-1].password == "qb-pw"
    assert "qb-pw" not in h.client.get("/api/v1/download-clients").text
    assert h.delete(f"/api/v1/download-clients/{cid}").status_code == 204
