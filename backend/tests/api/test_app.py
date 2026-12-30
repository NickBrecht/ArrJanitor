from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig

MASK = "********"


def test_health_no_auth(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_openapi_served(client: TestClient) -> None:
    r = client.get("/api/v1/openapi.json")
    assert r.status_code == 200
    assert "/api/v1/candidates" in r.json()["paths"]
    assert client.get("/api/v1/docs").status_code == 200


def test_db_created_and_seeded(client: TestClient, env: EnvConfig) -> None:
    con = sqlite3.connect(env.db_path)
    try:
        assert con.execute("select version_num from alembic_version").fetchone() == ("0012",)
        assert con.execute("select count(*) from rule where is_default = 1").fetchone() == (1,)
        assert con.execute("select value from settings where key='mode'").fetchone() == ('"report"',)
    finally:
        con.close()


def test_restart_is_idempotent(env: EnvConfig) -> None:
    for _ in range(2):
        with TestClient(create_app(env), base_url="http://127.0.0.1") as c:
            assert c.get("/api/v1/health").status_code == 200
    con = sqlite3.connect(env.db_path)
    assert con.execute("select count(*) from rule").fetchone() == (1,)
    con.close()


def test_setup_required_flow(client: TestClient) -> None:
    state = client.get("/api/v1/auth/state").json()
    assert state["setup_required"] is True and state["authenticated"] is False
    r = client.get("/api/v1/settings")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "setup_required"


def test_setup_login_logout(client: TestClient, admin: dict) -> None:
    again = {"username": "x", "password": "12345678", "setup_token": "x"}
    assert client.post("/api/v1/auth/setup", json=again).status_code == 409
    state = client.get("/api/v1/auth/state").json()
    assert state["authenticated"] and state["username"] == "admin" and state["csrf_token"] == admin["csrf_token"]
    csrf = {"X-CSRF-Token": admin["csrf_token"]}
    assert client.post("/api/v1/auth/logout", headers=csrf).status_code == 204
    assert client.get("/api/v1/settings").json()["error"]["code"] == "unauthorized"
    bad = client.post("/api/v1/auth/login", json={"username": "admin", "password": "nope"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "unauthorized"
    ok = client.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse 1"})
    assert ok.status_code == 200
    assert client.get("/api/v1/settings").status_code == 200


def test_csrf_required_for_cookie_writes(client: TestClient, admin: dict) -> None:
    r = client.patch("/api/v1/settings", json={"mode": "manual"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    r = client.patch("/api/v1/settings", json={"mode": "manual"}, headers={"X-CSRF-Token": admin["csrf_token"]})
    assert r.status_code == 200 and r.json()["mode"] == "manual"


def test_api_key_masked_and_usable(client: TestClient, admin: dict) -> None:
    settings = client.get("/api/v1/settings").json()
    assert settings["api_key"] == MASK
    key = client.post("/api/v1/settings/api-key/regenerate", headers={"X-CSRF-Token": admin["csrf_token"]}).json()[
        "api_key"
    ]
    assert len(key) == 32
    client.cookies.clear()
    assert client.get("/api/v1/settings", headers={"X-Api-Key": key}).status_code == 200
    # API key requests need no CSRF token
    assert (
        client.patch("/api/v1/settings", json={"max_actions_per_run": 3}, headers={"X-Api-Key": key}).json()[
            "max_actions_per_run"
        ]
        == 3
    )
    assert client.get("/api/v1/settings", headers={"X-Api-Key": "wrong"}).status_code == 401
    assert key not in client.get("/api/v1/settings", headers={"X-Api-Key": key}).text


def test_error_envelopes(client: TestClient, admin: dict) -> None:
    csrf = {"X-CSRF-Token": admin["csrf_token"]}
    r = client.get("/api/v1/instances/999")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = client.patch("/api/v1/settings", json={"scan_interval_minutes": 1}, headers=csrf)
    assert r.status_code == 422
    body = r.json()["error"]
    assert body["code"] == "validation_error" and body["details"][0]["loc"][-1] == "scan_interval_minutes"
    r = client.get("/api/v1/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_secret_not_echoed_in_validation_error(client: TestClient, admin: dict) -> None:
    r = client.post(
        "/api/v1/instances",
        json={"name": "tv", "kind": "sonarr", "url": "not-a-url", "api_key": "supersecretkey"},
        headers={"X-CSRF-Token": admin["csrf_token"]},
    )
    assert r.status_code == 422
    assert "supersecretkey" not in r.text


def test_login_rate_limited(client: TestClient, admin: dict) -> None:
    client.cookies.clear()
    codes = [
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "bad"}).status_code for _ in range(11)
    ]
    assert codes[:10] == [401] * 10 and codes[10] == 429


def test_spa_served_when_static_dir_set(env: EnvConfig, tmp_path) -> None:  # noqa: ANN001
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>spa</html>")
    (static / "assets" / "app.js").write_text("console.log(1)")
    env = env.model_copy(update={"static_dir": static})
    with TestClient(create_app(env), base_url="http://127.0.0.1") as c:
        assert c.get("/").text == "<html>spa</html>"
        assert c.get("/candidates/12").text == "<html>spa</html>"  # client-side route
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert c.get("/api/v1/health").json()["status"] == "ok"
        r = c.get("/api/v1/does-not-exist")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
        assert c.get("/../../etc/passwd").text == "<html>spa</html>"


def test_upgrade_from_0001_backs_up_and_migrates(env: EnvConfig) -> None:
    from alembic import command

    from arrjanitor.db.session import alembic_config, make_engine, migrate

    eng = make_engine(env.db_path)
    command.upgrade(alembic_config(eng), "0001")
    with eng.begin() as conn:
        conn.exec_driver_sql(
            "insert into download_client (name, kind, url, enabled, verify_tls, timeout_s, created_at, updated_at)"
            " values ('d', 'deluge', 'http://127.0.0.1:1', 1, 1, 30, '2026-01-01', '2026-01-01')"
        )
        conn.exec_driver_sql(
            "insert into candidate (client_id, hash, name, size_bytes, reclaimable_bytes, status, decision,"
            " superseded_at, delete_data, shares_data_with, instance_ids, media, reasons, created_at, updated_at)"
            " values (1, 'aa', 'x', 1, 0, 'waiting', 'waiting', '2026-01-01', 0, '[]', '[]', '[]', '[]',"
            " '2026-01-01', '2026-01-01')"
        )
    assert migrate(eng, backup_dir=env.backup_dir) == "0012"
    backups = list(env.backup_dir.glob("arrjanitor-0001-*.db"))
    assert len(backups) == 1
    con = sqlite3.connect(env.db_path)
    assert con.execute("select shares_data_with_other_clients, action_tag from candidate").fetchone() == ("[]", None)
    assert con.execute("select possible_linked_copies, reclaimable_uncertain from candidate").fetchone() == ("[]", 0)
    assert con.execute("select approval_revoked from candidate").fetchone() == (None,)
    assert con.execute("select cross_seed_parents from candidate").fetchone() == ("[]",)
    assert con.execute("select count(*) from cross_seed_link").fetchone() == (0,)
    assert con.execute("select data_group, group_waiting_for from candidate").fetchone() == ("[]", "[]")
    assert con.execute('select count(*) from audit_log where "group" is not null').fetchone() == (0,)
    assert con.execute("select count(*) from retired_torrent").fetchone() == (0,)
    assert con.execute("select shares_data_with_unread from candidate").fetchone() == ("[]",)
    con.close()


def test_database_newer_than_the_image_is_refused_untouched(env: EnvConfig) -> None:
    """Migration policy (SPEC 3): no downgrades; an unknown (newer) revision fails startup and the data stays."""
    from arrjanitor.db.session import make_engine, migrate

    eng = make_engine(env.db_path)
    assert migrate(eng) == "0012"
    with eng.begin() as conn:
        conn.exec_driver_sql("update alembic_version set version_num = '9999_from_the_future'")
        conn.exec_driver_sql(
            "insert into settings (key, value, updated_at) values ('mode', '\"manual\"', '2026-01-01')"
        )
    with pytest.raises(Exception, match="9999_from_the_future"):
        migrate(eng, backup_dir=env.backup_dir)
    with eng.connect() as conn:
        assert conn.exec_driver_sql("select version_num from alembic_version").scalar() == "9999_from_the_future"
        assert conn.exec_driver_sql("select value from settings where key = 'mode'").scalar() == '"manual"'
