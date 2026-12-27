"""``arrjanitor restore-backup [FILE] [--force]`` (services/restore_backup.py): list, refuse while the server runs,
refuse a bad backup or newer history, restore through SQLite with the old database kept aside, clear the marker."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from arrjanitor import __main__ as cli
from arrjanitor.config import get_env_config
from arrjanitor.db import recovery
from arrjanitor.db.session import backup_database, make_engine, migrate

from .test_migration_recovery import HEAD, asides, failed_once, marker, old_db, state


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ARRJANITOR_CONFIG_DIR", str(tmp_path))
    get_env_config.cache_clear()
    db = tmp_path / "arrjanitor.db"
    yield db, tmp_path / "backups"
    recovery.release_server_lock(db)
    get_env_config.cache_clear()


@pytest.fixture(autouse=True)
def _expected_schemas_first() -> None:
    recovery.expected_schemas()


def test_list_shows_each_backup_with_its_verdict(cfg, monkeypatch, capsys) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    (good,) = sorted(bdir.glob("*.db"))
    bad = bdir / "arrjanitor-0006-29990101T000000Z.db"
    bad.write_bytes(b"\0" * 4096)
    assert cli.main(["restore-backup"]) == 0
    out = capsys.readouterr().out
    assert "revision 0007" in out and "Migration marker: 0006 -> " in out
    assert f"{good.name}  revision 0006" in out and " ok\n" in out
    assert f"{bad.name}  revision None" in out and "NOT USABLE" in out
    assert out.index(f"  {bad.name}  ") < out.index(f"  {good.name}  ")  # newest first


def test_restore_keeps_the_old_database_aside_and_clears_the_marker(cfg, monkeypatch, capsys) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    (good,) = sorted(bdir.glob("*.db"))
    assert cli.main(["restore-backup", str(good)]) == 0
    assert state(db)[0] == "0006" and state(db)[1] == recovery.expected_schemas()[1]["0006"]
    assert marker(db) is None and len(asides(db)) == 1 and state(asides(db)[0])[0] == "0007"
    assert "Restored" in capsys.readouterr().out
    recovery.release_server_lock(db)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD  # the next start migrates as usual


def test_refused_while_the_server_holds_the_lock(cfg, monkeypatch, capsys) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    (good,) = sorted(bdir.glob("*.db"))
    holder = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", "import fcntl,os,sys,time; fd=os.open(sys.argv[1], os.O_RDWR|os.O_CREAT); "
         "fcntl.flock(fd, fcntl.LOCK_EX); print('locked', flush=True); time.sleep(30)", f"{db}.lock"],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert cli.main(["restore-backup", str(good)]) == 1
    finally:
        holder.kill()
        holder.wait()
    assert "ArrJanitor is running" in capsys.readouterr().err
    assert state(db)[0] == "0007" and asides(db) == []


def test_refuses_a_bad_backup(cfg, monkeypatch, capsys) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    bad = bdir / "arrjanitor-0006-29990101T000000Z.db"
    bad.write_bytes(b"not a database" * 400)
    assert cli.main(["restore-backup", str(bad)]) == 1
    assert "cannot be used" in capsys.readouterr().err and asides(db) == []


def test_newer_history_needs_force(cfg, capsys) -> None:
    db, bdir = cfg
    old_db(db)
    b = bdir / "arrjanitor-0006-20200101T000000Z.db"
    eng = make_engine(db)
    backup_database(eng, b)
    eng.dispose()
    con = sqlite3.connect(db)
    con.execute(
        "insert into audit_log (ts, actor, event, dry_run, reasons, message, details)"
        " values ('2026-02-01', 'system', 'auth', 0, '[]', 'later', '{}')"
    )
    con.commit()
    con.close()
    assert cli.main(["restore-backup", str(b)]) == 1
    assert "add --force" in capsys.readouterr().err and asides(db) == []
    assert cli.main(["restore-backup", str(b), "--force"]) == 0
    assert len(asides(db)) == 1


@pytest.mark.parametrize("live", ["missing", "garbage"])
def test_restores_when_there_is_no_usable_database(cfg, live) -> None:
    db, bdir = cfg
    old_db(db)
    b = bdir / "arrjanitor-0006-20200101T000000Z.db"
    eng = make_engine(db)
    backup_database(eng, b)
    eng.dispose()
    for p in (db, Path(f"{db}-wal"), Path(f"{db}-shm")):
        p.unlink(missing_ok=True)
    if live == "garbage":
        db.write_bytes(b"garbage" * 1000)
    assert cli.main(["restore-backup", str(b)]) == 0
    assert state(db)[0] == "0006" and state(db)[2] == ["k0", "k1", "k2"]
    assert len(asides(db)) == (1 if live == "garbage" else 0)
    assert not Path(f"{db}.restore.part").exists()


def test_changed_settings_need_force(cfg, capsys) -> None:
    db, bdir = cfg
    old_db(db)
    b = bdir / "arrjanitor-0006-20200101T000000Z.db"
    eng = make_engine(db)
    backup_database(eng, b)
    eng.dispose()
    con = sqlite3.connect(db)
    con.execute("update settings set updated_at = '2026-02-01' where key = 'k0'")
    con.commit()
    con.close()
    assert cli.main(["restore-backup", str(b)]) == 1
    err = capsys.readouterr().err
    assert "settings changed after" in err and "add --force" in err and asides(db) == []
    assert cli.main(["restore-backup", str(b), "--force"]) == 0
