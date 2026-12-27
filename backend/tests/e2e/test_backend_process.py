"""E2E: the real server process on its own (no mocks needed): first run, auth, restart keeps state."""

from __future__ import annotations

import httpx

from .harness import ADMIN, Api, BackendProcess


def test_first_run_auth_and_restart_keeps_state(tmp_path):
    cfg = tmp_path / "config"
    proc = BackendProcess(cfg).start()
    try:
        assert httpx.get(f"{proc.base_url}/api/v1/health").json()["status"] == "ok"
        api = Api(proc.base_url)
        # protected endpoints refuse everything before setup
        r = api.http.get("/settings")
        assert r.status_code == 401 and r.json()["error"]["code"] == "setup_required"
        key = api.bootstrap(proc.setup_token())
        assert len(key) >= 32
        api.post("/auth/setup", {**ADMIN, "setup_token": "x" * 32}, expect=409)  # setup is one-time
        bad = httpx.get(f"{proc.base_url}/api/v1/settings", headers={"X-Api-Key": "wrong"})
        assert bad.status_code == 401
        qs = httpx.get(f"{proc.base_url}/api/v1/settings", params={"apikey": key})
        assert qs.status_code == 401  # query-string keys are not accepted
        api.patch("/settings", {"scan_interval_minutes": 45})
        api.close()
    finally:
        proc.stop()
    assert (cfg / "arrjanitor.db").is_file()

    proc2 = BackendProcess(cfg, port=proc.port).start()
    try:
        api2 = Api(proc2.base_url)
        assert api2.get("/auth/state")["setup_required"] is False
        api2.api_key = key
        assert api2.get("/settings")["scan_interval_minutes"] == 45
        api2.close()
    finally:
        proc2.stop()
    assert key not in proc2.log_text() and ADMIN["password"] not in proc.log_text() + proc2.log_text()
