"""DB rows -> contract objects (configs, policy)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.contracts import models as c
from arrjanitor.db import models


def arr_config(row: models.ArrInstance, *, url: str | None = None, api_key: str | None = None) -> c.ArrInstanceConfig:
    return c.ArrInstanceConfig(
        id=row.id or 0,
        name=row.name,
        kind=c.ArrKind(row.kind),
        url=url or row.url,
        api_key=api_key if api_key is not None else row.api_key,
        timeout_s=row.timeout_s,
        verify_tls=row.verify_tls,
    )


def client_config(row: models.DownloadClient) -> c.DownloadClientConfig:
    return c.DownloadClientConfig(
        id=row.id or 0,
        name=row.name,
        kind=c.ClientKind(row.kind),
        url=row.url,
        username=row.username,
        password=row.password,
        timeout_s=row.timeout_s,
        verify_tls=row.verify_tls,
    )


def _hours(v: float | None) -> timedelta | None:
    return None if v is None else timedelta(hours=v)


def ordered_rules(db: Session) -> list[models.Rule]:
    rows = list(db.scalars(select(models.Rule)))
    return sorted(rows, key=lambda r: (r.is_default, r.priority, r.id))


def policy(db: Session, settings: dict) -> c.Policy:
    rules = tuple(
        c.Rule(
            id=r.id,
            name=r.name,
            is_default=r.is_default,
            priority=r.priority,
            tracker_patterns=tuple(r.tracker_patterns or ()),
            min_seed_time=_hours(r.min_seed_time_hours),
            min_ratio=r.min_ratio,
            seed_requirement=c.SeedRequirement(r.seed_requirement),
            grace=timedelta(hours=r.grace_hours),
            action=c.RuleAction(r.action),
            action_tag=r.action_tag,
            enabled=r.enabled,
            rare_max_seeders=r.rare_max_seeders,
        )
        for r in ordered_rules(db)
    )
    exclusions = tuple(
        c.Exclusion(kind=c.ExclusionKind(e.kind), value=e.value) for e in db.scalars(select(models.Exclusion))
    )
    return c.Policy(
        rules=rules,
        exclusions=exclusions,
        cross_seed_policy=c.CrossSeedPolicy(settings["cross_seed_policy"]),
        max_actions_per_run=int(settings["max_actions_per_run"]),
        cross_seeds_use_hardlinks=settings.get("cross_seeds_use_hardlinks") is True,
        clean_cross_seeds=settings.get("clean_cross_seeds") is True,
        rare_max_seeders=int(settings["rare_max_seeders"]) if settings.get("protect_rare") is True else None,
    )


def media_server_config(
    row: models.MediaServer, *, url: str | None = None, token: str | None = None
) -> c.MediaServerConfig:
    return c.MediaServerConfig(
        id=row.id or 0,
        name=row.name,
        kind=c.MediaServerKind(row.kind),
        url=url or row.url,
        token=token if token is not None else row.token,
        path_mappings=tuple(c.PathMapping(m["server_prefix"], m["arr_prefix"]) for m in (row.path_mappings or [])),
        timeout_s=row.timeout_s,
        verify_tls=row.verify_tls,
    )
