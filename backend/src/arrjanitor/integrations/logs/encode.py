"""Log events as bytes.

GELF 1.1 (https://go2docs.graylog.org/current/getting_in_log_data/gelf_format.html): one JSON object; additional fields
start with "_". Over UDP a message larger than one packet is gzipped and, if still too large, sent in chunks (12 bytes
header, at most 128, all within 5 s). Over TCP messages end with a NUL byte and are not compressed.

Syslog: RFC 5424 (https://www.rfc-editor.org/rfc/rfc5424). Over TCP the length comes first (octet counting, RFC 6587,
which RFC 5425 requires with TLS).
"""

from __future__ import annotations

import gzip
import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from arrjanitor import DISPLAY_VERSION
from arrjanitor.contracts.events import LogEvent, LogLevel

APP = "arrjanitor"
CHUNK_BYTES = 1420  # fits an Ethernet packet with room for a VPN or VLAN header
CHUNK_HEADER = 12
CHUNK_MAX = 128
MAX_BYTES = 32 * 1024  # one event; longer texts are cut (receivers index at most about this much per field)
SYSLOG_UDP_MAX = 2048  # RFC 5424 6.1: receivers should accept this much
SYSLOG_TCP_MAX = 8192  # the usual default limit of receivers
CUT = " [cut]"
FACILITY = 16  # local0
_FIELD_BAD = re.compile(r"[^\w.\-]", re.ASCII)
SEVERITY = {LogLevel.ERROR: 3, LogLevel.WARNING: 4, LogLevel.INFO: 6, LogLevel.DEBUG: 7}  # syslog; also GELF "level"
# 32473 is the number RFC 5612 reserves for examples: we have none of our own, and an id without "@" is not allowed
_SD_ID = "arrjanitor@32473"
Value = str | int | float


def field_name(name: str) -> str:
    """Our fields are all named ``aj_...``: no clash with a receiver's own names (_id, _source, _gl2_...)."""
    n = _FIELD_BAD.sub("_", str(name)).strip("_") or "field"
    return n if n.startswith("aj_") else f"aj_{n}"


def field_value(value: Any) -> Value | None:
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


def flat_fields(e: LogEvent) -> dict[str, Value]:
    """name -> value, with the prefix; a map ``counts`` becomes ``counts_<key>``."""
    out: dict[str, Value] = {"aj_app": APP, "aj_app_version": DISPLAY_VERSION, "aj_event": e.event.value}
    for k, v in e.fields.items():
        items = {f"{k}_{kk}": vv for kk, vv in v.items()} if isinstance(v, Mapping) else {k: v}
        for name, raw in items.items():
            value = field_value(raw)
            if value is not None:
                out[field_name(name)] = value
    return out


def _cut(text: str, limit: int) -> str:
    """At most ``limit`` UTF-8 bytes, never inside a character."""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= limit:
        return text
    return raw[: max(0, limit - len(CUT))].decode("utf-8", "ignore") + CUT


# ------------------------------------------------------------------------------------------------ GELF
def gelf(e: LogEvent, source: str) -> bytes:
    fields = flat_fields(e)
    detail = e.fields.get("detail")
    text_max = MAX_BYTES // 4
    while True:
        short = " ".join(e.message.split()) or e.event.value
        out: dict[str, Any] = {
            "version": "1.1",
            "host": source or APP,
            "short_message": _cut(short, min(text_max, 1024)),
            "timestamp": round(e.ts.timestamp(), 3),
            "level": SEVERITY[e.level],
        }
        if isinstance(detail, str) and detail:
            out["full_message"] = _cut(detail, text_max * 2)
        for k, v in fields.items():
            if k != "aj_detail":
                out[f"_{k}"] = _cut(v, text_max // 4) if isinstance(v, str) else v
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


def syslog(e: LogEvent, source: str, *, limit: int) -> bytes:
    """One line: line breaks become spaces. Fields that would leave no room for the text go, the longest first."""
    stamp = e.ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    head = f"<{FACILITY * 8 + SEVERITY[e.level]}>1 {stamp} {_ascii(source, 255)} {APP} - {_ascii(e.event.value, 32)} "
    params = {k: f' {_ascii(k, 32)}="{_sd_value(v)}"' for k, v in flat_fields(e).items()}
    while params and len(head) + len("".join(params.values()).encode("utf-8", "replace")) > limit * 3 // 4:
        del params[max(params, key=lambda k: len(params[k]))]
    sd = f"[{_SD_ID}{''.join(params.values())}]" if params else "-"
    text = "".join(c if c.isprintable() else " " for c in " ".join(e.message.split()))
    room = limit - len(f"{head}{sd} ".encode("utf-8", "replace"))
    return f"{head}{sd} {_cut(text, room)}".encode("utf-8", "replace")


def syslog_frame(raw: bytes) -> bytes:
    return str(len(raw)).encode() + b" " + raw
