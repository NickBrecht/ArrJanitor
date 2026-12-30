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


def _seed_defaults(db: Path) -> None:
    """The defaults of this version, also into a database of an older revision: the columns it has."""
    from arrjanitor.db.session import make_sessionmaker
    from arrjanitor.services.bootstrap import seed_defaults

    fresh = db.with_name("seed.db")
    if not fresh.exists():
        eng = make_engine(fresh)
        migrate(eng, backup_dir=db.parent / "seed-backups")
        with make_sessionmaker(eng)() as s:
            seed_defaults(s)
        eng.dispose()
    con = sqlite3.connect(db)
    con.execute("attach ? as seed", (str(fresh),))
    for table in ("settings", "rule"):
        both = [{r[1] for r in con.execute(f"pragma {x}table_info({table})")} for x in ("main.", "seed.")]
        cols = ", ".join(f'"{x}"' for x in sorted(both[0] & both[1]))
        con.execute(f"insert or ignore into main.{table} ({cols}) select {cols} from seed.{table}")  # noqa: S608
    con.commit()
    con.close()


def test_pre_migration_backup_after_a_completed_upgrade_needs_no_force(cfg, capsys) -> None:
    """R3-2: the first start of the new version adds its new settings with their defaults; that is no change."""
    db, bdir = cfg
    old_db(db)
    _seed_defaults(db)  # as the old version left it, without a setting it did not have
    con = sqlite3.connect(db)
    con.execute("delete from settings where key = 'clean_cross_seeds'")
    con.commit()
    con.close()
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    (b,) = sorted(bdir.glob("arrjanitor-0006-*.db"))
    bk = sqlite3.connect(b)
    has_new_key = bk.execute("select count(*) from settings where key = 'clean_cross_seeds'").fetchone()[0]
    bk.close()
    assert has_new_key == 0
    _seed_defaults(db)  # the new version's first start
    assert cli.main(["restore-backup", str(b)]) == 0, capsys.readouterr().err
    assert state(db)[0] == "0006"


@pytest.mark.parametrize("change", ["new_key_not_default", "old_key_value", "unknown_key"])
def test_user_changed_settings_still_need_force(cfg, capsys, change) -> None:
    db, bdir = cfg
    old_db(db)
    _seed_defaults(db)
    con = sqlite3.connect(db)
    con.execute("delete from settings where key = 'clean_cross_seeds'")
    con.commit()
    con.close()
    b = bdir / "arrjanitor-0006-20200101T000000Z.db"
    eng = make_engine(db)
    backup_database(eng, b)
    eng.dispose()
    _seed_defaults(db)
    con = sqlite3.connect(db)
    if change == "new_key_not_default":
        con.execute("update settings set value = 'true' where key = 'clean_cross_seeds'")
    elif change == "old_key_value":
        con.execute("update settings set value = '7' where key = 'max_actions_per_run'")  # same updated_at
    else:
        con.execute("insert into settings (key, value, updated_at) values ('zz_other', '1', '2026-01-01')")
    con.commit()
    con.close()
    assert cli.main(["restore-backup", str(b)]) == 1
    assert "settings changed after" in capsys.readouterr().err and asides(db) == []
