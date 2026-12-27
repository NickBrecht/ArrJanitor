"""Helpers shared by the download-client mocks."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from urllib.parse import urlsplit

from .world import Torrent


def epoch(dt: datetime | None) -> int:
    return int(dt.timestamp()) if dt else 0


def new_session() -> str:
    return secrets.token_hex(16)


def host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def content_root(t: Torrent) -> str:
    """Top-level data path: save_path/<top folder> for multi-file, save_path/<file> for single-file."""
    first = t.files[0].path if t.files else t.name
    top = first.split("/", 1)[0]
    return f"{t.save_path.rstrip('/')}/{top}"


DELUGE_LABEL_RE = re.compile(r"^[a-z0-9_\-]+$")
