"""Log entries as bytes.

GELF 1.1 (https://go2docs.graylog.org/current/getting_in_log_data/gelf_format.html): one JSON object; additional fields
start with "_". Over UDP a message larger than one packet is gzipped and, if still too large, sent in chunks (12 bytes
header, at most 128, all within 5 s). Over TCP messages end with a NUL byte and are not compressed.

Syslog: RFC 5424 (https://www.rfc-editor.org/rfc/rfc5424). TCP framing: with TLS octet counting, which RFC 5425
requires; without TLS one entry per line, which every receiver understands.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

APP = "arrjanitor"
CHUNK_BYTES = 1420  # fits an Ethernet packet with room for a VPN or VLAN header
CHUNK_HEADER = 12
CHUNK_MAX = 128
MAX_BYTES = 32 * 1024  # one entry; longer texts are cut (receivers index at most about this much per field)
SYSLOG_UDP_MAX = 2048  # RFC 5424 6.1: receivers should accept this much
SYSLOG_TCP_MAX = 8192  # the usual default limit of receivers
CUT = " [cut]"
_FIELD_BAD = re.compile(r"[^\w.\-]", re.ASCII)
_SEVERITY = ((50, 2), (40, 3), (30, 4), (20, 6))  # logging level -> syslog severity (also GELF "level")
# 32473 is the number RFC 5612 reserves for examples: we have none of our own, and an id without "@" is not allowed
_SD_ID = "arrjanitor@32473"


@dataclass(frozen=True, slots=True)
class Entry:
    """One finished log entry: redacted, and without torrent names if the target does not want them."""

    created: float  # epoch seconds
    level: int  # logging level
    logger: str
    message: str
    details: str = ""  # traceback
    fields: Mapping[str, str | int | float] = field(default_factory=dict)


def severity(level: int) -> int:
    return next((s for lvl, s in _SEVERITY if level >= lvl), 7)


def field_name(name: str) -> str:
    """Our fields are all named ``aj_...``: no clash with a receiver's own names (_id, _source, _gl2_...)."""
    n = _FIELD_BAD.sub("_", str(name)).strip("_") or "field"
    return n if n.startswith("aj_") else f"aj_{n}"


def field_value(value: Any) -> str | int | float | None:
    """A field keeps one type for good: receivers fix it with the first value. Truth values as text, lists joined."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list | tuple | set | frozenset):
        return ", ".join(str(v) for v in value)
    return str(value)


def _cut(text: str, limit: int) -> str:
    """At most ``limit`` UTF-8 bytes, never inside a character."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= limit:
        return text
    return raw[: max(0, limit - len(CUT))].decode("utf-8", "ignore") + CUT


# ------------------------------------------------------------------------------------------------ GELF
def gelf(e: Entry, source: str) -> bytes:
    text_max = MAX_BYTES // 4
    while True:
        first, _, rest = e.message.partition("\n")
        out: dict[str, Any] = {
            "version": "1.1",
            "host": source or APP,
            "short_message": _cut(first.strip() or "(empty)", min(text_max, 1024)),
            "timestamp": round(e.created, 3),
            "level": severity(e.level),
            "_aj_app": APP,
            "_aj_logger": e.logger,
        }
        full = "\n".join(
            x for x in (e.message if rest or len(first.encode("utf-8", "replace")) > 1024 else "", e.details) if x
        )
        if full:
            out["full_message"] = _cut(full, text_max * 2)
        for k, v in e.fields.items():
            out[f"_{field_name(k)}"] = _cut(v, text_max // 4) if isinstance(v, str) else v
        raw = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
        if len(raw) <= MAX_BYTES or text_max < 64:
            return raw
        text_max //= 2  # escaping made it longer than counted, or there are very many fields


def gelf_datagrams(raw: bytes) -> list[bytes]:
    if len(raw) > CHUNK_BYTES:
        raw = gzip.compress(raw, mtime=0)
    if len(raw) <= CHUNK_BYTES:
        return [raw]
    size = CHUNK_BYTES - CHUNK_HEADER
    parts = [raw[i : i + size] for i in range(0, len(raw), size)]
    if len(parts) > CHUNK_MAX:  # cannot happen below MAX_BYTES
        return []
    msg_id = os.urandom(8)
    return [b"\x1e\x0f" + msg_id + bytes((i, len(parts))) + p for i, p in enumerate(parts)]


def gelf_frame(raw: bytes) -> bytes:
    return raw + b"\x00"  # JSON escapes NUL, so it cannot occur inside


# ---------------------------------------------------------------------------------------------- syslog
def _ascii(text: str, limit: int) -> str:
    return "".join(c for c in text if "!" <= c <= "~")[:limit] or "-"


def _sd_value(value: Any) -> str:
    return re.sub(r'(["\\\]])', r"\\\1", " ".join(str(value).split()))


def syslog(e: Entry, source: str, *, facility: int, limit: int) -> bytes:
    """One line: line breaks become " | " (a line break ends an entry over plain TCP)."""
    stamp = datetime.fromtimestamp(e.created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    head = f"<{facility * 8 + severity(e.level)}>1 {stamp} {_ascii(source, 255)} {APP} - {_ascii(e.logger, 32)} "
    params = "".join(f' {_ascii(field_name(k), 32)}="{_sd_value(v)}"' for k, v in e.fields.items())
    text = "\n".join(x for x in (e.message, e.details) if x)
    text = " | ".join(line.rstrip() for line in text.splitlines() if line.strip())
    text = "".join(c if c.isprintable() else " " for c in text)
    sd = f"[{_SD_ID}{params}]" if params and len((head + params).encode()) + 64 < limit // 2 else "-"
    room = limit - len(f"{head}{sd} ".encode())
    return f"{head}{sd} {_cut(text, room)}".encode("utf-8", "replace")


def syslog_frame(raw: bytes, *, octet_counting: bool) -> bytes:
    return str(len(raw)).encode() + b" " + raw if octet_counting else raw + b"\n"
