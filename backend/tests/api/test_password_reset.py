"""`arrjanitor reset-password`: offline password reset for a locked-out owner."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from arrjanitor import __main__ as main_module
from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig
from arrjanitor.services import password_reset
from arrjanitor.services.password_reset import ResetError, reset_password

from .conftest import ADMIN, setup_admin

NEW = "a brand new password"


def _login(client: TestClient, password: str) -> int:
    return client.post("/api/v1/auth/login", json={"username": ADMIN["username"], "password": password}).status_code


def _cli(monkeypatch: pytest.MonkeyPatch, env: EnvConfig, stdin: str, *args: str) -> int:
    monkeypatch.setattr(main_module, "get_env_config", lambda: env)
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return main_module.main(["reset-password", "--password-stdin", *args])


def test_reset_sets_password_ends_sessions_and_audits(
    env: EnvConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
        assert client.get("/api/v1/dashboard").status_code == 200
        assert _cli(monkeypatch, env, NEW + "\n") == 0  # while the server runs (SQLite WAL)
        assert "Password changed for 'admin'; 1 session(s) ended" in capsys.readouterr().out
        assert client.get("/api/v1/dashboard").status_code == 401  # the old session is gone
        assert _login(client, ADMIN["password"]) == 401
        assert _login(client, NEW) == 200
        entries = client.get("/api/v1/audit", params={"event": "auth"}).json()["items"]
        cli = [e for e in entries if e["actor"] == "cli"]
        assert len(cli) == 1 and "reset from the command line" in cli[0]["message"]
        assert NEW not in str(entries)


def test_reset_works_after_restart_and_respects_username(env: EnvConfig) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
    with pytest.raises(ResetError, match="no admin account named 'bob'"):
        reset_password(env.config_dir, NEW, "bob")
    assert reset_password(env.config_dir, NEW, "admin").username == "admin"
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        assert _login(client, NEW) == 200


@pytest.mark.parametrize("password", ["short", "x" * 257])
def test_reset_refuses_bad_passwords_and_changes_nothing(env: EnvConfig, password: str) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
        with pytest.raises(ResetError, match="8 to 256 characters"):
            reset_password(env.config_dir, password)
        assert _login(client, ADMIN["password"]) == 200


def test_reset_never_creates_a_database_or_account(
    env: EnvConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(monkeypatch, env, NEW + "\n") == 1
    assert "no database" in capsys.readouterr().err
    assert not env.db_path.exists()
    with TestClient(create_app(env), base_url="http://127.0.0.1"):
        pass  # database exists, setup not done
    with pytest.raises(ResetError, match="complete first-run setup"):
        reset_password(env.config_dir, NEW)


def test_reset_refuses_an_unmigrated_database(env: EnvConfig) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
    import sqlite3

    con = sqlite3.connect(env.db_path)
    con.execute("UPDATE alembic_version SET version_num = '0003'")
    con.commit()
    con.close()
    with pytest.raises(ResetError, match="start the app once"):
        reset_password(env.config_dir, NEW)


def test_reset_refuses_root_on_a_foreign_owned_database(env: EnvConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
    monkeypatch.setattr(password_reset.os, "geteuid", lambda: 0)
    st = os.stat(env.db_path)
    with pytest.raises(ResetError, match=f"docker exec -it -u {st.st_uid}:{st.st_gid} "):
        reset_password(env.config_dir, NEW)


def test_reset_keeps_files_owner_only(env: EnvConfig, tmp_path: Path) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
    old = os.umask(0o022)
    try:
        reset_password(env.config_dir, NEW)
    finally:
        os.umask(old)
    for f in env.config_dir.iterdir():
        if f.name.startswith("arrjanitor.db"):
            assert f.stat().st_mode & 0o077 == 0, f


def test_interactive_mismatch_is_refused(
    env: EnvConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        setup_admin(client)
    answers = iter([NEW, NEW + "typo"])
    monkeypatch.setattr(main_module.getpass, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(main_module, "get_env_config", lambda: env)
    assert main_module.main(["reset-password"]) == 1
    assert "do not match" in capsys.readouterr().err
    with TestClient(create_app(env), base_url="http://127.0.0.1") as client:
        assert _login(client, ADMIN["password"]) == 200
