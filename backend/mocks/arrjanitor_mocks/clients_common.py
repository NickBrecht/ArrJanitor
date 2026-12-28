"""Helpers shared by the download-client mocks."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from .world import ClientState, Torrent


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


def faulty_files(t: Torrent, entries: list[dict], name_key: str, size_key: str, not_a_list: object = None) -> object:
    """Apply ``t.file_fault`` to the client's rendered file entries (what a client with a broken file list sends)."""
    fault = t.file_fault
    if fault is None:
        return entries
    if fault == "not_a_list":
        return not_a_list
    e = entries[t.file_fault_index]
    if fault == "missing_size":
        e.pop(size_key, None)
    elif fault == "negative_size":
        e[size_key] = -1
    elif fault == "text_size":
        e[size_key] = "unknown"
    elif fault == "missing_name":
        e.pop(name_key, None)
    return entries


def tracker_result(t: Torrent, index: int) -> tuple[str, str]:
    """(kind, text) of tracker ``index``: kind is none | sent | ok | warning | error."""
    raw = t.tracker_status if index == t.tracker_status_index else "Announce OK"
    if not raw:
        return "none", ""
    if raw == "Announce Sent":
        return "sent", ""
    if raw.startswith("Warning: "):
        return "warning", raw.removeprefix("Warning: ")
    if raw.startswith("Error: "):
        return "error", raw.removeprefix("Error: ")
    return "ok", ""


def faulty_rows(c: ClientState, rows: list[Any], hash_key: str | None, path_key: str) -> list[Any]:
    """Apply ``c.list_fault`` to the last row of a full listing."""
    if not rows or c.list_fault in (None, "empty"):
        return rows
    last = rows[-1]
    if c.list_fault == "malformed_row":
        return [*rows[:-1], None]
    drop = path_key if c.list_fault == "missing_save_path" else hash_key
    return [*rows[:-1], {k: v for k, v in last.items() if k != drop}]
