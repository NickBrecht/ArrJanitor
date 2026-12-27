"""Offline password reset for a locked-out owner: ``arrjanitor reset-password`` inside the container.

Sets a new password for the admin account directly in the database, ends every session (all browsers must log in
again) and writes an audit entry. It never creates a database or an account: before first-run setup there is
nothing to reset (use the setup token). It does not migrate either: the server does that at startup, with a backup.
Whoever can run commands in the container can already read the database, so this adds no new access.

Safe while the server runs: it is a separate process that opens the database only through SQLite (WAL, busy
timeout), writes in one short transaction and touches no file of the database by path. It refuses a database that
fails ``quick_check`` instead of writing into it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import delete, select

from arrjanitor.auth.passwords import hash_password
from arrjanitor.db import models
from arrjanitor.db.session import alembic_config, integrity_problems, make_engine, make_sessionmaker
from arrjanitor.fsperms import harden_config_dir
from arrjanitor.services.audit import audit

MIN_LEN, MAX_LEN = 8, 256  # same as setup and PUT /auth/password


class ResetError(Exception):
    """Reset refused; the message is shown to the user as is."""


@dataclass(frozen=True)
class ResetResult:
    username: str
    sessions_ended: int


def check_password(password: str) -> None:
    if not MIN_LEN <= len(password) <= MAX_LEN:
        raise ResetError(f"the password must be {MIN_LEN} to {MAX_LEN} characters long")


def check_user(db_path: Path) -> None:
    """Refuse root when the database belongs to another user: files root creates (WAL/SHM) would lock the app out."""
    if not db_path.exists():
        return
    st = db_path.stat()
    if os.geteuid() == 0 and st.st_uid != 0:
        raise ResetError(
            f"do not run this as root; run it as the app user, e.g. "
            f"docker exec -it -u {st.st_uid}:{st.st_gid} <container> arrjanitor reset-password"
        )


def reset_password(config_dir: Path, password: str, username: str | None = None) -> ResetResult:
    check_password(password)
    db_path = config_dir / "arrjanitor.db"
    if not db_path.exists():
        raise ResetError(f"no database at {db_path}: start ArrJanitor and complete first-run setup instead")
    check_user(db_path)
    harden_config_dir(config_dir)  # umask 077 for anything SQLite creates now
    engine = make_engine(db_path)
    try:
        problems = integrity_problems(engine, quick=True)
        if problems:
            raise ResetError(
                f"the database fails SQLite's quick_check ({'; '.join(problems[:3])}); nothing was changed. Stop "
                "the app and restore the newest file from the backups folder (see the install guide)"
            )
        cfg = alembic_config(engine)
        head = ScriptDirectory.from_config(cfg).get_current_head()
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
        if current != head:
            raise ResetError(
                f"database revision {current} does not match this version ({head}); start the app once so it "
                "migrates the database, then run this again"
            )
        with make_sessionmaker(engine)() as db:
            users = list(db.scalars(select(models.AdminUser).order_by(models.AdminUser.id)))
            if not users:
                raise ResetError("no admin account yet: complete first-run setup with the setup token instead")
            if username is not None:
                matches = [u for u in users if u.username == username]
                if not matches:
                    raise ResetError(f"no admin account named {username!r}")
                user = matches[0]
            elif len(users) == 1:
                user = users[0]
            else:  # not possible today (single admin), kept explicit
                raise ResetError("several admin accounts exist; pass --username")
            user.password_hash = hash_password(password)
            user.password_changed_at = datetime.now(UTC)
            ended = db.execute(delete(models.AuthSession)).rowcount or 0
            db.commit()
            audit(
                db,
                actor="cli",
                event="auth",
                result="ok",
                message=f"password reset from the command line for {user.username!r}; {ended} session(s) ended",
            )
            return ResetResult(user.username, ended)
    finally:
        engine.dispose()
