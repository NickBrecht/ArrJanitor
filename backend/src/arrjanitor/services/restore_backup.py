"""``arrjanitor restore-backup [FILE] [--force]``: the manual side of interrupted-migration recovery (db/recovery.py).

Without FILE it lists every backup, newest first, with what SQLite says about it. With FILE it restores that backup
into the database: the server must be stopped (its lock is checked), the backup must verify, and the current
database is kept aside first. It refuses to replace a database that has newer runs or audit entries than the backup,
or settings, an admin account, sources or rules changed since it, unless ``--force`` is given. Any migration marker
is removed afterwards, so the next start backs up and migrates as usual.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path

from arrjanitor.config import get_env_config
from arrjanitor.db import recovery
from arrjanitor.fsperms import harden_config_dir


class RestoreError(Exception):
    """Refused; the message is shown as is."""


def _out(msg: str) -> None:
    print(msg)


def describe_database(db_path: Path) -> str:
    if not db_path.exists():
        return f"{db_path}: does not exist"
    try:
        rev, sig, act = recovery.live_state(db_path)
        con = sqlite3.connect(db_path, timeout=30)
        try:
            rows = [str(r[0]) for r in con.execute("pragma quick_check(5)")]
        finally:
            con.close()
    except sqlite3.Error as exc:
        return f"{db_path}: not readable by SQLite ({exc})"
    ahead = recovery.wrong_objects(sig, rev)
    state = "ok" if rows == ["ok"] else f"quick_check: {'; '.join(rows[:3])}"
    half = f", half-migrated ({recovery.describe_objects(ahead)})" if ahead else ""
    return f"{db_path}: revision {rev}, {state}{half}, last run id {act[0]}, last audit id {act[1]}"


def list_command(db_path: Path, backup_dir: Path) -> int:
    _out(f"Database: {describe_database(db_path)}")
    try:
        marker = recovery.read_marker(db_path)
    except recovery.RecoveryRefusedError as exc:
        _out(f"Migration marker: unreadable ({exc})")
    else:
        if marker is not None:
            _out(
                f"Migration marker: {marker.from_rev} -> {marker.to_rev} did not finish (attempt {marker.attempt}, "
                f"started {marker.started_at}); its backup: {marker.backup}"
            )
    backups = recovery.list_backups(backup_dir)
    if not backups:
        _out(f"No backups in {backup_dir}.")
        return 0
    _out(f"Backups in {backup_dir}, newest first:")
    for b in backups:
        status = "ok" if b.ok else "NOT USABLE: " + "; ".join(b.problems)
        _out(f"  {b.path.name}  revision {b.revision}  {b.path.stat().st_size} bytes  {status}")
    _out("Restore one with: arrjanitor restore-backup <path of a backup marked ok> (stop the server first)")
    return 0


def restore(db_path: Path, backup: Path, *, force: bool = False) -> tuple[Path | None, recovery.BackupCheck]:
    if not recovery.acquire_server_lock(db_path):
        raise RestoreError("ArrJanitor is running (it holds the lock on this config folder): stop it first")
    try:
        b = recovery.check_backup(backup)
        if not b.ok:
            raise RestoreError(f"{backup} cannot be used: {'; '.join(b.problems)}; nothing was changed")
        aside: Path | None = None
        readable = True
        if db_path.exists():
            try:
                _, _, act = recovery.live_state(db_path)
            except sqlite3.Error:
                readable = False
                act = (0, 0)
            if readable and not force and (act[0] > b.activity[0] or act[1] > b.activity[1]):
                raise RestoreError(
                    f"the database has newer runs or audit entries than {backup.name} (run id {act[0]} > "
                    f"{b.activity[0]} or audit id {act[1]} > {b.activity[1]}); restoring loses them. Nothing was "
                    "changed; add --force to restore anyway"
                )
            changed = recovery.config_differs(recovery.live_config(db_path), b.config) if readable else ""
            if changed and not force:
                raise RestoreError(
                    f"the database's {changed} changed after {backup.name} was taken; restoring loses those changes. "
                    "Nothing was changed; add --force to restore anyway"
                )
            aside = recovery.keep_aside(db_path) if readable else _copy_aside(db_path)
        if readable and db_path.exists():
            recovery.restore_into(db_path, backup)
        else:
            _replace_file(db_path, backup)
        recovery.clear_marker(db_path)
        return aside, b
    finally:
        recovery.release_server_lock(db_path)


def _copy_aside(db_path: Path) -> Path:
    """The database is not readable by SQLite: keep its files as they are (no process uses them: the lock is ours)."""
    aside = db_path.with_name(f"{db_path.name}{recovery.FAILED_INFIX}{recovery.utc_stamp()}")
    for suffix in ("", "-wal"):
        src = Path(f"{db_path}{suffix}")
        if src.exists():
            shutil.copy2(src, Path(f"{aside}{suffix}"))
    return aside


def _replace_file(db_path: Path, backup: Path) -> None:
    """No usable live database: a verified copy of the backup in journal_mode DELETE replaces the files."""
    part = db_path.with_name(db_path.name + ".restore.part")
    try:
        shutil.copyfile(backup, part)
        con = sqlite3.connect(part)
        try:
            con.execute("pragma journal_mode=DELETE")
            rows = [str(r[0]) for r in con.execute("pragma integrity_check(5)")]
        finally:
            con.close()
        if rows != ["ok"]:
            raise RestoreError(f"the copy of {backup} does not verify ({'; '.join(rows)}); nothing was changed")
        for suffix in ("-wal", "-shm"):
            Path(f"{db_path}{suffix}").unlink(missing_ok=True)
        os.replace(part, db_path)
    finally:
        part.unlink(missing_ok=True)


def restore_backup_command(file: str | None, *, force: bool = False) -> int:
    from arrjanitor.services.password_reset import ResetError, check_user

    env = get_env_config()
    try:
        check_user(env.db_path)
    except ResetError as exc:
        print(f"restore-backup: {str(exc).replace('reset-password', 'restore-backup')}", file=sys.stderr)
        return 1
    harden_config_dir(env.config_dir)
    if file is None:
        return list_command(env.db_path, env.backup_dir)
    try:
        aside, b = restore(env.db_path, Path(file), force=force)
    except (RestoreError, OSError, sqlite3.Error) as exc:
        print(f"restore-backup: {exc}", file=sys.stderr)
        return 1
    kept = f"; the previous database is kept as {aside}" if aside else ""
    _out(
        f"Restored {file} (revision {b.revision}) into {env.db_path}{kept}. Start ArrJanitor: it backs up the "
        "database and migrates it to this version."
    )
    return 0
