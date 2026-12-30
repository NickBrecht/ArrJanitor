"""``python -m arrjanitor`` / ``arrjanitor``: run the server with uvicorn.

``arrjanitor reset-password [--username NAME] [--password-stdin]``: set a new admin password offline
(locked-out owner; see services/password_reset.py and docs/user/faq.md).

``arrjanitor restore-backup [FILE] [--force]``: list the backups (each verified) or restore one into the database
while the server is stopped (an interrupted migration that could not be recovered automatically; db/recovery.py).

Exit codes of the server: 3 startup failed (as uvicorn), 4 an interrupted migration needs a manual restore (the log
says how).
"""

from __future__ import annotations

import argparse
import getpass
import sys

import uvicorn

from .config import get_env_config
from .fsperms import harden_config_dir
from .logging_setup import configure


def main(argv: list[str] | None = None) -> int | None:
    parser = argparse.ArgumentParser(prog="arrjanitor", description="ArrJanitor server and maintenance commands.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the web server (default)")
    rp = sub.add_parser(
        "reset-password",
        help="set a new admin password and end all sessions (for a locked-out owner)",
        description="Sets a new admin password in the database and logs every browser out. "
        "Run it inside the container as the app user, e.g. "
        "docker exec -it -u 99:100 arrjanitor arrjanitor reset-password",
    )
    rp.add_argument("--username", help="admin account (default: the only one)")
    rp.add_argument("--password-stdin", action="store_true", help="read the new password from standard input")
    rb = sub.add_parser(
        "restore-backup",
        help="list the database backups, or restore one (server stopped)",
        description="Without FILE: lists the backups in the backups folder, newest first, each checked with SQLite's "
        "integrity_check and for its schema revision. With FILE: keeps the current database aside as "
        "arrjanitor.db.failed-<time> and copies FILE into it. Refused while the server runs.",
    )
    rb.add_argument("file", nargs="?", help="backup to restore, e.g. /config/backups/arrjanitor-0006-<time>.db")
    rb.add_argument(
        "--force", action="store_true", help="restore even if the database has newer history or changed settings"
    )
    args = parser.parse_args(argv)
    if args.command == "reset-password":
        return reset_password_command(args.username, args.password_stdin)
    if args.command == "restore-backup":
        from .services.restore_backup import restore_backup_command

        return restore_backup_command(args.file, force=args.force)
    return serve()


def serve() -> int | None:
    from .db.recovery import startup_recovery

    env = get_env_config()
    harden_config_dir(env.config_dir)  # before the log file is opened
    configure(env.log_level, env.log_dir, stdout_format=env.log_format)
    env.config_dir.mkdir(parents=True, exist_ok=True)
    code = startup_recovery(env.db_path, env.backup_dir)  # holds the server lock from here on
    if code is not None:
        return code
    uvicorn.run(
        "arrjanitor.app:create_app",
        factory=True,
        host=env.host,
        port=env.port,
        log_level=env.log_level.lower(),
        log_config=None,
        proxy_headers=False,
        server_header=False,
    )
    return None


def reset_password_command(username: str | None, from_stdin: bool) -> int:
    from .db.recovery import marker_path
    from .services.password_reset import ResetError, check_password, check_user, reset_password

    env = get_env_config()
    if marker_path(env.db_path).exists():
        print(
            "reset-password: a database migration is running or did not finish; nothing was changed. Wait until "
            "ArrJanitor has started, then run this again (if it does not start, its log says how to restore a backup)",
            file=sys.stderr,
        )
        return 1
    try:
        check_user(env.db_path)  # before asking for a password that could not be saved
        if from_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("New password: ")
            check_password(password)
            if getpass.getpass("Repeat new password: ") != password:
                raise ResetError("the passwords do not match")
        result = reset_password(env.config_dir, password, username)
    except ResetError as exc:
        print(f"reset-password: {exc}", file=sys.stderr)
        return 1
    print(
        f"Password changed for {result.username!r}; {result.sessions_ended} session(s) ended. "
        "Log in with the new password (a login lockout from wrong attempts ends after 5 minutes)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
