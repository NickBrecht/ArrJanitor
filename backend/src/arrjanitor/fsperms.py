"""Owner-only permissions for everything in the config dir that can hold secrets (SPEC 8.8, security F4).

The DB holds every API key and password, backups are copies of it, and logs may hold host names and errors.
Unraid's UMASK=022 would make them world-readable, so the process umask is forced to 077 and files left by
older versions are tightened at startup. Only the config dir's own mode is left alone (it is the mount point).
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

FILE_MODE = 0o600
DIR_MODE = 0o700


def restrict_umask() -> None:
    os.umask(0o077)


def harden_config_dir(config_dir: Path) -> None:
    restrict_umask()
    if not config_dir.is_dir():
        return
    for name in ("logs", "backups"):
        d = config_dir / name
        if d.is_dir():
            _chmod(d, DIR_MODE)
            for f in d.iterdir():
                if f.is_file() and not f.is_symlink():
                    _chmod(f, FILE_MODE)
    for f in config_dir.iterdir():
        if f.is_file() and not f.is_symlink() and (f.name.startswith("arrjanitor.db") or f.name == "setup-token"):
            _chmod(f, FILE_MODE)


def _chmod(path: Path, mode: int) -> None:
    with contextlib.suppress(OSError):  # read-only mounts / foreign owner: best effort, never fatal
        if path.stat().st_mode & 0o777 != mode:
            path.chmod(mode)
