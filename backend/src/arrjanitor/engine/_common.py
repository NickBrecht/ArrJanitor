"""Small helpers shared by the engine modules (no I/O, stdlib only)."""

from __future__ import annotations

import posixpath
import unicodedata
from collections.abc import Iterable
from datetime import UTC, datetime

from arrjanitor.contracts.models import MediaType, TorrentInfo, normalize_path


def as_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime.

    Contract datetimes are aware UTC. A naive value is a bug upstream; it is interpreted as UTC (the *arr
    APIs always send ``Z``) rather than crashing the whole run on one bad record.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def require_aware(value: datetime, name: str) -> datetime:
    """``now``/clock values come from our own runner: a naive one is a programming error."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def fmt_dt(value: datetime) -> str:
    return as_utc(value).strftime("%Y-%m-%d %H:%M UTC")


def fmt_hours(seconds: float) -> str:
    hours = seconds / 3600
    if abs(hours) >= 48:
        return f"{hours / 24:.1f} days"
    return f"{hours:.1f} h"


def noun(media_types: Iterable[MediaType], count: int) -> str:
    kinds = set(media_types)
    if kinds == {MediaType.EPISODE}:
        base = "episode"
    elif kinds == {MediaType.MOVIE}:
        base = "movie"
    else:
        base = "item"
    return base if count == 1 else base + "s"


def title_list(titles: list[str], limit: int = 3) -> str:
    shown = ", ".join(titles[:limit])
    extra = len(titles) - limit
    return f"{shown} (+{extra} more)" if extra > 0 else shown


def fold_name(name: str) -> str:
    return unicodedata.normalize("NFC", name.strip()).casefold()


def known_size(size: int | None) -> int | None:
    """``size``, or None when it is unknown. Clients report 0 for a torrent whose size they do not know yet (a magnet
    still fetching its metadata, SPEC 6.4); a size that is not positive never tells two files apart."""
    return size if isinstance(size, int) and size > 0 else None


def torrent_files(t: TorrentInfo) -> list[tuple[str, int | None]]:
    """(case-folded base name, size or None) of every file of ``t``, plus always the file-less fallback
    (basename(content_path), size_bytes).

    Keeping the fallback even when a file list is known makes every name/size check monotonic in file lists
    (SPEC 4.4): fetching files can only add matches, never remove one the file-less run had.
    """
    out: list[tuple[str, int | None]] = []
    if t.files:
        sizes = t.file_sizes if t.file_sizes is not None and len(t.file_sizes) == len(t.files) else None
        for i, f in enumerate(t.files):
            name = posixpath.basename((normalize_path(f) or "").rstrip("/"))
            if name:
                out.append((fold_name(name), None if sizes is None else sizes[i]))
    base = posixpath.basename(normalize_path(t.content_path) or "") or t.name
    fallback = (fold_name(base), t.size_bytes)
    if fallback not in out:
        out.append(fallback)
    return out
