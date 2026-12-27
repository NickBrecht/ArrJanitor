"""Engine/session factory, startup integrity check and migration (with a verified pre-migration backup).

Never open the live database file (or its -wal / -shm) by path with anything but SQLite inside a process that has
a connection to it: closing ANY descriptor of the file drops every POSIX lock the process holds on it, and the next
process that opens the database (``arrjanitor reset-password``, a ``sqlite3`` read) can then checkpoint and remove
the WAL under the server's feet ("database disk image is malformed"). Backups use the SQLite online backup API
through a connection of the engine; file-system helpers only ``stat``/``chmod`` (no open).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

log = logging.getLogger(__name__)
MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def make_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return engine


def alembic_config(engine: Engine) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.attributes["engine"] = engine
    return cfg


class DatabaseDamagedError(RuntimeError):
    """The database (or a fresh backup of it) fails ``PRAGMA integrity_check``; the message says what to do."""


def integrity_problems(engine: Engine, *, quick: bool = False) -> list[str]:
    """[] when the database is intact, else the first lines SQLite reports."""
    pragma = "quick_check" if quick else "integrity_check"
    try:
        with engine.connect() as conn:
            rows = [str(r[0]) for r in conn.exec_driver_sql(f"PRAGMA {pragma}(20)")]
    except Exception as exc:  # noqa: BLE001 - "file is not a database", "malformed" while reading the schema
        return [f"{exc.__class__.__name__}: {exc}"]
    return [] if rows == ["ok"] else rows


def newest_backup(backup_dir: Path | None) -> Path | None:
    if backup_dir is None or not backup_dir.is_dir():
        return None
    found = sorted(backup_dir.glob("arrjanitor-*.db"), key=lambda f: f.stat().st_mtime)
    return found[-1] if found else None


def check_database(engine: Engine, backup_dir: Path | None) -> None:
    """Refuse to serve (or migrate) a damaged database, naming the newest backup."""
    problems = integrity_problems(engine)
    if not problems:
        return
    backup = newest_backup(backup_dir)
    hint = (
        f"newest backup: {backup} (stop the container, keep the damaged file aside, copy the backup to "
        f"{engine.url.database}, start again)"
        if backup is not None
        else "no backup found in the backups folder"
    )
    raise DatabaseDamagedError(
        f"database {engine.url.database} is damaged (integrity_check: {'; '.join(problems[:3])}); not starting. {hint}"
    )


def _check_copy(con: sqlite3.Connection) -> list[str]:
    return [str(r[0]) for r in con.execute("PRAGMA integrity_check(20)")]


def backup_database(engine: Engine, target: Path) -> None:
    """Online backup through one of the engine's own connections (consistent with the WAL, no file opened by path),
    then ``integrity_check`` on the copy. A copy that fails the check is deleted and the migration does not run."""
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = engine.raw_connection()
    try:
        dst = sqlite3.connect(target)
        try:
            raw.driver_connection.backup(dst)  # type: ignore[union-attr]
            rows = _check_copy(dst)
        finally:
            dst.close()
    finally:
        raw.close()
    if rows != ["ok"]:
        target.unlink(missing_ok=True)
        raise DatabaseDamagedError(f"the pre-migration backup {target} failed integrity_check: {'; '.join(rows[:3])}")


def migrate(engine: Engine, backup_dir: Path | None = None) -> str | None:
    """Integrity check, then upgrade to head. If the DB already has a revision older than head, back it up to
    backup_dir first (verified). The engine's pool is disposed at the end: the caller serves from a fresh engine."""
    try:
        cfg = alembic_config(engine)
        head = ScriptDirectory.from_config(cfg).get_current_head()
        db_file = engine.url.database
        if db_file and Path(db_file).exists():
            check_database(engine, backup_dir)
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
        if current != head:
            if current is not None and backup_dir is not None:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                target = backup_dir / f"arrjanitor-{current}-{stamp}.db"
                backup_database(engine, target)
                log.info("database backed up to %s before migration (integrity_check ok)", target)
            command.upgrade(cfg, "head")
            log.info("database migrated %s -> %s", current, head)
        return head
    finally:
        engine.dispose()


def make_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    with factory() as session:
        yield session
