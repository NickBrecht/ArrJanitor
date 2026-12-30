"""Security hardening: setup token (F1), Host allow-list (F2), file modes (F4), headers (F5), key logging (F6)."""

from __future__ import annotations

import logging
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from arrjanitor import __main__ as main_module
from arrjanitor.api.middleware import host_allowed, host_name
from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig
from arrjanitor.fsperms import harden_config_dir
from arrjanitor.logging_setup import RedactingFilter

from .conftest import ADMIN, Harness

LOCAL = "http://127.0.0.1"


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


# ------------------------------------------------------------------------------------------- F1 setup token


def test_setup_requires_the_one_time_token(env: EnvConfig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    with TestClient(create_app(env), base_url=LOCAL) as c:
        token = c.app.state.setup_token
        path = env.setup_token_path
        assert token and path.read_text().strip() == token and _mode(path) == 0o600
        line = next(r for r in caplog.records if r.getMessage().startswith("Setup token: "))
        assert RedactingFilter().filter(line) and token in line.getMessage()  # not masked by the redaction filter

        assert c.post("/api/v1/auth/setup", json=ADMIN).status_code == 422  # field is required
        bad = c.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": "x" * 32})
        assert bad.status_code == 401 and bad.json()["error"]["code"] == "setup_token_invalid"
        assert c.get("/api/v1/auth/state").json()["setup_required"] is True

        ok = c.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": f" {token} "})
        assert ok.status_code == 201
        assert not path.exists() and c.app.state.setup_token is None
        again = c.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": token})
        assert again.status_code == 409


def test_setup_token_survives_restart_until_used(env: EnvConfig) -> None:
    with TestClient(create_app(env), base_url=LOCAL) as c:
        first = c.app.state.setup_token
    with TestClient(create_app(env), base_url=LOCAL) as c:
        assert c.app.state.setup_token == first  # the token from the earlier log line still works
        assert c.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": first}).status_code == 201
    with TestClient(create_app(env), base_url=LOCAL) as c:
        assert c.app.state.setup_token is None and not env.setup_token_path.exists()


def test_corrupt_token_file_is_replaced(env: EnvConfig) -> None:
    env.config_dir.mkdir(parents=True)
    env.setup_token_path.write_text("short\n")
    with TestClient(create_app(env), base_url=LOCAL) as c:
        token = c.app.state.setup_token
        assert token != "short" and len(token) >= 32
        assert env.setup_token_path.read_text().strip() == token


def test_wrong_setup_tokens_are_rate_limited(env: EnvConfig) -> None:
    with TestClient(create_app(env), base_url=LOCAL) as c:
        codes = [
            c.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": f"wrong{i}"}).status_code for i in range(11)
        ]
        assert codes[:10] == [401] * 10 and codes[10] == 429
        token = c.app.state.setup_token  # even the right token waits out the window
        assert c.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": token}).status_code == 429


# ------------------------------------------------------------------------------------------- F2 Host header


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("127.0.0.1:8484", "127.0.0.1"),
        ("[::1]:8484", "::1"),
        ("[fe80::1]", "fe80::1"),
        ("NAS.Local.", "nas.local"),
        ("nas.local:8484", "nas.local"),
        ("", ""),
    ],
)
def test_host_name_parsing(raw: str, name: str) -> None:
    assert host_name(raw) == name


def test_host_allow_rules() -> None:
    allowed = frozenset({"nas.local", "*.example.org"})
    assert host_allowed("10.0.0.5", frozenset())
    assert host_allowed("::1", frozenset())
    assert host_allowed("localhost", frozenset())
    assert host_allowed("nas.local", allowed)
    assert host_allowed("janitor.example.org", allowed)
    assert not host_allowed("example.org", allowed)  # the wildcard needs a subdomain
    assert not host_allowed("evilexample.org", allowed)
    assert not host_allowed("attacker.example", allowed)
    assert not host_allowed("", allowed)
    assert host_allowed("anything", None)  # ARRJANITOR_ALLOWED_HOSTS=*


