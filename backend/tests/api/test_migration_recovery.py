"""Interrupted migrations (db/recovery.py): transactional DDL, the migration marker, automatic restore of the
verified pre-migration backup with one retry, refusals with EXIT_RESTORE_NEEDED, databases half-migrated by earlier
builds, and ``arrjanitor restore-backup``. No Docker: failures are injected into Alembic's ``op`` calls, the disk is
"full" through ``PRAGMA max_page_count``, and kill -9 runs in a child process."""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import alembic.op
import pytest
from alembic import command

from arrjanitor.db import recovery
from arrjanitor.db.session import alembic_config, backup_database, make_engine, migrate

HEAD = recovery.head_revision()


@pytest.fixture(autouse=True)
def _expected_schemas_first() -> None:
    """Computed (and cached) before a test patches alembic.op: the in-memory reference run uses the same ops."""
    recovery.expected_schemas()


@pytest.fixture
def cfg(tmp_path: Path):
    db = tmp_path / "arrjanitor.db"
    yield db, tmp_path / "backups"
    recovery.release_server_lock(db)


def old_db(db: Path, rev: str = "0006", *, rows: int = 3) -> None:
    """A database left by an earlier release at ``rev``, with a few settings and audit rows."""
    eng = make_engine(db)
    command.upgrade(alembic_config(eng), rev)
    with eng.begin() as conn:
        for i in range(rows):
            conn.exec_driver_sql(
                "insert into settings (key, value, updated_at) values (?, '\"x\"', '2026-01-01')", (f"k{i}",)
            )
            conn.exec_driver_sql(
                "insert into audit_log (ts, actor, event, dry_run, reasons, message, details)"
                " values ('2026-01-01', 'system', 'auth', 0, '[]', ?, '{}')",
                (f"m{i}",),
            )
    eng.dispose()


def state(db: Path) -> tuple[str | None, recovery.Signature, list[str]]:
    con = sqlite3.connect(db)
    try:
        rev = con.execute("select version_num from alembic_version").fetchone()[0]
        keys = [r[0] for r in con.execute("select key from settings order by key")]
        return rev, recovery.sqlite_signature(con), keys
    finally:
        con.close()


def expected(rev: str) -> recovery.Signature:
    return recovery.expected_schemas()[1][rev]


def fail_on(monkeypatch, name: str, *, after: bool = True, exc: BaseException | None = None) -> None:
    """Make the next ``op.<name>`` call raise (after doing its work when ``after``)."""
    real = getattr(alembic.op, name)

    def boom(*a, **kw):
        if after:
            real(*a, **kw)
        raise exc or RuntimeError(f"injected failure in op.{name}")

    monkeypatch.setattr(alembic.op, name, boom)


def backups(d: Path) -> list[Path]:
    return sorted(d.glob("arrjanitor-*.db"))


def asides(db: Path) -> list[Path]:
    return sorted(p for p in db.parent.glob(db.name + ".failed-*") if not p.name.endswith(".part"))


def marker(db: Path) -> dict | None:
    p = recovery.marker_path(db)
    return json.loads(p.read_text()) if p.exists() else None


# -------------------------------------------------------------------------------- 1. transactional DDL


def test_failure_between_ddl_statements_leaves_the_schema_unchanged(cfg, monkeypatch) -> None:
    """0007 creates a table, then an index: failing on the index keeps neither, and the revision stays 0006."""
    db, bdir = cfg
    old_db(db)
    fail_on(monkeypatch, "create_index")
    with pytest.raises(RuntimeError, match="injected"):
        migrate(make_engine(db), backup_dir=bdir)
    rev, sig, keys = state(db)
    assert rev == "0006" and sig == expected("0006") and keys == ["k0", "k1", "k2"]


def test_without_the_recipe_the_same_failure_leaves_a_half_migrated_database(cfg, monkeypatch) -> None:
    """Control for the test above: the plain pysqlite engine keeps the table (the rc.1 / early rc.2 bug)."""
    db, _ = cfg
    old_db(db)
    fail_on(monkeypatch, "create_index")
    with pytest.raises(RuntimeError, match="injected"):
        command.upgrade(alembic_config(make_engine(db)), "head")
    rev, sig, _ = state(db)
    assert rev == "0006" and ("table", "cross_seed_link") in sig
    assert recovery.ahead_objects(sig, rev)  # detected as half-migrated


