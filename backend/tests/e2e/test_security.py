"""E2E security probes against the real server process (security review F1, F2, F4, F5, F6; SPEC 8.2, 8.6-8.8)."""

from __future__ import annotations

import stat
from pathlib import Path

import httpx
import pytest

from .harness import ADMIN, Api, BackendProcess

CSP_PARTS = ("default-src 'self'", "frame-ancestors 'none'", "base-uri 'none'", "object-src 'none'")


@pytest.fixture
def fresh(tmp_path: Path):
    procs: list[BackendProcess] = []

    def start(**kw) -> BackendProcess:
        p = BackendProcess(tmp_path / f"config{len(procs)}", **kw).start()
        procs.append(p)
        return p

    yield start
    for p in procs:
        p.stop()


def _err(r: httpx.Response) -> str:
    return r.json()["error"]["code"]


# ------------------------------------------------------------------------------------------- F1 setup token


def test_setup_token_required_wrong_rejected_and_rate_limited(fresh):
    proc = fresh()
    url = f"{proc.base_url}/api/v1/auth/setup"
    token = proc.setup_token()
    assert stat.S_IMODE((proc.config_dir / "setup-token").stat().st_mode) == 0o600

    missing = httpx.post(url, json=ADMIN)
    assert missing.status_code == 422
    wrong = httpx.post(url, json={**ADMIN, "setup_token": "0" * len(token)})
    assert wrong.status_code == 401 and _err(wrong) == "setup_token_invalid"
    assert httpx.get(f"{proc.base_url}/api/v1/auth/state").json()["setup_required"] is True

    codes = [httpx.post(url, json={**ADMIN, "setup_token": f"guess{i}"}).status_code for i in range(12)]
    assert 429 in codes, codes  # 10 failures per IP per 5 min (the first wrong one above counts too)
    assert codes[: codes.index(429)] == [401] * codes.index(429)
    # still limited even with the right token: brute force cannot be interleaved with the real one
    assert httpx.post(url, json={**ADMIN, "setup_token": token}).status_code == 429
    assert token not in proc.log_text().replace(f"Setup token: {token}", "")  # logged exactly in that line only


def test_setup_token_consumed_after_setup_and_survives_restart(fresh, tmp_path):
    proc = fresh()
    token = proc.setup_token()
    proc.stop()
    proc2 = fresh()  # different config dir: independent token
    assert proc2.setup_token() != token
    # restart on the same config dir reuses the token (an earlier log line stays valid)
    again = BackendProcess(proc.config_dir).start()
    try:
        assert again.setup_token() == token
        api = Api(again.base_url)
        api.bootstrap(token)
        assert not (again.config_dir / "setup-token").exists(), "token file must be deleted after setup"
        r = httpx.post(f"{again.base_url}/api/v1/auth/setup", json={**ADMIN, "setup_token": token})
        assert r.status_code == 409
        api.close()
    finally:
        again.stop()


# ------------------------------------------------------------------------------------- F2 Host allow-list


HOST_CASES = {
    None: [
        ("127.0.0.1:{port}", True),
        ("localhost:{port}", True),
        ("[::1]:{port}", True),
        ("192.168.1.20:8484", True),
        ("attacker.example", False),
        ("tower.local:8484", False),
    ],
    "tower.local,*.example.org": [
        ("TOWER.local.:8484", True),
        ("aj.example.org", True),
        ("example.org", False),  # *.x matches subdomains only
        ("evil-example.org", False),
        ("attacker.example", False),
    ],
    "*": [("anything.example", True)],
}


@pytest.mark.parametrize("allowed", list(HOST_CASES))
def test_host_header_allow_list(fresh, allowed):
    proc = fresh(extra_env={"ARRJANITOR_ALLOWED_HOSTS": allowed} if allowed else None)
    for host, ok in HOST_CASES[allowed]:
        h = host.format(port=proc.port)
        r = httpx.get(f"{proc.base_url}/api/v1/auth/state", headers={"Host": h})
        if ok:
            assert r.status_code == 200, (h, r.text)
            continue
        assert r.status_code == 400 and _err(r) == "invalid_host", (h, r.status_code, r.text)
        # unauthenticated state-changing endpoints are covered too
        s = httpx.post(f"{proc.base_url}/api/v1/auth/setup", headers={"Host": h}, json={**ADMIN, "setup_token": "x"})
        assert s.status_code == 400, h
    if allowed == "*":
        assert "ARRJANITOR_ALLOWED_HOSTS" in proc.log_text()