def test_foreign_host_rejected_by_default(client: TestClient) -> None:
    r = client.get("/api/v1/auth/state", headers={"Host": "attacker.example"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_host"
    assert r.headers["x-frame-options"] == "DENY"
    setup = client.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": "x"}, headers={"Host": "rebind.example"})
    assert setup.status_code == 400
    assert client.get("/api/v1/health", headers={"Host": "localhost:8484"}).status_code == 200
    assert client.get("/api/v1/health", headers={"Host": "[::1]:8484"}).status_code == 200


def test_rejected_host_gets_a_readable_page_in_browsers(client: TestClient) -> None:
    r = client.get("/", headers={"Host": "tower.local", "Accept": "text/html,application/xhtml+xml"})
    assert r.status_code == 400 and r.headers["content-type"].startswith("text/html")
    assert "ARRJANITOR_ALLOWED_HOSTS" in r.text and "<script" not in r.text and "style" not in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]
    api = client.get("/api/v1/health", headers={"Host": "tower.local", "Accept": "application/json"})
    assert api.json()["error"]["code"] == "invalid_host"


def test_allowed_hosts_setting(env: EnvConfig) -> None:
    env = env.model_copy(update={"allowed_hosts": "nas.local, *.example.org"})
    with TestClient(create_app(env), base_url="http://nas.local") as c:
        assert c.get("/api/v1/health").status_code == 200
        assert c.get("/api/v1/health", headers={"Host": "janitor.example.org"}).status_code == 200
        assert c.get("/api/v1/health", headers={"Host": "other.local"}).status_code == 400
    star = env.model_copy(update={"allowed_hosts": "*"})
    assert star.allowed_host_names() is None
    with TestClient(create_app(star), base_url="http://whatever.example") as c:
        assert c.get("/api/v1/health").status_code == 200


# ------------------------------------------------------------------------------------------- F4 file modes


def test_config_files_are_owner_only(env: EnvConfig) -> None:
    with TestClient(create_app(env), base_url=LOCAL) as c:
        assert c.get("/api/v1/health").status_code == 200
        db_files = [p for p in env.config_dir.iterdir() if p.name.startswith("arrjanitor.db")]
        assert db_files
        for p in [*db_files, env.setup_token_path]:
            assert _mode(p) == 0o600, p


def test_existing_world_readable_files_are_tightened(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    (cfg / "logs").mkdir(parents=True)
    (cfg / "backups").mkdir()
    files = [cfg / "arrjanitor.db", cfg / "arrjanitor.db-wal", cfg / "logs" / "a.log", cfg / "backups" / "a.db"]
    for f in files:
        f.write_text("x")
        f.chmod(0o644)
    (cfg / "logs").chmod(0o755)
    other = cfg / "notes.txt"
    other.write_text("x")
    other.chmod(0o644)
    harden_config_dir(cfg)
    assert all(_mode(f) == 0o600 for f in files)
    assert _mode(cfg / "logs") == 0o700 and _mode(cfg / "backups") == 0o700
    assert _mode(other) == 0o644  # not ours: left alone
    new = cfg / "logs" / "new.log"  # umask is 077 from now on
    new.write_text("x")
    assert _mode(new) == 0o600


def test_main_hardens_before_logging_and_hides_server_header(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(main_module, "configure", lambda level, log_dir, **_: seen.setdefault("configure", log_dir))
    monkeypatch.setattr(main_module, "harden_config_dir", lambda d: seen.setdefault("harden", d))
    monkeypatch.setattr(main_module.uvicorn, "run", lambda *a, **kw: seen.setdefault("run", kw))
    env = EnvConfig(config_dir=tmp_path / "c")
    monkeypatch.setattr(main_module, "get_env_config", lambda: env)
    main_module.main([])
    assert list(seen) == ["harden", "configure", "run"]
    assert seen["run"]["server_header"] is False and seen["run"]["proxy_headers"] is False


# ------------------------------------------------------------------------------------------- F5 headers


def test_security_headers_on_api_errors_and_spa(env: EnvConfig, tmp_path: Path) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>spa</html>")
    with TestClient(create_app(env.model_copy(update={"static_dir": static})), base_url=LOCAL) as c:
        for r in (c.get("/api/v1/health"), c.get("/api/v1/settings"), c.get("/"), c.get("/api/v1/nope")):
            assert r.headers["x-frame-options"] == "DENY"
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["referrer-policy"] == "no-referrer"
            assert r.headers["cross-origin-opener-policy"] == "same-origin"
            csp = r.headers["content-security-policy"]
            assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
            assert "server" not in r.headers
        docs = c.get("/api/v1/docs")  # N2: self-hosted, script-free, same strict CSP
        assert docs.status_code == 200 and "<script" not in docs.text and "style=" not in docs.text
        assert docs.headers["content-security-policy"] == r.headers["content-security-policy"]
        assert "/api/v1/candidates" in docs.text and 'href="openapi.json"' in docs.text
        assert "http" not in docs.text.split("<body>")[0].replace('charset="utf-8"', "")  # no external assets
        assert c.get("/api/v1/docs/style.css").headers["content-type"].startswith("text/css")


# ------------------------------------------------------------------------------------------- F6 key logging


def test_bad_api_keys_logged_once_per_interval(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="arrjanitor.auth")
    codes = [h.client.get("/api/v1/settings", headers={"X-Api-Key": f"guess-{i}"}).status_code for i in range(30)]
    assert codes == [401] * 30
    lines = [r.getMessage() for r in caplog.records if "X-Api-Key" in r.getMessage()]
    assert len(lines) == 1 and "testclient" in lines[0]  # TestClient's client address
    assert not any("guess-" in r.getMessage() for r in caplog.records)
    h.client.app.state.api_key_failures._last = float("-inf")  # interval elapsed
    h.client.get("/api/v1/settings", headers={"X-Api-Key": "guess-x"})
    lines = [r.getMessage() for r in caplog.records if "X-Api-Key" in r.getMessage()]
    assert len(lines) == 2 and "(29 more rejected since the last message)" in lines[1]