def test_each_migration_commits_with_its_version(cfg, monkeypatch) -> None:
    """A failure inside 0008 (after its columns were added) keeps 0007 complete and recorded, 0008 not at all."""
    db, bdir = cfg
    old_db(db)
    real = alembic.op.create_index

    def boom(name, *a, **kw):  # 0007's index passes, 0008's fails
        real(name, *a, **kw)
        if name == "ix_audit_group":
            raise RuntimeError("injected failure in 0008")

    monkeypatch.setattr(alembic.op, "create_index", boom)
    with pytest.raises(RuntimeError, match="0008"):
        migrate(make_engine(db), backup_dir=bdir)
    rev, sig, _ = state(db)
    assert rev == "0007" and sig == expected("0007")


def test_disk_full_during_the_migration_rolls_back(cfg, monkeypatch) -> None:
    db, bdir = cfg
    old_db(db, rows=200)
    real = recovery.make_engine

    def tiny(path):  # the migration engine may grow the file by two pages only
        eng = real(path)

        @recovery.event.listens_for(eng, "connect")
        def _cap(dbapi_conn, _rec):  # noqa: ANN001
            n = dbapi_conn.execute("pragma page_count").fetchone()[0]
            dbapi_conn.execute(f"pragma max_page_count = {n + 2}")

        return eng

    monkeypatch.setattr(recovery, "make_engine", tiny)
    with pytest.raises(Exception, match="full"):
        migrate(make_engine(db), backup_dir=bdir)
    rev, sig, keys = state(db)
    assert sig == expected(rev) and len(keys) == 200
    assert marker(db)["attempt"] == 1


KILL = r"""
import os, signal, sys
from pathlib import Path
import alembic.op
from arrjanitor.db import recovery
from arrjanitor.db.session import make_engine, migrate
recovery.expected_schemas()
real = alembic.op.create_table if sys.argv[3] == "table" else alembic.op.create_index
def die(name, *a, **kw):
    real(name, *a, **kw)
    if name == sys.argv[3] or sys.argv[3] == "table":
        os.kill(os.getpid(), signal.SIGKILL)
setattr(alembic.op, "create_table" if sys.argv[3] == "table" else "create_index", die)
migrate(make_engine(Path(sys.argv[1])), backup_dir=Path(sys.argv[2]))
"""


@pytest.mark.parametrize(
    "where",
    [
        "table",  # 0007: right after its first statement
        "ix_cross_seed_link_parent",  # 0007: after its last statement, before the version bump commits
        "ix_audit_group",  # 0008: after its columns were added (batch), at its last statement
    ],
)
def test_kill_9_between_ddl_statements_then_restart(cfg, where) -> None:
    db, bdir = cfg
    old_db(db)
    proc = subprocess.run([sys.executable, "-c", KILL, str(db), str(bdir), where], check=False)  # noqa: S603
    assert proc.returncode == -signal.SIGKILL
    rev, sig, _ = state(db)
    assert rev == ("0007" if where == "ix_audit_group" else "0006")
    assert sig == expected(rev) and not recovery.ahead_objects(sig, rev)  # consistent at a completed step
    assert marker(db)["from_rev"] == "0006" and marker(db)["attempt"] == 1
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD  # restart: migrates on, nothing to restore
    assert state(db)[0] == HEAD and marker(db) is None and asides(db) == []


# ------------------------------------------------------------------------------------------ 2. marker


def test_marker_exists_during_the_migration_and_is_removed_after(cfg, monkeypatch) -> None:
    db, bdir = cfg
    old_db(db)
    seen = []
    real = alembic.op.create_table

    def spy(*a, **kw):
        seen.append(marker(db))
        return real(*a, **kw)

    monkeypatch.setattr(alembic.op, "create_table", spy)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    (b,) = backups(bdir)
    m = seen[0]
    assert m["from_rev"] == "0006" and m["to_rev"] == HEAD and m["backup"] == str(b) and m["attempt"] == 1
    assert marker(db) is None and asides(db) == []


def test_fresh_install_and_head_start_write_no_marker_and_no_backup(cfg) -> None:
    db, bdir = cfg
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert marker(db) is None and backups(bdir) == [] and state(db)[1] == expected(HEAD)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert marker(db) is None and backups(bdir) == []


def test_normal_upgrade_gives_the_same_schema_and_data_as_before(cfg, tmp_path) -> None:
    """rc.1 at 0006 -> head with transactional DDL equals the non-transactional path (schema, every row)."""
    db, bdir = cfg
    old_db(db, rows=20)
    other = tmp_path / "other.db"
    old_db(other, rows=20)
    command.upgrade(alembic_config(make_engine(other)), "head")
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD

    def dump(p: Path) -> list:
        con = sqlite3.connect(p)
        try:
            out = []
            for (t,) in con.execute("select name from sqlite_master where type='table' order by name"):
                out.append((t, sorted(con.execute(f'select * from "{t}"').fetchall(), key=repr)))  # noqa: S608
            # batch table rebuilds emit FOREIGN KEY clauses in set order: compare the clauses, not their order
            out.append(sorted((r[0], r[1], r[2], sorted(x.strip() for x in (r[3] or "").removesuffix("\n)").split(",")))
                              for r in con.execute("select type, name, tbl_name, sql from sqlite_master")))  # fmt: skip
            return out
        finally:
            con.close()

    assert dump(db) == dump(other)