# ----------------------------------------------------------------------------------- F5 security headers


def _check_headers(r: httpx.Response, *, docs: bool = False) -> None:
    h = r.headers
    csp = h.get("content-security-policy", "")
    for part in CSP_PARTS:
        assert part in csp, (r.url, csp)
    if not docs:
        assert "unsafe-inline" not in csp and "cdn.jsdelivr.net" not in csp, (r.url, csp)
    assert h.get("x-frame-options") == "DENY", r.url
    assert h.get("x-content-type-options") == "nosniff", r.url
    assert h.get("referrer-policy") == "no-referrer", r.url
    assert h.get("cross-origin-opener-policy") == "same-origin", r.url
    assert "server" not in h, (r.url, h.get("server"))


def test_security_headers_on_api_spa_and_errors(fresh, tmp_path):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>t</title><div id=root></div>")
    (static / "assets" / "app.js").write_text("console.log(1)")
    proc = fresh(extra_env={"ARRJANITOR_STATIC_DIR": str(static)})
    b = proc.base_url
    responses = {
        "health": httpx.get(f"{b}/api/v1/health"),
        "spa index": httpx.get(f"{b}/"),
        "spa deep link": httpx.get(f"{b}/candidates/12"),
        "asset": httpx.get(f"{b}/assets/app.js"),
        "401": httpx.get(f"{b}/api/v1/settings"),
        "404 api": httpx.get(f"{b}/api/v1/nope"),
        "422": httpx.post(f"{b}/api/v1/auth/login", content="x", headers={"content-type": "text/plain"}),
        "400 invalid_host": httpx.get(f"{b}/api/v1/health", headers={"Host": "attacker.example"}),
        "openapi": httpx.get(f"{b}/api/v1/openapi.json"),
    }
    expected = {
        "health": 200,
        "spa index": 200,
        "spa deep link": 200,
        "asset": 200,
        "401": 401,
        "404 api": 404,
        "422": 422,
        "400 invalid_host": 400,
        "openapi": 200,
    }
    for name, r in responses.items():
        assert r.status_code == expected[name], (name, r.status_code)
        _check_headers(r)
    assert "text/html" in responses["spa deep link"].headers["content-type"]
    docs = httpx.get(f"{b}/api/v1/docs")
    assert docs.status_code == 200
    _check_headers(docs, docs=True)


# --------------------------------------------------------------------------------------- F4 file modes


def test_config_files_private_whatever_the_umask(fresh):
    proc = fresh(umask=0o000)  # worst case: the container UMASK would make everything world-writable
    api = Api(proc.base_url)
    api.bootstrap(proc.setup_token())
    api.post("/runs", {"dry_run": True}, expect=202)  # writes audit/log lines
    api.close()
    proc.stop()
    _assert_private(proc.config_dir)


def _assert_private(cfg: Path) -> None:
    names = {"arrjanitor.db", "arrjanitor.db-wal", "arrjanitor.db-shm", "setup-token"}
    checked = 0
    for p in cfg.rglob("*"):
        mode = stat.S_IMODE(p.stat().st_mode)
        if p.is_dir() and p.name in {"logs", "backups"}:
            assert mode == 0o700, (p, oct(mode))
            checked += 1
        elif p.is_file() and (p.name in names or p.parent.name in {"logs", "backups"}):
            assert mode == 0o600, (p, oct(mode))
            checked += 1
    assert checked >= 3, f"expected db + logs to exist in {cfg}"


def test_existing_world_readable_files_are_tightened_at_start(fresh, tmp_path):
    proc = fresh()
    proc.stop()
    db = proc.config_dir / "arrjanitor.db"
    db.chmod(0o644)
    again = BackendProcess(proc.config_dir).start()
    again.stop()
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


# ------------------------------------------------------------------------------------- F6 bad API keys logged


def test_rejected_api_keys_logged_once_without_key_material(fresh):
    proc = fresh()
    Api(proc.base_url).bootstrap(proc.setup_token())
    guesses = [f"guess-{i:04d}-abcdefghijklmnop" for i in range(20)]
    for g in guesses:
        assert httpx.get(f"{proc.base_url}/api/v1/settings", headers={"X-Api-Key": g}).status_code == 401
    log = proc.log_text()
    lines = [ln for ln in log.splitlines() if "rejected invalid X-Api-Key" in ln]
    # stdout and the log file both carry it; at most one event per minute
    assert 1 <= len(lines) <= 2, lines
    assert not any(g in log for g in guesses)
