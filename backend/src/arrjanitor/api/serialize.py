"""ORM rows -> response models. The only place secrets are masked."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session, object_session
from sqlalchemy.sql import Select

from arrjanitor.db import models
from arrjanitor.services import client_lists, summary

from .schemas import (
    MASK,
    AuditOut,
    CandidateOut,
    ClientListHoldOut,
    ClientListHoldReason,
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
    """client_id -> (torrents with a cached file list or an unusable one, torrents) in the latest snapshot (SPEC 4.4;
    an unusable list counts as indexed: it is refetched every run and never cached)."""
    indexed = func.count(func.coalesce(models.Torrent.files_for_name, models.Torrent.file_list_problem))
    rows = db.execute(select(models.Torrent.client_id, indexed, func.count()).group_by(models.Torrent.client_id))
    return {cid: (int(k), int(n)) for cid, k, n in rows}


def list_hold_out(r: models.DownloadClient) -> ClientListHoldOut | None:
    h = r.list_hold
    if h is None:
        return None
    return ClientListHoldOut(
        reason=h["reason"],
        known=h["known"],
        listed=h["listed"],
        missing=h["missing"],
        since=h["since"],
        last_seen_at=h["last_seen_at"],
        can_accept=h["reason"] != ClientListHoldReason.UNSTABLE.value,
        accepted=client_lists.accepted_count(r, datetime.now(UTC)) is not None,
    )


def client_out(r: models.DownloadClient, progress: dict[int, tuple[int, int]] | None = None) -> ClientOut:
    if progress is None:
        session = object_session(r)
        progress = file_index_progress(session) if session is not None else {}
    indexed, total = progress.get(r.id, (0, 0))
    return ClientOut(
        list_hold=list_hold_out(r),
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


GroupRows = tuple[dict[tuple[int, str], models.Candidate], dict[tuple[int, str], models.Torrent]]


def group_rows(db: Session, rows: list[models.Candidate]) -> GroupRows:
    """Candidates and snapshot rows of every data-group member of ``rows``, in two queries (SPEC 5.6 X9)."""
    keys = sorted({(int(k[0]), str(k[1])) for r in rows for k in r.data_group or ()})
    if not keys:
        return {}, {}
    cands = {
        (x.client_id, x.hash): x
        for x in db.scalars(
            select(models.Candidate).where(tuple_(models.Candidate.client_id, models.Candidate.hash).in_(keys))
        )
    }
    torrents = {
        (t.client_id, t.hash): t
        for t in db.scalars(
            select(models.Torrent).where(tuple_(models.Torrent.client_id, models.Torrent.hash).in_(keys))
        )
    }
    return cands, torrents


def _group_out(r: models.Candidate, names: dict[int, str], rows: GroupRows) -> list[dict]:
    cands, torrents = rows
    waits = {(int(k[0]), str(k[1])) for k in r.group_waiting_for or ()}
    out = []
    for k in r.data_group or ():
        key = (int(k[0]), str(k[1]))
        cand, t = cands.get(key), torrents.get(key)
        out.append(
            {
                "client_id": key[0],
                "client_name": names.get(key[0], ""),
                "hash": key[1],
                "name": cand.name if cand is not None else (t.name if t is not None else ""),
                "candidate_id": cand.id if cand is not None else None,
                "status": cand.status if cand is not None else None,
                "eligible_at": cand.eligible_at if cand is not None else None,
                "waits_for": key in waits,
                "present": t is not None,
            }
        )
    return out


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
        file_list_problem=r.file_list_problem,
        file_sizes_unknown=sum(1 for x in r.file_sizes or () if x is None),
        cross_seed_parents=_parents_out(r.cross_seed_parents, names),
        tracker_status=r.tracker_status or [],
        tracker_count=r.tracker_count,
        candidate_id=candidate_id,
        last_seen_at=r.last_seen_at,
    )


def candidate_out(
    r: models.Candidate,
    names: dict[int, str],
    torrents: dict[tuple[int, str], models.Torrent] | None = None,
    group: GroupRows | None = None,
) -> CandidateOut:
    """``torrents`` / ``group``: preloaded snapshot rows and data-group rows (``group_rows``) for list endpoints;
    looked up for this candidate when omitted."""
    session = object_session(r)
    if torrents is None:
        t = session.get(models.Torrent, (r.client_id, r.hash)) if session is not None else None
    else:
        t = torrents.get((r.client_id, r.hash))
    if group is None:
        group = group_rows(session, [r]) if session is not None and r.data_group else ({}, {})
    unregistered = {**r.unregistered, "delete_data_chosen": r.owner_delete_data} if r.unregistered else None
    out = CandidateOut(
        kind=r.kind,
        requires_approval=bool(r.requires_approval),
        unaccounted_files=r.unaccounted_files,
        unregistered=unregistered,
        shares_data_with_vanished=[
            {**v, "client_name": names.get(v["client_id"], "")} for v in r.shares_data_with_vanished or []
        ],
        reappeared_at=r.reappeared_at,
        removal_confirmed=r.removal_confirmed,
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
        data_group=_group_out(r, names, group),
        shares_data_with_unread_clients=r.shares_data_with_unread or [],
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
    out.summary = summary.sentence(out)
    out.notes = summary.notes(out, t.added_at if t else None, t.state if t else None, datetime.now(UTC))
    return out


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
        group=r.group,
    )


def page(db: Session, stmt: Select, page_no: int, page_size: int) -> tuple[list, int]:
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = list(db.scalars(stmt.limit(page_size).offset((page_no - 1) * page_size)))
    return rows, total