def test_unknown_revision_writes_no_marker(cfg) -> None:
    db, bdir = cfg
    migrate(make_engine(db))
    con = sqlite3.connect(db)
    con.execute("update alembic_version set version_num = '9999_from_the_future'")
    con.commit()
    con.close()
    with pytest.raises(Exception, match="9999_from_the_future"):
        migrate(make_engine(db), backup_dir=bdir)
    assert marker(db) is None


# ------------------------------------------------------------------------------------ 3. auto restore


def failed_cleanly(db: Path, bdir: Path, monkeypatch) -> None:
    """0006 database whose migration failed in 0008: consistent at 0007 (0008 rolled back), marker attempt 1, a
    0006 backup."""
    old_db(db)
    real = alembic.op.create_index

    def boom(name, *a, **kw):
        real(name, *a, **kw)
        if name == "ix_audit_group":
            raise RuntimeError("injected failure in 0008")

    with monkeypatch.context() as m:
        m.setattr(alembic.op, "create_index", boom)
        with pytest.raises(RuntimeError):
            migrate(make_engine(db), backup_dir=bdir)
    assert state(db)[0] == "0007" and state(db)[1] == expected("0007") and marker(db)["attempt"] == 1


def failed_once(db: Path, bdir: Path, monkeypatch) -> None:
    """As failed_cleanly, but 0008's column and index stayed (what a step outside a transaction leaves): the only
    state in which a backup is restored automatically."""
    failed_cleanly(db, bdir, monkeypatch)
    con = sqlite3.connect(db)
    con.execute('alter table audit_log add column "group" varchar(80)')
    con.execute('create index ix_audit_group on audit_log ("group")')
    con.commit()
    con.close()
    assert recovery.ahead_objects(state(db)[1], "0007")


def test_marker_restores_the_backup_and_retries_once(cfg, monkeypatch, caplog) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    caplog.set_level(logging.INFO)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    rev, sig, keys = state(db)
    assert rev == HEAD and sig == expected(HEAD) and keys == ["k0", "k1", "k2"]
    assert marker(db) is None and len(backups(bdir)) == 1  # no new backup of the half-way database
    (aside,) = asides(db)
    assert state(aside)[0] == "0007"  # the database as the failed migration left it
    text = caplog.text
    assert "restored the verified backup" in text and str(backups(bdir)[0]) in text and str(aside) in text
    assert "retrying the migration once" in text and f"0006 -> {HEAD} after restoring" in text


def test_second_failure_refuses_and_never_loops(cfg, monkeypatch) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    fail_on(monkeypatch, "create_table")
    with pytest.raises(recovery.RecoveryRefusedError, match="failed again after restoring"):
        migrate(make_engine(db), backup_dir=bdir)
    assert marker(db)["attempt"] == 2 and len(asides(db)) == 1
    monkeypatch.undo()
    before = state(db)
    with pytest.raises(recovery.RecoveryRefusedError, match="not tried again") as exc:
        migrate(make_engine(db), backup_dir=bdir)
    assert "do NOT restore" in str(exc.value) and recovery.marker_path(db).name in str(exc.value)
    assert state(db) == before and len(asides(db)) == 1  # nothing restored the second time


@pytest.mark.parametrize("damage", ["missing", "corrupt", "other_revision", "half_migrated_copy"])
def test_bad_backup_refuses_and_changes_nothing(cfg, monkeypatch, damage) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    (b,) = backups(bdir)
    if damage == "missing":
        b.unlink()
    elif damage == "corrupt":
        with open(b, "r+b") as fh:
            fh.seek(2 * 4096)
            fh.write(os.urandom(3 * 4096))
    elif damage == "other_revision":
        con = sqlite3.connect(b)
        con.execute("update alembic_version set version_num = '0005'")
        con.commit()
        con.close()
    else:
        con = sqlite3.connect(b)
        con.execute("create table cross_seed_link (x)")
        con.commit()
        con.close()
    before = state(db)
    with pytest.raises(recovery.RecoveryRefusedError, match="not changed"):
        migrate(make_engine(db), backup_dir=bdir)
    assert state(db) == before and asides(db) == [] and marker(db)["attempt"] == 1


