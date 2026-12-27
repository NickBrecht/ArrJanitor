"""``python -m arrjanitor`` / ``arrjanitor``: run the server with uvicorn.

``arrjanitor reset-password [--username NAME] [--password-stdin]``: set a new admin password offline
(locked-out owner; see services/password_reset.py and docs/user/faq.md).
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
    args = parser.parse_args(argv)
    if args.command == "reset-password":
        return reset_password_command(args.username, args.password_stdin)
    serve()
    return None


def serve() -> None:
    env = get_env_config()
    harden_config_dir(env.config_dir)  # before the log file is opened
    configure(env.log_level, env.log_dir)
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


def reset_password_command(username: str | None, from_stdin: bool) -> int:
    from .services.password_reset import ResetError, check_password, check_user, reset_password

    env = get_env_config()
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
