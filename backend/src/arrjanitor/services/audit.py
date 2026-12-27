"""Write audit entries. Never pass secrets in message/details."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from arrjanitor.db import models


def audit(
    db: Session, *, actor: str, event: str, message: str, result: str | None = None, commit: bool = True, **fields: Any
) -> models.AuditEntry:
    entry = models.AuditEntry(actor=actor, event=event, message=message, result=result, **fields)
    db.add(entry)
    if commit:
        db.commit()
    return entry
