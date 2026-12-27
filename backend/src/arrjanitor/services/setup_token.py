"""One-time first-run setup token (SPEC 8.1, security F1).

Until an admin exists, ``POST /auth/setup`` requires this token. It is printed once per start to the log and
kept in ``<config>/setup-token`` (0600) so a restart shows the same token; the file is deleted after setup.
"""

from __future__ import annotations

import contextlib
import hmac
import logging
import os
import re
import secrets
from pathlib import Path

log = logging.getLogger("arrjanitor")
_VALID = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def ensure_setup_token(path: Path, admin_exists: bool) -> str | None:
    """Return the active token (None once an admin exists) and log it; creates the file if needed."""
    if admin_exists:
        discard_setup_token(path)
        return None
    token = None
    with contextlib.suppress(OSError, UnicodeDecodeError):
        existing = path.read_text(encoding="ascii").strip()
        if _VALID.match(existing):
            token = existing
    if token is None:
        token = secrets.token_urlsafe(24)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(token + "\n")
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    log.warning(
        "Setup token: %s (first-run setup needs it; also stored in %s until setup is done)",
        token,
        path,
        extra={"no_redact": True},
    )
    return token


def token_matches(expected: str | None, given: str) -> bool:
    return expected is not None and hmac.compare_digest(expected.encode(), given.strip().encode())


def discard_setup_token(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
