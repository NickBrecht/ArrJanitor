"""ORM rows -> response models. The only place secrets are masked."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session
from sqlalchemy.sql import Select

from arrjanitor.db import models

from .schemas import (
    MASK,
    AuditOut,
    CandidateOut,
    ClientOut,
    ExclusionOut,
    InstanceOut,
    MediaServerOut,
    RuleOut,
    RunOut,
    TorrentOut,
)


def instance_out(r: models.ArrInstance) -> InstanceOut:
    return InstanceOut(
        id=r.id,
        name=r.name,
        kind=r.kind,
        url=r.url,
        api_key=MASK,
        enabled=r.enabled,
        verify_tls=r.verify_tls,
        timeout_s=r.timeout_s,
        created_at=r.created_at,
        updated_at=r.updated_at,
        last_sync_at=r.last_sync_at,
        last_error=r.last_error,
    )


def file_index_progress(db: Session) -> dict[int, tuple[int, int]]:
    """client_id -> (torrents with a cached file list, torrents) in the latest snapshot (SPEC 4.4)."""
    rows = db.execute(
        select(
            models.Torrent.client_id,
            func.count(models.Torrent.files_for_name),
            func.count(),
        ).group_by(models.Torrent.client_id)
    )
    return {cid: (int(k), int(n)) for cid, k, n in rows}


def client_out(r: models.DownloadClient, progress: dict[int, tuple[int, int]] | None = None) -> ClientOut:
    if progress is None:
        session = object_session(r)
        progress = file_index_progress(session) if session is not None else {}
    indexed, total = progress.get(r.id, (0, 0))
    return ClientOut(
        file_lists_indexed=indexed,
        file_lists_total=total,
        id=r.id,
        name=r.name,
        kind=r.kind,
        url=r.url,
        username=r.username,
        password=MASK if r.password else None,
        enabled=r.enabled,
        verify_tls=r.verify_tls,
        timeout_s=r.timeout_s,
        created_at=r.created_at,
        updated_at=r.updated_at,
        last_sync_at=r.last_sync_at,
        last_error=r.last_error,
    )


def media_server_out(r: models.MediaServer) -> MediaServerOut:
    return MediaServerOut(
        id=r.id,
        name=r.name,
        kind=r.kind,
        url=r.url,
        token=MASK,
        path_mappings=r.path_mappings or [],
        enabled=r.enabled,
        verify_tls=r.verify_tls,
        timeout_s=r.timeout_s,
        created_at=r.created_at,
        updated_at=r.updated_at,
        last_sync_at=r.last_sync_at,
        last_error=r.last_error,
        last_file_count=r.last_file_count,
    )


def rule_out(r: models.Rule) -> RuleOut:
    return RuleOut.model_validate(r)


def exclusion_out(r: models.Exclusion) -> ExclusionOut:
    return ExclusionOut.model_validate(r)


def run_out(r: models.Run) -> RunOut:
    return RunOut(
        id=r.id,
        trigger=r.trigger,
        mode=r.mode,
        dry_run=r.dry_run,
        status=r.status,
        started_at=r.started_at,
        finished_at=r.finished_at,
        stats=r.stats or {},
        failures=r.failures or [],
        error=r.error,
    )


def client_names(db: Session) -> dict[int, str]:
    return dict(db.execute(select(models.DownloadClient.id, models.DownloadClient.name)).all())


def _parents_out(parents: list | None, names: dict[int, str]) -> list[dict]:
    return [{**p, "client_name": names.get(p["client_id"], "")} for p in parents or ()]


def torrent_out(r: models.Torrent, names: dict[int, str], candidate_id: int | None) -> TorrentOut:
    return TorrentOut(
        client_id=r.client_id,
        client_name=names.get(r.client_id, ""),
        hash=r.hash,
        name=r.name,
        size_bytes=r.size_bytes,
        state=r.state,
        progress=r.progress,
        save_path=r.save_path,
        content_path=r.content_path,
        added_at=r.added_at,
        completed_at=r.completed_at,
        seeding_time_s=r.seeding_time_s,
        ratio=r.ratio,
        tracker_hosts=r.tracker_hosts or [],
        category=r.category,
        tags=r.tags or [],
        arr_instance_ids=r.arr_instance_ids or [],
        superseded=r.superseded,
        superseded_at=r.superseded_at,
        headline_reason=r.headline_reason,
        reasons=r.reasons or [],
        is_cross_seed=bool(r.cross_seed_parents),
        cross_seed_parents=_parents_out(r.cross_seed_parents, names),
        candidate_id=candidate_id,
        last_seen_at=r.last_seen_at,
    )


def candidate_out(
    r: models.Candidate, names: dict[int, str], torrents: dict[tuple[int, str], models.Torrent] | None = None
) -> CandidateOut:
    """``torrents``: preloaded snapshot rows for list endpoints; looked up one by one when omitted."""
    if torrents is None:
        session = object_session(r)
        t = session.get(models.Torrent, (r.client_id, r.hash)) if session is not None else None
    else:
        t = torrents.get((r.client_id, r.hash))
    return CandidateOut(
        seeding_time_s=t.seeding_time_s if t else None,
        ratio=t.ratio if t else None,
        completed_at=t.completed_at if t else None,
        id=r.id,
        client_id=r.client_id,
        client_name=names.get(r.client_id, ""),
        hash=r.hash,
        name=r.name,
        size_bytes=r.size_bytes,
        reclaimable_bytes=r.reclaimable_bytes,
        status=r.status,
        decision=r.decision,
        superseded_at=r.superseded_at,
        eligible_at=r.eligible_at,
        rule_id=r.rule_id,
        rule_name=r.rule_name,
        tracker_host=r.tracker_host,
        planned_action=r.planned_action,
        delete_data=r.delete_data,
        action_tag=r.action_tag,
        shares_data_with=r.shares_data_with or [],
        possible_linked_copies=r.possible_linked_copies or [],
        reclaimable_uncertain=bool(r.reclaimable_uncertain),
        approval_revoked=r.approval_revoked,
        is_cross_seed=bool(r.cross_seed_parents),
        cross_seed_parents=_parents_out(r.cross_seed_parents, names),
        media_server_checks=r.media_server_checks or [],
        shares_data_with_other_clients=[
            {"client_id": cid, "client_name": names.get(cid, ""), "hash": h}
            for cid, h in (r.shares_data_with_other_clients or [])
        ],
        instance_ids=r.instance_ids or [],
        media=r.media or [],
        reasons=r.reasons or [],
        decided_by=r.decided_by,
        decided_at=r.decided_at,
        executed_at=r.executed_at,
        result_message=r.result_message,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


def audit_out(r: models.AuditEntry) -> AuditOut:
    return AuditOut(
        id=r.id,
        ts=r.ts,
        run_id=r.run_id,
        actor=r.actor,
        event=r.event,
        result=r.result,
        dry_run=r.dry_run,
        client_id=r.client_id,
        client_name=r.client_name,
        hash=r.hash,
        torrent_name=r.torrent_name,
        rule_id=r.rule_id,
        rule_name=r.rule_name,
        action=r.action,
        size_bytes=r.size_bytes,
        bytes_freed=r.bytes_freed,
        reasons=r.reasons or [],
        message=r.message,
        details=r.details or {},
    )


def page(db: Session, stmt: Select, page_no: int, page_size: int) -> tuple[list, int]:
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = list(db.scalars(stmt.limit(page_size).offset((page_no - 1) * page_size)))
    return rows, total