def test_newer_activity_than_the_backup_refuses(cfg, monkeypatch) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    con = sqlite3.connect(db)
    con.execute(
        "insert into audit_log (ts, actor, event, dry_run, reasons, message, details)"
        " values ('2026-02-01', 'cli', 'auth', 0, '[]', 'password reset', '{}')"
    )
    con.commit()
    con.close()
    with pytest.raises(recovery.RecoveryRefusedError, match="would lose them"):
        migrate(make_engine(db), backup_dir=bdir)
    assert asides(db) == []


def test_server_lock_held_by_another_process_refuses(cfg, monkeypatch) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    holder = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", "import fcntl,os,sys,time; fd=os.open(sys.argv[1], os.O_RDWR|os.O_CREAT); "
         "fcntl.flock(fd, fcntl.LOCK_EX); print('locked', flush=True); time.sleep(30)",
         str(db) + ".lock"],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(recovery.RecoveryRefusedError, match="another ArrJanitor process"):
            migrate(make_engine(db), backup_dir=bdir)
        assert asides(db) == [] and state(db)[0] == "0007"
    finally:
        holder.kill()
        holder.wait()


def test_aside_copy_failing_restores_nothing(cfg, monkeypatch) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)

    def no_space(_db):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recovery, "keep_aside", no_space)
    with pytest.raises(recovery.RecoveryRefusedError, match="Free disk space"):
        migrate(make_engine(db), backup_dir=bdir)
    assert state(db)[0] == "0007" and marker(db)["attempt"] == 1
    monkeypatch.undo()
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD  # space back: the next start recovers


def test_aside_keeps_uncheckpointed_wal_content(cfg, monkeypatch) -> None:
    """Rows only in the live -wal are in the aside copy (SQLite reads them), and not in the restored database."""
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    writer = sqlite3.connect(db)
    writer.execute("pragma wal_autocheckpoint=0")
    # a table of the owner's own (settings, sources or new runs would make the restore refuse: they would be lost)
    writer.execute("create table wal_probe (x)")
    writer.execute("insert into wal_probe values ('wal_only')")
    writer.commit()
    assert Path(f"{db}-wal").stat().st_size > 0
    # the writer stays open: a last close would checkpoint the WAL into the file
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    writer.close()
    (aside,) = asides(db)

    def probe(path: Path) -> list:
        con = sqlite3.connect(path)
        try:
            return con.execute("select name from sqlite_master where name = 'wal_probe'").fetchall()
        finally:
            con.close()

    assert probe(aside) and not probe(db)
    assert not Path(f"{aside}-wal").exists()


def test_readers_see_the_old_or_the_restored_database_never_a_mix(cfg, monkeypatch) -> None:
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    old_sig, new_sig = expected("0007"), expected(HEAD)
    seen: set = set()
    errors: list = []
    stop = threading.Event()

    def reader() -> None:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        while not stop.is_set():
            try:
                con.execute("begin")
                seen.add((con.execute("select version_num from alembic_version").fetchone()[0],
                          recovery.sqlite_signature(con)))  # fmt: skip
                con.execute("commit")
            except sqlite3.Error as exc:
                errors.append(exc)
                if con.in_transaction:
                    con.execute("rollback")
        con.close()

    before = state(db)
    t = threading.Thread(target=reader)
    t.start()
    try:
        migrate(make_engine(db), backup_dir=bdir)
    finally:
        stop.set()
        t.join()
    assert not [e for e in errors if "locked" not in str(e) and "busy" not in str(e)], errors
    allowed = {(r, expected(r)) for r in recovery.expected_schemas()[0]} | {before[:2]}
    assert seen and seen <= allowed, seen - allowed  # every view is one complete revision
    assert old_sig and new_sig


# ------------------------------------------------------------------------- 5. half-migrated, no marker


def legacy_half_migrated(db: Path, bdir: Path, monkeypatch, *, clean_backup: bool = True) -> Path | None:
    """What rc.1 / early rc.2 left: a clean 0006 backup, then a non-transactional 0007 that stopped after its
    table, then (early rc.2) a new "backup" of the half-migrated database at every failed restart."""
    old_db(db)
    good = None
    if clean_backup:
        good = bdir / "arrjanitor-0006-20261201T000000Z.db"
        eng = make_engine(db)
        backup_database(eng, good)
        eng.dispose()
    with monkeypatch.context() as m:
        fail_on(m, "create_index")
        with pytest.raises(RuntimeError):
            command.upgrade(alembic_config(make_engine(db)), "head")
    eng = make_engine(db)
    backup_database(eng, bdir / "arrjanitor-0006-20261202T000000Z.db")  # a copy of the half-migrated database
    eng.dispose()
    assert marker(db) is None
    return good


