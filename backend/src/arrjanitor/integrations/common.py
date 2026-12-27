"""Small parsing helpers shared by arr clients and download-client adapters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

#: Unix timestamps at or above this are sentinels (e.g. qBittorrent's 4294967295 / -1 as uint32).
_MAX_EPOCH = 4_000_000_000


def parse_dt(value: Any) -> datetime | None:
    """ISO-8601 (".NET" style, 'Z' or offset, 0-7 fractional digits) -> aware UTC datetime, else None."""
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        # .NET may emit 7 fractional digits; trim to 6 and retry
        head, dot, rest = s.partition(".")
        if not dot:
            return None
        digits = "".join(ch for ch in rest if ch.isdigit())
        tail = rest[len(digits) :]
        try:
            dt = datetime.fromisoformat(f"{head}.{digits[:6]}{tail}")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)
    if dt.year <= 1:  # .NET DateTime.MinValue
        return None
    return dt


def epoch_to_dt(value: Any) -> datetime | None:
    """Unix epoch seconds -> aware UTC; 0, negatives, sentinels and junk -> None."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v <= 0 or v >= _MAX_EPOCH:
        return None
    return datetime.fromtimestamp(v, tz=UTC)


def seconds(value: Any) -> timedelta | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v < 0:
        return None
    return timedelta(seconds=int(v))


def to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def sanitize_tracker(url: Any) -> str | None:
    """Announce URL -> "scheme://host[:port]" with path, query, userinfo (passkeys!) removed.

    TorrentInfo.trackers only ever carries these sanitized forms, so a passkey never leaves the adapter.
    Pseudo entries such as qBittorrent's "** [DHT] **" and unparsable values return None.
    """
    if not isinstance(url, str) or "://" not in url:
        return None
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not host or not parts.scheme:
        return None
    host = host.lower()
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme.lower()}://{host}" + (f":{port}" if port else "")


def unique(values: Any) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for v in values:
        if v:
            seen.setdefault(v, None)
    return tuple(seen)
