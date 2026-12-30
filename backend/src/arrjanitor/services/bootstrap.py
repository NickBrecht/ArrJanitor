"""First-start seeding: settings defaults, API key, default rule. Idempotent."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.api.schemas import DEFAULT_RULE, NEW_INSTALLATION, SETTINGS_DEFAULTS
from arrjanitor.auth.passwords import new_api_key
from arrjanitor.db import models


def seed_defaults(session: Session) -> None:
    existing = {s.key for s in session.scalars(select(models.Setting))}
    defaults = SETTINGS_DEFAULTS if existing else SETTINGS_DEFAULTS | NEW_INSTALLATION  # SPEC 7.1 S5
    for key, value in defaults.items():
        if key not in existing:
            session.add(models.Setting(key=key, value=value))
    if "api_key" not in existing:
        session.add(models.Setting(key="api_key", value=new_api_key()))
    if session.scalar(select(models.Rule).where(models.Rule.is_default.is_(True))) is None:
        session.add(models.Rule(**DEFAULT_RULE))
    session.commit()


def get_settings(session: Session) -> dict:
    values = dict(SETTINGS_DEFAULTS)
    values.update({s.key: s.value for s in session.scalars(select(models.Setting))})
    return values