def test_half_migrated_without_marker_is_restored_from_the_clean_backup(cfg, monkeypatch, caplog) -> None:
    db, bdir = cfg
    good = legacy_half_migrated(db, bdir, monkeypatch)
    assert recovery.needs_recovery(db, HEAD)
    caplog.set_level(logging.INFO)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert state(db)[0] == HEAD and state(db)[1] == expected(HEAD) and state(db)[2] == ["k0", "k1", "k2"]
    assert str(good) in caplog.text and "no migration marker" in caplog.text
    assert len(asides(db)) == 1 and marker(db) is None


def test_half_migrated_without_a_clean_backup_refuses(cfg, monkeypatch) -> None:
    db, bdir = cfg
    legacy_half_migrated(db, bdir, monkeypatch, clean_backup=False)
    before = state(db)
    with pytest.raises(recovery.RecoveryRefusedError, match="no verified backup of revision 0006"):
        migrate(make_engine(db), backup_dir=bdir)
    assert state(db) == before and marker(db) is None and asides(db) == []


def test_healthy_database_is_never_restored(cfg) -> None:
    """No marker and no later objects: a normal migration, even with old backups lying around."""
    db, bdir = cfg
    old_db(db)
    eng = make_engine(db)
    backup_database(eng, bdir / "arrjanitor-0006-20200101T000000Z.db")
    eng.dispose()
    assert not recovery.needs_recovery(db, HEAD)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert asides(db) == [] and len(backups(bdir)) == 2


def test_own_indexes_and_tables_are_not_taken_for_a_half_migration(cfg) -> None:
    """Objects no revision creates (an owner's own index or table) never trigger a restore."""
    db, bdir = cfg
    old_db(db)
    con = sqlite3.connect(db)
    con.execute("create index my_own_index on candidate(id)")
    con.execute("create table my_notes (x)")
    con.commit()
    con.close()
    assert not recovery.needs_recovery(db, HEAD)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert asides(db) == [] and marker(db) is None


def test_marker_left_after_a_finished_migration_restores_nothing(cfg) -> None:
    """The last step committed but the marker's removal was lost (power cut): the database is kept as it is."""
    db, bdir = cfg
    old_db(db)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    (b,) = backups(bdir)
    con = sqlite3.connect(db)
    con.execute("update settings set value = '\"changed\"', updated_at = '2026-03-01' where key = 'k0'")
    con.commit()
    con.close()
    recovery.write_marker(db, recovery.Marker("0006", HEAD, str(b), 1, "2026-01-01T00:00:00+00:00"))
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    con = sqlite3.connect(db)
    assert con.execute("select value from settings where key = 'k0'").fetchone()[0] == '"changed"'
    con.close()
    assert marker(db) is None and asides(db) == []


def stale_markers(db: Path) -> list[Path]:
    return sorted(db.parent.glob(db.name + ".stale-marker-*"))


def digest(db: Path) -> list:
    con = sqlite3.connect(db)
    try:
        return [(t, sorted(con.execute(f'select * from "{t}"').fetchall(), key=repr))  # noqa: S608
                for (t,) in con.execute("select name from sqlite_master where type='table' order by name")]  # fmt: skip
    finally:
        con.close()


@pytest.mark.parametrize("content", ["", "{not json", "[1, 2]", '{"from_rev": "0006"}', '{"attempt": "x"}', "\x00\xff"])
@pytest.mark.parametrize("at", ["head", "0006"])
def test_unreadable_marker_on_a_consistent_database_never_restores_or_blocks(cfg, content, at) -> None:
    """R3-1 (a): an empty or garbage marker is no reason to stop or to restore; it is kept aside for the log."""
    db, bdir = cfg
    old_db(db)
    if at == "head":
        assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    else:  # a backup exists that a restore could have used
        eng = make_engine(db)
        backup_database(eng, bdir / "arrjanitor-0006-20200101T000000Z.db")
        eng.dispose()
    before = digest(db)
    recovery.marker_path(db).write_text(content, encoding="utf-8", errors="surrogateescape")
    assert recovery.needs_recovery(db, HEAD)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert marker(db) is None and asides(db) == [] and len(stale_markers(db)) == 1
    assert state(db)[0] == HEAD
    if at == "head":
        assert digest(db) == before  # not touched at all
    else:
        assert state(db)[2] == ["k0", "k1", "k2"]


