"""Logging: stdout + rotating /config/logs/arrjanitor.log (5 x 5 MB), with a redaction filter."""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path

_PATTERNS = [
    (
        re.compile(r"(?i)\b(api[_-]?key|apikey|password|passkey|token|x-api-key)(\"?\s*[:=]\s*\"?)([^\s\"&,;]+)"),
        r"\1\2********",
    ),
    (re.compile(r"(?i)(https?|udp)://[^/\s:@]+:[^/\s@]+@"), r"\1://********@"),  # credentials in URLs
    (re.compile(r"(?i)(/announce(?:\.php)?/|/)([0-9a-z]{24,})(/announce)?"), r"\1********\3"),  # passkeys in paths
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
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


def configure(level: str, log_dir: Path | None) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_dir / "arrjanitor.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
        )
    root = logging.getLogger()
    root.setLevel(level.upper())
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(RedactingFilter())
        root.addHandler(h)
    logging.getLogger("alembic").setLevel(logging.WARNING)
