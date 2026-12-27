"""Release-candidate checks (2.0.0-rc.1): offline password reset while the server runs, and actionable
Test messages for a service of the wrong type, end to end through the REST API.

The container variant of the reset (``docker exec -u PUID:PGID``, root refused) is in ``docker/smoke-test.sh``.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any

import httpx

from .harness import ADMIN, Api, BackendProcess

NEW_PW = "rc1 new correct horse"


def reset(backend: BackendProcess, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ARRJANITOR_")}
    env["ARRJANITOR_CONFIG_DIR"] = str(backend.config_dir)
    return subprocess.run(  # noqa: S603 - fixed argv, our own interpreter and package
        [sys.executable, "-m", "arrjanitor", "reset-password", *args],
        input=stdin,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def login(backend: BackendProcess, password: str) -> httpx.Response:
    return httpx.post(
        f"{backend.base_url}/api/v1/auth/login", json={"username": ADMIN["username"], "password": password}, timeout=10
    )


def test_reset_password_while_the_server_runs(backend: BackendProcess, api: Api) -> None:
    # a logged-in browser session before the reset
    browser = httpx.Client(base_url=f"{backend.base_url}/api/v1", timeout=10)
    assert browser.post("/auth/login", json=ADMIN).status_code == 200
    assert browser.get("/auth/state").json()["authenticated"] is True

    # refused inputs change nothing
    short = reset(backend, "--password-stdin", stdin="short\n")
    assert short.returncode == 1 and "8 to 256 characters" in short.stderr, short
    wrong_user = reset(backend, "--password-stdin", "--username", "nobody", stdin=NEW_PW + "\n")
    assert wrong_user.returncode == 1 and "nobody" in wrong_user.stderr, wrong_user
    assert login(backend, ADMIN["password"]).status_code == 200

    ok = reset(backend, "--password-stdin", stdin=NEW_PW + "\n")
    assert ok.returncode == 0, ok
    assert "Password changed for 'admin'" in ok.stdout and "session(s) ended" in ok.stdout, ok.stdout
    assert NEW_PW not in ok.stdout + ok.stderr

    # every browser is logged out; the old password no longer works, the new one does; API keys keep working
    assert browser.get("/auth/state").json()["authenticated"] is False
    assert login(backend, ADMIN["password"]).status_code == 401
    assert login(backend, NEW_PW).status_code == 200
    assert api.get("/settings")["mode"] == "report"

    # audited, and the password never reaches a log
    entries = api.page("/audit")
    assert any("password" in (e.get("message") or "").lower() for e in entries), [e.get("message") for e in entries]
    assert NEW_PW not in backend.log_text()
    browser.close()


def test_reset_password_before_setup_points_to_the_setup_token(backend: BackendProcess) -> None:
    res = reset(backend, "--password-stdin", stdin=NEW_PW + "\n")
    assert res.returncode == 1 and "setup" in res.stderr.lower(), res


def _test(api: Api, kind_path: str, body: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = api.post(f"/{kind_path}/test", body)
    return out


def test_wrong_app_and_wrong_port_test_messages(mocks_mod: Any, api: Api) -> None:
    w = mocks_mod.MockWorld()
    son = w.add_instance("sonarr", "sonarr")
    rad = w.add_instance("radarr", "radarr")
    w.add_client("deluge", "deluge")
    with mocks_mod.start_mocks(w, names=("sonarr", "radarr", "deluge")) as m:
        # Sonarr type, Radarr's address and key: names the real app and the usual port
        res = _test(api, "instances", {"kind": "sonarr", "name": "s", "url": m.url("radarr"), "api_key": rad.api_key})
        assert res["ok"] is False, res
        assert "this URL is Radarr, not Sonarr" in res["message"] and "8989" in res["message"], res
        assert rad.api_key not in res["message"]

        # and the reverse, saved first, then the saved-instance Test
        body = {"kind": "radarr", "name": "r", "url": m.url("sonarr"), "api_key": son.api_key}
        iid = api.post("/instances", body, expect=201)["id"]
        res = api.post(f"/instances/{iid}/test")
        assert res["ok"] is False and "this URL is Sonarr, not Radarr" in res["message"], res

        # Sonarr pointed at the Deluge Web UI: no Sonarr API there, with a bracketed technical code
        res = _test(api, "instances", {"kind": "sonarr", "name": "s", "url": m.url("deluge"), "api_key": son.api_key})
        assert res["ok"] is False, res
        assert re.search(r"\[[^\]]+\]$", res["message"]), res
        assert son.api_key not in res["message"]

        # the right type still passes
        res = _test(api, "instances", {"kind": "sonarr", "name": "s", "url": m.url("sonarr"), "api_key": son.api_key})
        assert res["ok"] is True, res
        # Test sends only reads to the arr mocks
        assert all(r["method"] == "GET" for r in m.requests("radarr") + m.requests("sonarr")), "non-GET to an arr"