def test_consistent_database_after_an_interrupted_migration_migrates_on_without_restoring(cfg, monkeypatch) -> None:
    """Transactional steps: the database at the last committed step is good; nothing is restored, even when the
    owner changed something since (R3-1: never lead to restore-backup --force)."""
    db, bdir = cfg
    failed_cleanly(db, bdir, monkeypatch)
    con = sqlite3.connect(db)
    con.execute("update settings set value = '\"kept\"', updated_at = '2026-03-01' where key = 'k1'")
    con.commit()
    con.close()
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    con = sqlite3.connect(db)
    assert con.execute("select value from settings where key = 'k1'").fetchone()[0] == '"kept"'
    con.close()
    assert state(db)[0] == HEAD and marker(db) is None and asides(db) == [] and len(stale_markers(db)) == 1
    assert {b.name.split("-")[1] for b in backups(bdir)} == {"0006", "0007"}  # a fresh backup before migrating on


def test_hand_rollback_that_forgot_the_marker_keeps_the_new_history(cfg, monkeypatch) -> None:
    """R3-1 (b): interrupted upgrade, the owner restores the 0006 backup by hand and runs the old version (new
    audit entries and settings), the marker stays: the next start migrates normally and keeps all of it."""
    db, bdir = cfg
    failed_cleanly(db, bdir, monkeypatch)
    recovery.write_marker(db, recovery.Marker(**{**marker(db), "attempt": 2}))  # even after a second attempt
    (b,) = backups(bdir)
    for p in (db, Path(f"{db}-wal"), Path(f"{db}-shm")):
        p.unlink(missing_ok=True)
    db.write_bytes(b.read_bytes())
    con = sqlite3.connect(db)
    con.execute(
        "insert into audit_log (ts, actor, event, dry_run, reasons, message, details)"
        " values ('2026-02-01', 'system', 'auth', 0, '[]', 'written by the old version', '{}')"
    )
    con.execute("update settings set updated_at = '2026-02-01' where key = 'k0'")
    con.commit()
    con.close()
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from audit_log where message = 'written by the old version'").fetchone()[0] == 1
    con.close()
    assert marker(db) is None and asides(db) == []


def test_failing_twice_at_the_same_history_stops_without_restoring(cfg, monkeypatch) -> None:
    """The loop guard: a consistent database whose migration failed twice in a row stops (exit 4), restores
    nothing and says to delete the marker, not to restore; a Docker restart loop then changes nothing."""
    db, bdir = cfg
    failed_cleanly(db, bdir, monkeypatch)
    fail_on(monkeypatch, "create_index")
    with pytest.raises(RuntimeError):
        migrate(make_engine(db), backup_dir=bdir)  # second attempt fails the same way
    assert marker(db)["attempt"] == 2
    files = sorted(p.name for p in db.parent.rglob("*"))
    before = digest(db)
    for _ in range(3):
        with pytest.raises(recovery.RecoveryRefusedError, match="failed twice in a row") as exc:
            migrate(make_engine(db), backup_dir=bdir)
        recovery.release_server_lock(db)
    assert "do NOT restore" in str(exc.value) and "--force" not in str(exc.value)
    assert digest(db) == before and sorted(p.name for p in db.parent.rglob("*")) == files
    monkeypatch.undo()
    recovery.marker_path(db).unlink()  # the documented way out
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD


@pytest.mark.parametrize("history", ["unchanged", "changed"])
def test_missing_objects_of_its_own_revision_are_not_consistent(cfg, monkeypatch, history) -> None:
    """Defence in depth: a database lacking an object its revision has is not taken as consistent; it goes the
    restore way (restored when nothing would be lost, else exit 4 with the database unchanged), never on silently."""
    db, bdir = cfg
    failed_cleanly(db, bdir, monkeypatch)
    con = sqlite3.connect(db)
    con.execute("drop index ix_cross_seed_link_parent")  # created by 0007, the revision the database is at
    if history == "changed":
        con.execute(
            "insert into audit_log (ts, actor, event, dry_run, reasons, message, details)"
            " values ('2026-02-01', 'system', 'auth', 0, '[]', 'later', '{}')"
        )
    con.commit()
    con.close()
    assert recovery.wrong_objects(state(db)[1], "0007") == {("missing", "index", "ix_cross_seed_link_parent")}
    if history == "unchanged":
        assert migrate(make_engine(db), backup_dir=bdir) == HEAD
        assert state(db)[0] == HEAD and state(db)[1] == expected(HEAD) and len(asides(db)) == 1
        assert stale_markers(db) == []
    else:
        before = digest(db)
        with pytest.raises(recovery.RecoveryRefusedError, match="would lose them"):
            migrate(make_engine(db), backup_dir=bdir)
        assert digest(db) == before and asides(db) == []


