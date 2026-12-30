"""Logging: stdout (text or JSON lines) + rotating /config/logs/arrjanitor.log (5 x 5 MB), everything redacted.

Redaction works on the finished text, so it also covers tracebacks (exception texts and chained exceptions), stack
dumps and the texts of other libraries. A record with ``extra={"no_redact": True}`` (the one-time setup token) is shown
as it is in the container output only: ``docker logs`` is where the owner reads it. The log file gets it masked, and
handlers that send logs elsewhere must drop such a record.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import DISPLAY_VERSION

MASK = "********"
_NAME = (
    r"(?:api[_-]?key|apikey|x-api-key|x-plex-token|(?:set-)?cookie|sid|_session_id|authorization|proxy-authorization|"
    r"password|passwd|passkey|torrent_?pass|auth_?key|rss_?key|secret|token|setup token)"
)
_PATTERNS = [
    # SQLAlchemy appends the bound values of a failed statement to its error text
    (re.compile(r"\[parameters: .*\]"), "[parameters removed]"),
    # credentials in URLs
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*)://[^/\s:@]*:[^/\s@]+@"), rf"\1://{MASK}@"),
    # a cookie header holds several values, up to the end of the line or string
    (re.compile(r"(?i)\b((?:set-)?cookie)(\s*[:=]\s*)[^\n\"']+"), rf"\1\2{MASK}"),
    # name=value, name: value, "name": "value", 'name': 'value', ('name', 'value'), b'name', b'value'
    (
        re.compile(
            rf"(?i)\b({_NAME})(['\"]?\s*[:=]\s*|['\"]\s*,\s*)(?!\*{{8}})(b?\"[^\"]*\"|b?'[^']*'|(?:basic|bearer)\s+[^\s\"'&,;]+|[^\s\"'&,;]+)"
        ),
        rf"\1\2{MASK}",
    ),
    # passkeys in paths
    (re.compile(r"(?i)(/announce(?:\.php)?/|/)([0-9a-z]{24,})(/announce)?"), rf"\1{MASK}\3"),
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    """Masks the message of a record in place (tracebacks: ``RedactingFormatter``)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "no_redact", False):  # deliberate one-off output (the first-run setup token)
            return True
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        red = redact(msg)
        if red != msg:
            record.msg, record.args = red, None
        return True


class RedactingFormatter(logging.Formatter):
    """Masks the whole output. ``show_no_redact``: print ``no_redact`` records unchanged (stdout only)."""

    def __init__(self, *args: Any, show_no_redact: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.show_no_redact = show_no_redact

    def formatException(self, ei: Any) -> str:  # noqa: N802 - logging API; the result is cached on the record
        return redact(super().formatException(ei))

    def formatStack(self, stack_info: str) -> str:  # noqa: N802
        return redact(super().formatStack(stack_info))

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        if self.show_no_redact and getattr(record, "no_redact", False):
            return text
        return redact(text)


def message_parts(record: logging.LogRecord, *, show_no_redact: bool = False) -> tuple[str, str]:
    """(message, traceback or "") of a record, both redacted. Never raises: a bad format string gives the raw one."""
    try:
        msg = record.getMessage()
    except Exception:  # noqa: BLE001 - a wrong number of arguments must not lose the line
        msg = str(record.msg)
    if not (show_no_redact and getattr(record, "no_redact", False)):
        msg = redact(msg)
    fmt = RedactingFormatter()
    trace = record.exc_text or (fmt.formatException(record.exc_info) if record.exc_info else "")
    if record.stack_info:
        trace = "\n".join(x for x in (trace, fmt.formatStack(record.stack_info)) if x)
    return msg, redact(trace)


class JsonFormatter(logging.Formatter):
    """One JSON object per line, for people who collect container logs themselves: ``time`` (RFC 3339, UTC), ``app``,
    ``app_version``, ``level``, ``logger``, ``message``, ``exception`` and the structured ``fields``, if any."""

    def __init__(self, *, show_no_redact: bool = False) -> None:
        super().__init__()
        self.show_no_redact = show_no_redact

    def format(self, record: logging.LogRecord) -> str:
        message, trace = message_parts(record, show_no_redact=self.show_no_redact)
        out: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "app": "arrjanitor",
            "app_version": DISPLAY_VERSION,
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": message,
        }
        if trace:
            out["exception"] = trace
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict) and fields:
            out["fields"] = {str(k): redact(v) if isinstance(v, str) else v for k, v in fields.items()}
        return json.dumps(out, ensure_ascii=False, default=str)


def configure(level: str, log_dir: Path | None, *, stdout_format: str = "text") -> None:
    """``stdout_format``: "text" or "json" (container output only; the log file stays text)."""
    layout = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    stream = logging.StreamHandler()
    json_out = stdout_format == "json"
    stream.setFormatter(
        JsonFormatter(show_no_redact=True) if json_out else RedactingFormatter(layout, show_no_redact=True)
    )
    handlers: list[logging.Handler] = [stream]
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file = logging.handlers.RotatingFileHandler(
            log_dir / "arrjanitor.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file.setFormatter(RedactingFormatter(layout))
        handlers.append(file)
    root = logging.getLogger()
    root.setLevel(level.upper())
    for h in handlers:
        root.addHandler(h)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    # They log every request with its query (search terms) at INFO and response headers (session cookies) at DEBUG;
    # integrations/http.py logs the same requests without either.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
