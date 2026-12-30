"""Write audit entries. Never pass secrets in message/details."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from arrjanitor.db import models

from . import events


def audit(
    db: Session,
    *,
    actor: str,
    event: str,
    message: str,
    result: str | None = None,
    commit: bool = True,
    log_fields: dict[str, Any] | None = None,
    **fields: Any,
) -> models.AuditEntry:
    entry = models.AuditEntry(actor=actor, event=event, message=message, result=result, **fields)
    db.add(entry)
    events.queue_audit(db, entry, log_fields or {})  # sent after the commit (SPEC 11.1)
    if commit:
        db.commit()
    return entry