TRANSACTION_BREAKERS = re.compile(
    r"\b(VACUUM|COMMIT|ROLLBACK|BEGIN|SAVEPOINT|RELEASE|END\s+TRANSACTION|ATTACH|DETACH)\b|\bPRAGMA\b",
    re.IGNORECASE,
)


def test_migrations_never_end_or_bypass_their_transaction() -> None:
    """Every step must be atomic (a consistent database is then exactly a revision). Static: no SQL text in a
    migration that ends, nests or bypasses the transaction, no autocommit blocks, no commits by hand. Runtime: the
    statements every migration sends, on the transactional engine, hold none of them either."""
    import tokenize

    versions = Path(recovery.__file__).parent / "migrations" / "versions"
    files = sorted(versions.glob("[0-9]*.py"))
    assert len(files) == len(recovery.expected_schemas()[0])
    for f in files:
        with f.open("rb") as fh:
            for tok in tokenize.tokenize(fh.readline):
                if tok.type == tokenize.STRING and TRANSACTION_BREAKERS.search(tok.string):
                    pytest.fail(f"{f.name}:{tok.start[0]}: SQL that ends or bypasses the transaction: {tok.string}")
                if tok.type == tokenize.NAME and tok.string in (
                    "autocommit_block", "commit", "rollback", "begin", "begin_nested", "execution_options",
                ):  # fmt: skip
                    pytest.fail(f"{f.name}:{tok.start[0]}: {tok.string} in a migration")


def test_the_transactional_engine_sends_only_begin_immediate_around_each_step(cfg, monkeypatch) -> None:
    db, _ = cfg
    sent: list[str] = []
    real = recovery.enable_transactional_ddl

    def spy(engine):
        from sqlalchemy import event

        @event.listens_for(engine, "before_cursor_execute")
        def _log(_conn, _cur, statement, *_a):  # noqa: ANN001
            sent.append(statement)

        return real(engine)

    monkeypatch.setattr(recovery, "enable_transactional_ddl", spy)
    recovery.upgrade(db)
    begins = [x for x in sent if x.strip().upper().startswith("BEGIN")]
    assert begins and all(x.strip().upper() == "BEGIN IMMEDIATE" for x in begins)
    reads = re.compile(r"\s*PRAGMA\s+((main|temp)\.)?(table_x?info|index_list|index_info|foreign_key_list)\b", re.I)
    bad = [x for x in sent if x not in begins and TRANSACTION_BREAKERS.search(x) and not reads.match(x)]
    assert not bad, bad


def test_a_partial_marker_tmp_is_removed_at_startup(cfg) -> None:
    db, bdir = cfg
    old_db(db)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    tmp = recovery.marker_path(db).with_name(recovery.marker_path(db).name + ".tmp")
    tmp.write_text('{"from_rev": "0006", "to_r', encoding="utf-8")
    assert recovery.startup_recovery(db, bdir) is None
    assert not tmp.exists() and marker(db) is None and stale_markers(db) == []


@pytest.mark.parametrize("change", ["setting", "source_deleted", "password"])
def test_settings_or_sources_changed_since_the_backup_refuse(cfg, monkeypatch, change) -> None:
    """Run and audit ids are not the only history: settings, sources, rules and the password count too."""
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)
    con = sqlite3.connect(db)
    if change == "setting":
        con.execute("update settings set updated_at = '2026-02-01' where key = 'k1'")
    elif change == "source_deleted":
        con.execute("delete from settings where key = 'k2'")
    else:
        con.execute("insert into admin_user (username, password_hash, password_changed_at, created_at)"
                    " values ('a', 'x', '2026-02-01', '2026-02-01')")  # fmt: skip
    con.commit()
    con.close()
    before = state(db)
    with pytest.raises(recovery.RecoveryRefusedError, match="changed after the backup"):
        migrate(make_engine(db), backup_dir=bdir)
    assert state(db) == before and asides(db) == []


def test_a_restart_loop_keeps_one_aside_copy(cfg, monkeypatch) -> None:
    """Restore failing at every start (Docker restarts the container) must not fill the disk with copies."""
    db, bdir = cfg
    failed_once(db, bdir, monkeypatch)

    def full(_db, _backup):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as m:
        m.setattr(recovery, "restore_into", full)
        for _ in range(3):
            with pytest.raises(recovery.RecoveryRefusedError, match="restoring"):
                migrate(make_engine(db), backup_dir=bdir)
            recovery.release_server_lock(db)
    assert len(asides(db)) == 1 and marker(db)["aside"] == str(asides(db)[0]) and marker(db)["attempt"] == 1
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert len(asides(db)) == 1 and marker(db) is None


