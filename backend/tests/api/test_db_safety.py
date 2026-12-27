"""Database safety around the startup migration (SPEC 3): the serving process keeps its SQLite locks through the
pre-migration backup, a second process (reset-password) is safe while the app serves, backups are verified, and a
damaged database is refused at startup with the newest backup named.

The lock probe runs in a child process and asks for an exclusive POSIX lock on SQLite's shared-lock byte range of
the main database file; it is refused while the serving process holds its shared lock (WAL keeps one per open
connection). Opening and closing the live file by path in the serving process (the rc.1 ``shutil.copy2`` backup)
drops that lock, which is what let a second process checkpoint and remove the WAL under the server."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig
from arrjanitor.db.session import (
    DatabaseDamagedError,
    alembic_config,
    backup_database,
    make_engine,
    migrate,
)

from .conftest import ADMIN, setup_admin
from .fakes import FakeWorld, ScriptedEngine

PROBE = r"""
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR)
try:
    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 510, 0x40000002, 0)  # SQLite SHARED range (PENDING_BYTE + 2)
    print("free")
except OSError:
    print("held")
"""


def _probe(db: Path) -> str:
    return subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", PROBE, str(db)], capture_output=True, text=True, check=True
    ).stdout.strip()


def _old_database(env: EnvConfig, revision: str = "0007") -> None:
    """A database left by an earlier release (here rc.2's predecessor revision), created by another engine."""
    eng = make_engine(env.db_path)
    command.upgrade(alembic_config(eng), revision)
    eng.dispose()


def _app(env: EnvConfig) -> TestClient:
    return TestClient(
        create_app(env, integrations=FakeWorld().integrations(), engine_impl=ScriptedEngine()),
        base_url="http://127.0.0.1",
    )


def test_probe_detects_the_rc1_lock_loss(tmp_path: Path) -> None:
    """Guard for the probe itself: an in-process open/close of the live file (rc.1's copy2) frees the lock."""
    db = tmp_path / "x.db"
    eng = make_engine(db)
    with eng.connect() as conn:
        conn.exec_driver_sql("create table t (a)")
        conn.commit()
    assert _probe(db) == "held"
    backup_database(eng, tmp_path / "b.db")
    assert _probe(db) == "held"  # the online backup keeps the locks
    shutil.copy2(db, tmp_path / "c.db")
    assert _probe(db) == "free"  # the defect this file guards against
    eng.dispose()


def test_upgrade_keeps_locks_and_reset_password_while_serving_is_safe(env: EnvConfig) -> None:
    _old_database(env)
    with _app(env) as cl:
        session = setup_admin(cl)
        csrf = {"X-CSRF-Token": session["csrf_token"]}
        assert list(env.backup_dir.glob("arrjanitor-0007-*.db"))  # migrated with a backup
        assert cl.get("/api/v1/health").status_code == 200
        assert _probe(env.db_path) == "held"  # serving process still holds its SQLite lock
        r = subprocess.run(
            [sys.executable, "-m", "arrjanitor", "reset-password", "--password-stdin"],
            input="a new password 2\n",
            capture_output=True,
            text=True,
            env={**os.environ, "ARRJANITOR_CONFIG_DIR": str(env.config_dir)},
            check=False,
        )
        assert r.returncode == 0, r.stderr
        for _ in range(3):  # the app keeps working on the same database after the second process closed it
            assert cl.post("/api/v1/runs", json={"dry_run": True}, headers=csrf).status_code in (202, 401, 403)
            cl.app.state.runs.wait()
        login = cl.post("/api/v1/auth/login", json={"username": ADMIN["username"], "password": "a new password 2"})
        assert login.status_code == 200, login.text
        assert cl.get("/api/v1/audit", params={"page_size": 5}).status_code == 200
    con = sqlite3.connect(env.db_path)
    assert con.execute("pragma integrity_check").fetchone() == ("ok",)
    con.close()


def test_backup_is_verified_and_a_bad_copy_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eng = make_engine(tmp_path / "x.db")
    with eng.connect() as conn:
        conn.exec_driver_sql("create table t (a)")
        conn.commit()
    target = tmp_path / "backups" / "b.db"
    backup_database(eng, target)
    assert sqlite3.connect(target).execute("pragma integrity_check").fetchone() == ("ok",)

    monkeypatch.setattr(
        "arrjanitor.db.session._check_copy", lambda con: ["*** page 2: btreeInitPage() returns error code 11"]
    )
    bad = tmp_path / "backups" / "bad.db"
    with pytest.raises(DatabaseDamagedError, match="failed integrity_check"):
        backup_database(eng, bad)
    assert not bad.exists()
    eng.dispose()


def _damage(db: Path) -> None:
    """Overwrite a b-tree page in the middle of the file (outside SQLite, with no connection open)."""
    data = bytearray(db.read_bytes())
    page = 4096
    assert len(data) > 4 * page
    data[2 * page : 3 * page] = b"\xff" * page
    db.write_bytes(bytes(data))


def test_damaged_database_is_refused_at_startup_naming_the_newest_backup(
    env: EnvConfig, caplog: pytest.LogCaptureFixture
) -> None:
    _old_database(env)
    with _app(env) as cl:
        setup_admin(cl)
    (backup,) = env.backup_dir.glob("arrjanitor-0007-*.db")
    for suffix in ("-wal", "-shm"):
        Path(f"{env.db_path}{suffix}").unlink(missing_ok=True)
    _damage(env.db_path)
    before = env.db_path.read_bytes()
    with pytest.raises(DatabaseDamagedError) as info, _app(env):
        pass
    assert str(backup) in str(info.value) and "not starting" in str(info.value)
    assert any(str(backup) in r.getMessage() for r in caplog.records if r.levelname == "ERROR")
    assert env.db_path.read_bytes() == before  # nothing written into the damaged file
    assert len(list(env.backup_dir.glob("*.db"))) == 1  # and no backup of the damaged file


def test_reset_password_refuses_a_damaged_database(env: EnvConfig) -> None:
    from arrjanitor.services.password_reset import ResetError, reset_password

    with _app(env) as cl:
        setup_admin(cl)
    for suffix in ("-wal", "-shm"):
        Path(f"{env.db_path}{suffix}").unlink(missing_ok=True)
    _damage(env.db_path)
    with pytest.raises(ResetError, match="quick_check"):
        reset_password(env.config_dir, "a new password 2")


def test_migrate_disposes_its_engine(env: EnvConfig) -> None:
    eng = make_engine(env.db_path)
    migrate(eng)
    assert eng.pool.checkedin() == 0  # no pooled connection left behind


def test_failed_backup_leaves_no_file_and_newest_backup_skips_bad_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backup that fails part way (a full disk) leaves nothing behind; the "newest backup" named to the user is the
    newest one that is an intact database, never an empty or partial file with a later time."""
    import time

    from arrjanitor.db.session import newest_backup

    eng = make_engine(tmp_path / "x.db")
    command.upgrade(alembic_config(eng), "head")
    backups = tmp_path / "backups"
    good = backups / "arrjanitor-0006-20261201T000000Z.db"
    backup_database(eng, good)

    def full_disk(con):  # noqa: ANN001, ANN202
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr("arrjanitor.db.session._check_copy", full_disk)
    failed = backups / "arrjanitor-0006-20261202T000000Z.db"
    with pytest.raises(sqlite3.OperationalError):
        backup_database(eng, failed)
    monkeypatch.undo()
    assert sorted(f.name for f in backups.iterdir()) == [good.name]  # no .part, no 0-byte file

    time.sleep(0.01)
    (backups / "arrjanitor-0006-20261203T000000Z.db").write_bytes(b"")  # e.g. left by an older build
    (backups / "arrjanitor-0006-20261204T000000Z.db").write_bytes(b"not a database" * 100)
    (backups / "arrjanitor-0006-20261205T000000Z.db.part").write_bytes(b"")
    assert newest_backup(backups) == good
    eng.dispose()
