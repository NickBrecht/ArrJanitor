"""Interrupted-migration recovery: transactional migrations, a migration marker, automatic restore of the verified
pre-migration backup, and the checks behind ``arrjanitor restore-backup``.

Why: Python's sqlite3 runs DDL outside the transaction (no implicit BEGIN before DDL), so a migration that fails or
is killed part way used to keep its schema changes while ``alembic_version`` stayed old; every later start then
failed with "duplicate column name" / "table ... already exists" although ``integrity_check`` passed.

1. **Transactional DDL.** Migrations run on an engine whose pysqlite connections have ``isolation_level = None`` (no
   implicit BEGIN, no implicit COMMIT) and whose SQLAlchemy ``begin`` event emits ``BEGIN``; Alembic runs with
   ``transactional_ddl`` and ``transaction_per_migration``, so each migration and its version bump commit together.
   On Python 3.13 ``Connection.autocommit`` stays at its default (``LEGACY_TRANSACTION_CONTROL``), where
   ``isolation_level`` governs; ``None`` there means "the library never begins or commits on its own".
2. **Marker.** Before the first migration step, after the verified backup, ``arrjanitor.db.migrating`` (JSON:
   from, to, backup, attempt, started_at, reason, aside, activity) is written atomically next to the database; it
   is removed after the last step committed. A marker at startup means "a migration started and did not finish".
3. **A consistent database is never restored.** With transactional DDL an interrupted migration leaves the database
   at the last step that committed: integrity_check ok (``session.check_database`` runs first), every table, column
   and index of its revision present, and none of a later revision. Such a database with a marker (also an empty
   or unreadable one, or one left by a hand rollback) gets no restore and no refusal: the marker is renamed to
   ``arrjanitor.db.stale-marker-<UTC>`` for the log and the start goes on as usual (at head: nothing to do;
   behind: backup and migrate). Only a failure twice in a row at the same history (``attempt`` 2, same highest
   run/audit ids as recorded in the marker) stops with ``EXIT_RESTORE_NEEDED``, so a Docker restart loop does not
   make one backup per start. A database with missing objects of its own revision is not consistent: 3a applies.
3a. **Automatic restore** (only when the database is not consistent: objects of a later revision, or objects of
   its own missing; with a readable marker): the named backup is verified again (integrity_check, revision equal to
   the marker's ``from``, no objects of later revisions, no runs/audit entries newer than the database's, the
   same settings, admin account, sources and rules), the current database is copied aside once to
   ``arrjanitor.db.failed-<UTC>`` (recorded in the marker), the backup is copied INTO the live database
   with SQLite's online backup API (one write transaction: a second process sees the old or the restored content,
   never a mix; the live -wal/-shm stay SQLite's), then the migration is retried once (``attempt`` 2). A missing
   or bad backup, newer history, or a busy server lock stops startup with ``EXIT_RESTORE_NEEDED`` and manual
   steps; the database is left as it is.
4. **Databases half-migrated by earlier builds** (no marker, or a marker that cannot be read): the schema holds
   tables/columns/indexes that only later revisions create. The same restore runs when a verified backup of that
   revision or an older one exists (half-migrated copies, which earlier builds made at every failed start, are
   skipped by the "no later objects" check). An unreadable marker is never the reason for a restore.

Nothing here opens the live database by path with anything but SQLite (the POSIX-lock rule in session.py). The
marker and the server lock are separate files.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool

from .session import DatabaseDamagedError, alembic_config, make_engine, verified_backups

log = logging.getLogger(__name__)

EXIT_STARTUP_FAILED = 3  # same code uvicorn uses for "Application startup failed"
EXIT_RESTORE_NEEDED = 4  # an interrupted migration needs the owner: see the log for the exact steps

MARKER_SUFFIX = ".migrating"
LOCK_SUFFIX = ".lock"
FAILED_INFIX = ".failed-"

Signature = frozenset[tuple[str, ...]]


class RecoveryRefusedError(DatabaseDamagedError):
    """Startup stops: an interrupted migration cannot be recovered automatically. The message says what to do."""


# ------------------------------------------------------------------------------- transactional DDL


def enable_transactional_ddl(engine: Engine) -> Engine:
    """SQLAlchemy's pysqlite recipe: the driver never begins or commits by itself, SQLAlchemy emits BEGIN."""

    @event.listens_for(engine, "connect")
    def _no_driver_transactions(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(conn):  # noqa: ANN001
        conn.exec_driver_sql("BEGIN IMMEDIATE")  # take the write lock first: no busy upgrade half way

    return engine


def upgrade(db_path: Path, target: str = "head") -> None:
    """Run the migrations on their own transactional engine (disposed afterwards)."""
    engine = enable_transactional_ddl(make_engine(db_path))
    try:
        command.upgrade(alembic_config(engine), target)
    finally:
        engine.dispose()


# ------------------------------------------------------------------------------------------ marker


@dataclass(frozen=True)
class Marker:
    from_rev: str
    to_rev: str
    backup: str  # absolute path of the verified backup of ``from_rev``
    attempt: int  # 1 = first migration; 2 = the backup was restored once and the migration retried
    started_at: str
    reason: str = "migration"
    aside: str = ""  # the copy of the database taken before the first restore attempt (one copy per marker)
    activity: tuple[int, int] | None = None  # highest (run id, audit id) when written; None in early rc.3 markers


def marker_path(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + MARKER_SUFFIX)


def _parse_marker(text: str) -> Marker:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise TypeError("not a JSON object")
    m = Marker(**{k: data[k] for k in Marker.__dataclass_fields__ if k in data})
    if not isinstance(m.attempt, int) or not all(isinstance(v, str) for v in (m.from_rev, m.to_rev, m.backup)):
        raise TypeError("unexpected field types")
    act = m.activity
    if act is not None:
        if not (isinstance(act, list | tuple) and len(act) == 2 and all(isinstance(v, int) for v in act)):
            raise TypeError("unexpected activity")
        m = replace(m, activity=(act[0], act[1]))
    return m


def load_marker(db_path: Path) -> tuple[Marker | None, str]:
    """(marker, problem): (None, "") without a marker file; (None, reason) for a marker that cannot be read."""
    p = marker_path(db_path)
    if not p.exists():
        return None, ""
    try:
        return _parse_marker(p.read_text(encoding="utf-8")), ""
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return None, f"{exc.__class__.__name__}: {exc}" if str(exc) else exc.__class__.__name__


def read_marker(db_path: Path) -> Marker | None:
    marker, problem = load_marker(db_path)
    if problem:
        raise RecoveryRefusedError(f"the migration marker {marker_path(db_path)} cannot be read ({problem})")
    return marker


def set_marker_aside(db_path: Path) -> Path | None:
    """Rename the marker to ``arrjanitor.db.stale-marker-<UTC>`` (kept for the log, never read again)."""
    p = marker_path(db_path)
    dst = db_path.with_name(f"{db_path.name}.stale-marker-{utc_stamp()}")
    try:
        os.replace(p, dst)
    except FileNotFoundError:
        return None
    _fsync_dir(db_path.parent)
    return dst


def remove_marker_tmp(db_path: Path) -> None:
    """A ``.migrating.tmp`` is only ever a marker that was not written completely: never a marker."""
    p = marker_path(db_path)
    p.with_name(p.name + ".tmp").unlink(missing_ok=True)


def write_marker(db_path: Path, marker: Marker) -> None:
    """Atomic: a temp file, fsync, rename, fsync of the directory. Raises when it cannot be written (disk full):
    then no migration starts."""
    p = marker_path(db_path)
    tmp = p.with_name(p.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(asdict(marker), fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(p.parent)


def clear_marker(db_path: Path) -> None:
    marker_path(db_path).unlink(missing_ok=True)
    _fsync_dir(db_path.parent)


def _fsync_dir(d: Path) -> None:
    with contextlib.suppress(OSError):  # some file systems do not allow it; the rename is still atomic
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


# ------------------------------------------------------------------------------------- server lock

_LOCKS: dict[Path, int] = {}


def acquire_server_lock(db_path: Path) -> bool:
    """Exclusive ``flock`` on ``arrjanitor.db.lock``, held by the server for its lifetime (and by
    ``restore-backup`` while it runs). False when another process holds it. A file system without flock counts as
    free (warning): there is nothing better to go on."""
    p = db_path.with_name(db_path.name + LOCK_SUFFIX)
    if p in _LOCKS:
        return True
    fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
            return False
        log.warning("cannot lock %s (%s); continuing without the lock", p, exc)
        return True
    _LOCKS[p] = fd
    return True


def release_server_lock(db_path: Path) -> None:
    fd = _LOCKS.pop(db_path.with_name(db_path.name + LOCK_SUFFIX), None)
    if fd is not None:
        os.close(fd)


# -------------------------------------------------------------------------------------- schema check


def _signature(query: Callable[[str], Iterable[tuple]]) -> Signature:
    out: set[tuple[str, ...]] = set()
    for typ, name in list(query("select type, name from sqlite_master where type in ('table', 'index')")):
        if name.startswith("sqlite_") or name == "alembic_version":
            continue
        if typ == "table":
            out.add(("table", name))
            quoted = name.replace('"', '""')
            for row in query(f'pragma table_info("{quoted}")'):
                out.add(("column", name, row[1]))
        else:
            out.add(("index", name))
    return frozenset(out)


def sqlite_signature(con: sqlite3.Connection) -> Signature:
    return _signature(lambda sql: con.execute(sql).fetchall())


_EXPECTED: tuple[list[str], dict[str, Signature]] | None = None


def expected_schemas() -> tuple[list[str], dict[str, Signature]]:
    """(revisions base -> head, revision -> schema signature), from running every migration once on an in-memory
    database (no disk needed: this also runs when the disk is full). Cached per process."""
    global _EXPECTED
    if _EXPECTED is None:
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        order: list[str] = []
        sigs: dict[str, Signature] = {}

        def hook(*, ctx, step, heads, run_args) -> None:  # noqa: ANN001, ARG001
            sig = _signature(lambda sql: ctx.connection.exec_driver_sql(sql).fetchall())
            for h in sorted(heads):
                order.append(h)
                sigs[h] = sig

        cfg = alembic_config(engine)
        cfg.attributes["on_version_apply"] = [hook]
        try:
            command.upgrade(cfg, "head")
        finally:
            engine.dispose()
        _EXPECTED = (order, sigs)
    return _EXPECTED


def ahead_objects(sig: Signature, revision: str | None) -> Signature:
    """Tables/columns/indexes that only revisions after ``revision`` create (plus Alembic's batch temp tables):
    present means a later migration ran part way. Empty for unknown revisions (nothing to compare with)."""
    order, sigs = expected_schemas()
    if revision not in sigs:
        return frozenset()
    mine = sigs[revision]
    later: set[tuple[str, ...]] = set()
    for r in order[order.index(revision) + 1 :]:
        later |= sigs[r] - mine
    return frozenset(o for o in sig - mine if o in later or o[1].startswith("_alembic_tmp_"))


def missing_objects(sig: Signature, revision: str | None) -> Signature:
    """Tables/columns/indexes that ``revision`` has but the database lacks. Empty for unknown revisions."""
    _, sigs = expected_schemas()
    return sigs[revision] - sig if revision in sigs else frozenset()


def wrong_objects(sig: Signature, revision: str | None) -> Signature:
    """What keeps a database from being exactly its revision: objects of later revisions, and (tagged "missing")
    objects of its own revision that are not there. Empty means consistent at ``revision`` (the owner's own extra
    tables and indexes do not count)."""
    return ahead_objects(sig, revision) | frozenset(("missing", *o) for o in missing_objects(sig, revision))


def _describe(o: tuple[str, ...]) -> str:
    if o[0] == "missing":
        return "missing " + _describe(o[1:])
    return ".".join(o[1:]) if o[0] == "column" else f"{o[0]} {o[1]}"


def describe_objects(objs: Signature, limit: int = 4) -> str:
    names = sorted(_describe(o) for o in objs)
    extra = f" (+{len(names) - limit} more)" if len(names) > limit else ""
    return ", ".join(names[:limit]) + extra


# ------------------------------------------------------------------------------------- inspecting


def _revision(con: sqlite3.Connection) -> str | None:
    try:
        row = con.execute("select version_num from alembic_version").fetchone()
    except sqlite3.OperationalError:
        return None
    return None if row is None else str(row[0])


def _activity(con: sqlite3.Connection) -> tuple[int, int]:
    """(highest run id, highest audit_log id): a database with higher values has history the backup lacks."""
    out = []
    for table in ("run", "audit_log"):
        try:
            out.append(int(con.execute(f"select coalesce(max(id), 0) from {table}").fetchone()[0]))  # noqa: S608
        except sqlite3.OperationalError:
            out.append(0)
    return out[0], out[1]


CONFIG_TABLES = (
    ("settings", "updated_at"),
    ("admin_user", "password_changed_at"),
    ("arr_instance", "updated_at"),
    ("download_client", "updated_at"),
    ("media_server", "updated_at"),
    ("rule", "updated_at"),
)

ConfigState = tuple[tuple, ...]


def _config_state(con: sqlite3.Connection) -> ConfigState:
    """Per table: ("settings", ((key, value, updated_at), ...)) and (table, rows, last change) for the admin account,
    the sources and the rules. Run and audit ids do not move when only these change, so a backup counts as "nothing
    newer" only when these are equal too (``config_differs``). No migration writes rows to these tables."""
    out: list[tuple] = []
    for table, column in CONFIG_TABLES:
        if table == "settings":
            try:
                rows = con.execute("select key, value, updated_at from settings").fetchall()
            except sqlite3.OperationalError:
                rows = []
            out.append(("settings", tuple(sorted(tuple(None if v is None else str(v) for v in r) for r in rows))))
            continue
        try:
            n, last = con.execute(f"select count(*), max({column}) from {table}").fetchone()  # noqa: S608
        except sqlite3.OperationalError:
            n, last = 0, None
        out.append((table, int(n), None if last is None else str(last)))
    return tuple(out)


def _settings_differ(live: tuple, backup: tuple) -> bool:
    """Every setting of the backup must be unchanged (value and time). A setting only the database has counts as a
    change unless it holds its built-in default: the first start of a new version adds the new settings with their
    defaults (``services.bootstrap.seed_defaults``), and losing a default loses nothing."""
    from arrjanitor.api.schemas import SETTINGS_DEFAULTS

    have = {r[0]: r[1:] for r in live}
    old = {r[0]: r[1:] for r in backup}
    if any(have.get(k) != v for k, v in old.items()):
        return True
    for k in have.keys() - old.keys():
        if k not in SETTINGS_DEFAULTS:
            return True
        try:
            if json.loads(have[k][0]) != SETTINGS_DEFAULTS[k]:
                return True
        except (TypeError, ValueError):
            return True
    return False


def config_differs(live: ConfigState, backup: ConfigState) -> str:
    """Names of the tables with changes the backup lacks ("" when there are none)."""
    names = []
    for a, b in zip(live, backup, strict=True):
        if a[0] == "settings":
            if _settings_differ(a[1], b[1]):
                names.append("settings")
        elif a != b:
            names.append(a[0])
    return ", ".join(names)


def live_config(db_path: Path) -> ConfigState:
    con = sqlite3.connect(db_path, timeout=30)
    try:
        return _config_state(con)
    finally:
        con.close()


def _ro(path: Path) -> sqlite3.Connection:
    """Read a backup file without locks, -wal or -shm (backups are never written after they are complete)."""
    return sqlite3.connect(f"{path.resolve().as_uri()}?immutable=1", uri=True)


@dataclass(frozen=True)
class BackupCheck:
    path: Path
    revision: str | None
    problems: tuple[str, ...]
    activity: tuple[int, int] = (0, 0)
    config: ConfigState = ()

    @property
    def ok(self) -> bool:
        return not self.problems


def check_backup(path: Path) -> BackupCheck:
    """A backup is usable when SQLite's integrity_check passes, its revision is one this version knows, and it holds
    no objects of later revisions (a copy of a half-migrated database is not a good backup)."""
    if not path.is_file():
        return BackupCheck(path, None, ("the file does not exist",))
    try:
        con = _ro(path)
        try:
            rows = [str(r[0]) for r in con.execute("pragma integrity_check(20)")]
            rev = _revision(con)
            sig = sqlite_signature(con)
            act = _activity(con)
            conf = _config_state(con)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return BackupCheck(path, None, (f"not a readable SQLite database ({exc})",))
    problems: list[str] = []
    if rows != ["ok"]:
        problems.append(f"integrity_check: {'; '.join(rows[:3])}")
    _, sigs = expected_schemas()
    if rev is None:
        problems.append("no schema revision recorded")
    elif rev not in sigs:
        problems.append(f"revision {rev} is not known to this version")
    else:
        ahead = wrong_objects(sig, rev)
        if ahead:
            problems.append(f"copy of a half-migrated database (revision {rev} with {describe_objects(ahead)})")
    return BackupCheck(path, rev, tuple(problems), act, conf)


def _backup_order(f: Path) -> tuple[str, float]:
    return (f.name.rsplit("-", 1)[-1], f.stat().st_mtime)  # the UTC time in the name, as session.verified_backups


def list_backups(backup_dir: Path | None) -> list[BackupCheck]:
    """Every ``arrjanitor-*.db`` in the backups folder, usable or not (with the reason), newest first."""
    if backup_dir is None or not backup_dir.is_dir():
        return []
    return [check_backup(f) for f in sorted(backup_dir.glob("arrjanitor-*.db"), key=_backup_order, reverse=True)]


def newest_good_backup(backup_dir: Path | None, revision: str) -> BackupCheck | None:
    """Newest intact backup of ``revision`` (session.verified_backups) that is no copy of a half-migrated database."""
    for f in verified_backups(backup_dir, revision):
        b = check_backup(f)
        if b.ok and b.revision == revision:
            return b
    return None


def backup_for_half_migrated(backup_dir: Path | None, current: str | None) -> BackupCheck | None:
    """For a database half-migrated by an earlier build: the newest good backup of ``current``, else of the newest
    older revision. Older is needed for 2.0.0-rc.2 (0006 -> 0007 committed, then 0008 stopped half way: the only
    clean backup is the 0006 one taken before the first step; its later "backups" are copies of the half-migrated
    database). Restoring it loses nothing: no released version has 0007 or 0008 as its head, so such a database
    never served, and ``_check_restorable`` still refuses when the database has newer runs or audit entries."""
    order, _ = expected_schemas()
    if current not in order:
        return None
    for rev in reversed(order[: order.index(current) + 1]):
        good = newest_good_backup(backup_dir, rev)
        if good is not None:
            return good
    return None


def live_state(db_path: Path) -> tuple[str | None, Signature, tuple[int, int]]:
    con = sqlite3.connect(db_path, timeout=30)
    try:
        return _revision(con), sqlite_signature(con), _activity(con)
    finally:
        con.close()


def head_revision() -> str:
    return str(ScriptDirectory.from_config(alembic_config(None)).get_current_head())


def needs_recovery(db_path: Path, head: str | None = None) -> bool:
    """A marker is present, or the schema already holds objects of revisions after the recorded one (only looked at
    when the recorded revision is older than head: the normal start at head costs one small query)."""
    if marker_path(db_path).exists():
        return True
    if not db_path.exists():
        return False
    con = sqlite3.connect(db_path, timeout=30)
    try:
        rev = _revision(con)
        if rev is None or rev == (head or head_revision()):
            return False
        sig = sqlite_signature(con)
    finally:
        con.close()
    return bool(ahead_objects(sig, rev))


# ----------------------------------------------------------------------------------------- restore


def utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def keep_aside(db_path: Path) -> Path:
    """Copy the current database (with its WAL content) to ``arrjanitor.db.failed-<UTC>`` through SQLite."""
    aside = db_path.with_name(f"{db_path.name}{FAILED_INFIX}{utc_stamp()}")
    part = aside.with_name(aside.name + ".part")
    try:
        live = sqlite3.connect(db_path, timeout=30)
        try:
            dst = sqlite3.connect(part)
            try:
                live.backup(dst)
            finally:
                dst.close()
        finally:
            live.close()
        os.replace(part, aside)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return aside


def restore_into(db_path: Path, backup: Path) -> None:
    """Copy ``backup`` into the live database with SQLite's online backup API: one write transaction on the live
    file, so other connections see the old or the new content, and SQLite keeps its -wal/-shm consistent."""
    live = sqlite3.connect(db_path, timeout=30)
    try:
        src = _ro(backup)
        try:
            src.backup(live)
        finally:
            src.close()
        with contextlib.suppress(sqlite3.Error):  # a reader may hold the WAL; the content is already committed
            live.execute("pragma wal_checkpoint(TRUNCATE)")
    finally:
        live.close()


def _verify_restored(db_path: Path, revision: str) -> None:
    con = sqlite3.connect(db_path, timeout=30)
    try:
        rows = [str(r[0]) for r in con.execute("pragma integrity_check(20)")]
        rev = _revision(con)
        ahead = wrong_objects(sqlite_signature(con), rev)
    finally:
        con.close()
    if rows != ["ok"] or rev != revision or ahead:
        raise RecoveryRefusedError(
            f"the restored database does not verify (integrity_check {'; '.join(rows[:3])}, revision {rev}, "
            f"later objects {describe_objects(ahead) or 'none'}). {_manual_steps(db_path)}"
        )


def _check_restorable(db_path: Path, marker: Marker) -> BackupCheck:
    b = check_backup(Path(marker.backup))
    if not b.ok:
        raise RecoveryRefusedError(
            f"a migration from revision {marker.from_rev} did not finish, and its backup {marker.backup} cannot be "
            f"used: {'; '.join(b.problems)}. The database was not changed. {_manual_steps(db_path)}"
        )
    if b.revision != marker.from_rev:
        raise RecoveryRefusedError(
            f"a migration from revision {marker.from_rev} did not finish, but the backup {marker.backup} has "
            f"revision {b.revision}. The database was not changed. {_manual_steps(db_path)}"
        )
    _, _, act = live_state(db_path)
    if act[0] > b.activity[0] or act[1] > b.activity[1]:
        raise RecoveryRefusedError(
            f"the database has runs or audit entries newer than the backup {marker.backup} (run id {act[0]} > "
            f"{b.activity[0]} or audit id {act[1]} > {b.activity[1]}): restoring it would lose them, so it is not "
            f"done automatically. The database was not changed. {_manual_steps(db_path)}"
        )
    changed = config_differs(live_config(db_path), b.config)
    if changed:
        raise RecoveryRefusedError(
            f"the database's {changed} changed after the backup {marker.backup} was taken: restoring it would lose "
            f"those changes, so it is not done automatically. The database was not changed. {_manual_steps(db_path)}"
        )
    return b


@dataclass(frozen=True)
class Resume:
    """``recover`` found nothing to restore: migrate as usual; ``attempt`` goes into the new marker."""

    attempt: int = 1


def _consistency(db_path: Path) -> tuple[str | None, Signature, tuple[int, int], bool]:
    """(revision, wrong objects: of later revisions or missing from this one, (run id, audit id), quick_check ok)."""
    con = sqlite3.connect(db_path, timeout=30)
    try:
        rev = _revision(con)
        ahead = wrong_objects(sqlite_signature(con), rev)
        act = _activity(con)
        ok = [str(r[0]) for r in con.execute("pragma quick_check(5)")] == ["ok"]
    finally:
        con.close()
    return rev, ahead, act, ok


def _failed_twice_steps(db_path: Path) -> str:
    return (
        "The database is consistent (every migration step is one transaction): do NOT restore a backup. What to do: "
        "(1) stop the container; (2) free disk space if the log above says 'disk is full'; (3) delete "
        f"{marker_path(db_path)} and start again: it backs up and migrates once more. If it fails the same way, "
        "keep the folder as it is and report the log."
    )


def _manual_steps(db_path: Path) -> str:
    cfg = db_path.parent
    return (
        "What to do: (1) stop the container; (2) free disk space if the log above says 'disk is full'; (3) list the "
        f"verified backups with `docker run --rm -u <PUID>:<PGID> -v <your config folder>:{cfg} --entrypoint "
        "arrjanitor <image> restore-backup`; (4) restore the newest one marked 'ok' for the revision you were on "
        f"with `... restore-backup {cfg}/backups/<file>` (the current database is kept as "
        f"{db_path.name}{FAILED_INFIX}<time>); (5) start the container again: it backs up and migrates once more. "
        "If no backup is marked ok, keep the folder as it is and report the log."
    )


def recover(db_path: Path, current: str | None, head: str, backup_dir: Path | None) -> str | Resume:
    """Called at startup by ``session.migrate`` (after ``check_database``) when ``needs_recovery``. Returns head
    (nothing more to do), ``Resume`` (no restore: migrate as usual), or raises RecoveryRefusedError (startup must
    stop with EXIT_RESTORE_NEEDED) leaving the database as it is."""
    if not acquire_server_lock(db_path):
        raise RecoveryRefusedError(
            f"another ArrJanitor process holds {db_path.name}{LOCK_SUFFIX}; an interrupted migration is only "
            "recovered by the only process using this config folder. Stop the other container and start again."
        )
    remove_marker_tmp(db_path)
    marker, problem = load_marker(db_path)
    rev, ahead, act, ok = _consistency(db_path)
    if not ahead and ok:  # every object of its revision present, nothing of a later one
        return _consistent(db_path, rev, head, act, marker, problem)
    if problem:
        kept = set_marker_aside(db_path)
        log.warning("the migration marker cannot be read (%s); ignored, kept as %s", problem, kept)
    if marker is None:
        _, sig, _ = live_state(db_path)
        ahead = wrong_objects(sig, current)
        good = backup_for_half_migrated(backup_dir, current)
        log.warning(
            "database %s is at revision %s but already contains %s from a later migration that did not finish "
            "(written by an earlier version, no migration marker)",
            db_path,
            current,
            describe_objects(ahead),
        )
        if good is None:
            raise RecoveryRefusedError(
                f"database {db_path} is half-migrated (revision {current} with {describe_objects(ahead)}) and the "
                f"backups folder has no verified backup of revision {current} or older. The database was not changed. "
                f"{_manual_steps(db_path)}"
            )
        assert good.revision is not None
        reason = "half-migrated, no marker" + (
            "" if good.revision == current else f" (at {current}; backup of {good.revision})"
        )
        marker = Marker(good.revision, head, str(good.path), 1, datetime.now(UTC).isoformat(), reason)
        _check_restorable(db_path, marker)  # before the marker exists: a refusal here leaves no trace
        write_marker(db_path, marker)
    if marker.attempt >= 2:
        raise RecoveryRefusedError(
            f"the migration {marker.from_rev} -> {marker.to_rev} failed again after the backup {marker.backup} was "
            "restored automatically once; it is not tried again. The database is at the state that migration "
            f"left. {_manual_steps(db_path)}"
        )
    _check_restorable(db_path, marker)
    if marker.aside and Path(marker.aside).is_file():
        aside = Path(marker.aside)  # an earlier start copied it, then the restore failed and SQLite rolled it back
    else:
        try:
            aside = keep_aside(db_path)
        except (OSError, sqlite3.Error) as exc:
            raise RecoveryRefusedError(
                f"a migration from revision {marker.from_rev} did not finish; the backup {marker.backup} is ok, but "
                f"the current database could not be copied aside first ({exc}), so nothing was restored. Free disk "
                "space (about the size of the database) and start again."
            ) from exc
        marker = replace(marker, aside=str(aside))
        try:
            write_marker(db_path, marker)  # a restart loop (Docker restart policy) keeps one copy, not one per start
        except OSError as exc:
            log.warning("cannot record %s in the migration marker (%s)", aside, exc)
    try:
        restore_into(db_path, Path(marker.backup))
    except sqlite3.Error as exc:
        raise RecoveryRefusedError(
            f"restoring {marker.backup} failed ({exc}); SQLite rolled the copy back, the database is unchanged "
            f"(also kept as {aside}). {_manual_steps(db_path)}"
        ) from exc
    _verify_restored(db_path, marker.from_rev)
    log.warning(
        "a migration %s -> %s did not finish (%s, started %s); restored the verified backup %s (revision %s), the "
        "database as it was is kept as %s; retrying the migration once",
        marker.from_rev,
        marker.to_rev,
        marker.reason,
        marker.started_at,
        marker.backup,
        marker.from_rev,
        aside,
    )
    write_marker(db_path, replace(marker, attempt=2, activity=_consistency(db_path)[2]))
    try:
        upgrade(db_path)
    except Exception as exc:
        raise RecoveryRefusedError(
            f"the migration {marker.from_rev} -> {head} failed again after restoring {marker.backup}: "
            f"{exc.__class__.__name__}: {exc}. Every migration step is one transaction, so the database is at the "
            f"last step that completed. {_manual_steps(db_path)}"
        ) from exc
    clear_marker(db_path)
    log.info("database migrated %s -> %s after restoring %s", marker.from_rev, head, marker.backup)
    return head


def _consistent(
    db_path: Path, rev: str | None, head: str, act: tuple[int, int], marker: Marker | None, problem: str
) -> str | Resume:
    """A marker next to a consistent database: nothing is restored. Returns head (at head) or Resume."""
    if marker is not None:
        what = f"migration marker {marker.from_rev} -> {marker.to_rev} (attempt {marker.attempt})"
    else:
        what = f"unreadable migration marker ({problem or 'no content'})"
    same_history = marker is not None and marker.activity is not None and tuple(marker.activity) == act
    if rev != head and marker is not None and marker.attempt >= 2 and same_history:
        raise RecoveryRefusedError(
            f"the migration {marker.from_rev} -> {marker.to_rev} failed twice in a row; it is not tried again "
            f"automatically. The database is at revision {rev}. {_failed_twice_steps(db_path)}"
        )
    kept = set_marker_aside(db_path)
    log.warning(
        "%s found, but the database is consistent at revision %s (integrity ok, nothing of a later revision): "
        "nothing restored; the marker is kept as %s; %s",
        what,
        rev,
        kept,
        "starting normally" if rev == head else "migrating as usual",
    )
    if rev == head:
        return head
    return Resume(marker.attempt + 1 if marker is not None and same_history else 1)


def startup_recovery(db_path: Path, backup_dir: Path | None) -> int | None:
    """Before the server starts (``arrjanitor`` / ``serve``): take the server lock for the process lifetime and
    recover an interrupted migration. Returns an exit code to stop with, or None to start normally (the normal
    migration then runs in the app's lifespan, as before)."""
    if not acquire_server_lock(db_path):
        log.warning("another process holds %s%s; is a second ArrJanitor using this folder?", db_path, LOCK_SUFFIX)
    else:
        with contextlib.suppress(OSError):
            remove_marker_tmp(db_path)
    try:
        if not needs_recovery(db_path):
            return None
    except sqlite3.Error:
        return None  # unreadable: the normal startup check refuses it and names the newest backup
    from .session import migrate

    try:
        migrate(make_engine(db_path), backup_dir)
    except RecoveryRefusedError as exc:
        log.error("ArrJanitor did not start: %s", exc)
        return EXIT_RESTORE_NEEDED
    except DatabaseDamagedError as exc:
        log.error("%s", exc)
        return EXIT_STARTUP_FAILED
    except Exception:
        log.exception("ArrJanitor did not start: recovering the database failed")
        return EXIT_STARTUP_FAILED
    return None