# ---------------------------------------------------------------------------- startup and CLI entry


def test_startup_recovery_exit_codes(cfg, monkeypatch) -> None:
    db, bdir = cfg
    assert recovery.startup_recovery(db, bdir) is None  # no database yet
    failed_once(db, bdir, monkeypatch)
    recovery.release_server_lock(db)
    assert recovery.startup_recovery(db, bdir) is None and state(db)[0] == HEAD
    recovery.release_server_lock(db)
    db.unlink()
    failed_once(db, bdir, monkeypatch)
    recovery.write_marker(db, recovery.Marker(**{**marker(db), "attempt": 2}))
    assert recovery.startup_recovery(db, bdir) == recovery.EXIT_RESTORE_NEEDED


def test_serve_exits_with_the_code_before_uvicorn(cfg, monkeypatch) -> None:
    db, bdir = cfg
    from arrjanitor import __main__ as cli

    monkeypatch.setenv("ARRJANITOR_CONFIG_DIR", str(db.parent))
    monkeypatch.setattr(cli, "configure", lambda *a, **k: None)
    started = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: started.append(1))
    failed_once(db, bdir, monkeypatch)
    recovery.write_marker(db, recovery.Marker(**{**marker(db), "attempt": 2}))
    from arrjanitor.config import get_env_config

    if hasattr(get_env_config, "cache_clear"):
        get_env_config.cache_clear()
    assert cli.main(["serve"]) == recovery.EXIT_RESTORE_NEEDED and started == []


def test_reset_password_refuses_while_a_marker_exists(cfg, monkeypatch, capsys) -> None:
    db, bdir = cfg
    from arrjanitor import __main__ as cli

    failed_once(db, bdir, monkeypatch)
    monkeypatch.setenv("ARRJANITOR_CONFIG_DIR", str(db.parent))
    assert cli.main(["reset-password", "--password-stdin"]) == 1
    assert "migration is running or did not finish" in capsys.readouterr().err


def test_rc2_shape_half_migrated_one_step_later_restores_the_older_backup(cfg, monkeypatch, caplog) -> None:
    """2.0.0-rc.2 on a full disk: 0006 -> 0007 committed, 0008 stopped after its columns; every later start made a
    0007 "backup" of the half-migrated database. The 0006 backup from the first start is the clean one."""
    db, bdir = cfg
    old_db(db)
    first = bdir / "arrjanitor-0006-20261201T000000Z.db"
    eng = make_engine(db)
    backup_database(eng, first)
    eng.dispose()
    command.upgrade(alembic_config(make_engine(db)), "0007")
    real = alembic.op.create_index

    def boom(name, *a, **kw):
        real(name, *a, **kw)
        raise RuntimeError("disk full")

    with monkeypatch.context() as m:
        m.setattr(alembic.op, "create_index", boom)
        with pytest.raises(RuntimeError):
            command.upgrade(alembic_config(make_engine(db)), "head")
    eng = make_engine(db)
    backup_database(eng, bdir / "arrjanitor-0007-20261201T000100Z.db")
    eng.dispose()
    assert state(db)[0] == "0007" and recovery.ahead_objects(state(db)[1], "0007")
    caplog.set_level(logging.INFO)
    assert migrate(make_engine(db), backup_dir=bdir) == HEAD
    assert state(db)[0] == HEAD and state(db)[2] == ["k0", "k1", "k2"] and marker(db) is None
    assert f"restored the verified backup {first}" in caplog.text and "backup of 0006" in caplog.text


def test_rc2_shape_with_newer_history_than_the_older_backup_refuses(cfg, monkeypatch) -> None:
    db, bdir = cfg
    old_db(db)
    eng = make_engine(db)
    backup_database(eng, bdir / "arrjanitor-0006-20261201T000000Z.db")
    eng.dispose()
    command.upgrade(alembic_config(make_engine(db)), "0007")
    con = sqlite3.connect(db)
    con.execute(
        "insert into audit_log (ts, actor, event, dry_run, reasons, message, details)"
        " values ('2026-02-01', 'system', 'auth', 0, '[]', 'served at 0007', '{}')"
    )
    con.commit()
    con.close()
    with monkeypatch.context() as m:
        fail_on(m, "create_index")
        with pytest.raises(RuntimeError):
            command.upgrade(alembic_config(make_engine(db)), "head")
    before = state(db)
    with pytest.raises(recovery.RecoveryRefusedError, match="would lose them"):
        migrate(make_engine(db), backup_dir=bdir)
    assert state(db) == before and marker(db) is None and asides(db) == []
