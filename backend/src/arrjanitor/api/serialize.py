"""ORM rows -> response models. The only place secrets are masked."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session, object_session
from sqlalchemy.sql import Select

from arrjanitor.contracts.engine import UnmetRule, UnmetUnit
from arrjanitor.contracts.models import CandidateKind, Mode, ReasonCode
from arrjanitor.contracts.prowlarr import ListingVerdict
from arrjanitor.db import models
from arrjanitor.services import advance, client_lists, daily, force, listings, summary
from arrjanitor.services.bootstrap import get_settings

from .schemas import (
    MASK,
    SETTINGS_DEFAULTS,
    AdvanceApprovalOut,
    ApprovalInfoOut,
    AuditOut,
    AutoRemovalOut,
    BulkBytes,
    CandidateOut,
    CandidateStatus,
    ClientListHoldOut,
    ClientListHoldReason,
    ClientOut,
    DailyCheckOut,
    ExclusionOut,
    ForceItemIn,
    ForceItemOut,
    ForceOut,
    ForcePreviewOut,
    ForceStatus,
    InstanceOut,
    ListingCheckOut,
    ListingOut,
    MediaServerOut,
    RuleOut,
    RunOut,
    SharedMemberOut,
    TorrentOut,
    UnmetRuleOut,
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
        seeders=r.seeders,
        candidate_id=candidate_id,
        last_seen_at=r.last_seen_at,
    )


def _unmet_out(rows: list | None) -> list[UnmetRuleOut]:
    out = []
    for u in rows or ():
        rule = UnmetRule(
            ReasonCode(u["code"]),
            UnmetUnit(u["unit"]) if u["unit"] else None,
            u["have"],
            u["need"],
            datetime.fromisoformat(u["until"]) if u["until"] else None,
        )
        out.append(
            UnmetRuleOut(
                code=rule.code,
                unit=rule.unit,
                have=rule.have,
                need=rule.need,
                until=rule.until,
                message=summary.unmet(rule),
            )
        )
    return out


def _members(db: Session, keys: list[tuple[int, str]], names: dict[int, str]) -> list[SharedMemberOut]:
    if not keys:
        return []
    match = lambda m: tuple_(m.client_id, m.hash).in_(keys)  # noqa: E731
    cands = {(c.client_id, c.hash): c for c in db.scalars(select(models.Candidate).where(match(models.Candidate)))}
    torrents = {(t.client_id, t.hash): t for t in db.scalars(select(models.Torrent).where(match(models.Torrent)))}
    out = []
    for key in keys:
        cand, t = cands.get(key), torrents.get(key)
        named = cand if cand is not None else t
        out.append(
            SharedMemberOut(
                candidate_id=cand.id if cand is not None else None,
                client_id=key[0],
                client_name=names.get(key[0], ""),
                hash=key[1],
                name=named.name if named is not None else "",
                status=CandidateStatus(cand.status) if cand is not None else None,
            )
        )
    return out


def _listing_out(r: models.Candidate, rows: list[models.ListingSearch] | None, now: datetime) -> ListingOut | None:
    u = r.unregistered
    if not rows or not u:
        return None
    checks = [listings._check(x) for x in rows]
    since = datetime.fromisoformat(u["since"])
    start = listings.first_check_from(since, datetime.fromisoformat(u["confirmed_from"]) - since)
    out = [
        ListingCheckOut(
            checked_at=x.checked_at,
            verdict=x.result.verdict,
            cause=x.result.cause,
            indexer_name=x.indexer_name,
            message=listings.message(x),
        )
        for x in reversed(checks[-10:])
    ]
    # the latest real answer, also before the next run has drawn its conclusion from it
    real = [
        x for x in checks if x.result.verdict is not ListingVerdict.NO_ANSWER and x.checked_at > now - listings.VALID
    ]
    held = bool(real) and real[-1].result.verdict is ListingVerdict.LISTED
    return ListingOut(checks=out, contradicts=held, next_check_at=max(now, listings.next_check(checks, start)))


def listing_rows(db: Session, rows: list[models.Candidate]) -> dict[tuple[int, str], list[models.ListingSearch]]:
    """The Prowlarr checks of the current streaks of ``rows``, in one query (SPEC 5.9)."""
    since = {(r.client_id, r.hash): datetime.fromisoformat(r.unregistered["since"]) for r in rows if r.unregistered}
    return listings.rows_for(db, since)


def _auto_out(r: models.Candidate) -> AutoRemovalOut | None:
    a = r.auto_removal
    if a is None or r.kind != CandidateKind.UNREGISTERED.value:
        return None
    first = next((x["message"].rstrip(".") for x in a["reasons"]), "")
    text = "Automatic mode would remove it without asking and keep its files. Nothing is removed yet: show only."
    if not a["ready"]:
        text = "Automatic mode would not remove it" + (f": {first[:1].lower()}{first[1:]}." if first else ".")
    return AutoRemovalOut(ready=a["ready"], reasons=a["reasons"], message=text, since=a["since"])


def _advance_out(
    r: models.Candidate, names: dict[int, str], forecast: advance.Forecast | None
) -> AdvanceApprovalOut | None:
    a = r.advance_approval
    if a is None or r.status not in (CandidateStatus.WAITING.value, CandidateStatus.APPROVED.value):
        return None
    session = object_session(r)
    missing = forecast.waits_for.get(r.id, []) if forecast is not None else []
    return AdvanceApprovalOut(
        approved_by=a["by"],
        approved_at=a["at"],
        action=a["action"],
        delete_data=a["delete_data"],
        unaccounted_files=a["unaccounted_files"],
        rare=bool(a.get("rare")),
        ready_at_when_approved=a["ready_at"],
        ready_at=r.eligible_at,
        expected_removal_at=forecast.removal_at.get(r.id) if forecast is not None else None,
        waits_for=_members(session, missing, names) if session is not None else [],
    )


def _approval_out(r: models.Candidate, settings: dict) -> ApprovalInfoOut | None:
    if r.status in (CandidateStatus.DONE.value, CandidateStatus.GONE.value):
        return None
    may = advance.can(r, Mode(settings["mode"]), settings["daily_check_enabled"])
    return ApprovalInfoOut(
        can_approve_now=may.now,
        can_approve_in_advance=may.in_advance,
        ready_at=r.eligible_at,
        message=may.message,
        can_force=may.force,
    )


def _revoked_out(value: dict | None) -> dict | None:
    if value is None or value.get("message"):
        return value
    why = advance.SENTENCES.get(value.get("cause") or "more_destructive")
    return {**value, "message": f"Your approval was withdrawn: {why}." if why else "Your approval was withdrawn."}


def daily_check_out(db: Session, settings: dict, forecast: advance.Forecast) -> DailyCheckOut:
    row = db.get(models.JobState, daily.JOB)
    return DailyCheckOut(
        enabled=settings["daily_check_enabled"],
        time=settings["daily_check_time"],
        timezone=daily.timezone_name(),
        next_at=forecast.next_at,
        approved_waiting=forecast.waiting,
        approved_ready=forecast.ready,
        limit_per_run=settings["max_actions_per_run"],
        due_next=forecast.due_next,
        runs_next=forecast.runs_next,
        last_removal_at=forecast.last_at,
        message=advance.daily_message(forecast, settings),
        last_at=row.last_at if row is not None else None,
        last_run_id=row.last_run_id if row is not None else None,
        last_result=row.last_result if row is not None else None,
    )


def _force_warnings(preview: force.Preview) -> list[str]:
    if preview.refused is not None:
        return []
    lines, out = preview.lines, []
    risky = [x for x in lines if x.facts.hit_and_run]
    if risky:
        where = ", ".join(sorted({x.facts.tracker_host for x in risky if x.facts.tracker_host}))
        out.append(
            f"{len(risky)} of {len(lines)} torrent(s) did not meet the seed time or ratio you set"
            + (f" for {where}" if where else "")
            + ". The tracker may count this as a hit and run."
        )
    deleted = sum(x.facts.delete_data for x in lines)
    if deleted:
        out.append(f"The files of {deleted} torrent(s) are deleted from the disk. This cannot be undone.")
    videos = sum(x.facts.unaccounted_files for x in lines if x.facts.delete_data)
    if videos:
        out.append(f"{videos} video file(s) among them were never imported, as far as ArrJanitor can tell.")
    rare = sum(x.facts.rare for x in lines)
    if rare:
        out.append(f"{rare} torrent(s) have few seeders or an unknown number of them; others may no longer find them.")
    group = sum(not x.requested for x in lines)
    if group:
        out.append(f"{group} torrent(s) that share the data are removed too.")
    alone = sum(bool(x.not_included) for x in lines)
    if alone:
        out.append(f"{alone} torrent(s) share their data with torrents that are not chosen, so that data is kept.")
    return out


def force_preview_out(db: Session, preview: force.Preview, req: models.ForceRequest | None) -> ForcePreviewOut:
    """``req``: the stored confirmation for ``preview``; None when it cannot be done."""
    names, items = client_names(db), []
    token = force.token(req) if req is not None else None
    only, data = BulkBytes(count=0, bytes=0), BulkBytes(count=0, bytes=0)
    for x in preview.lines:
        c, f = x.cand, x.facts
        total = data if f.delete_data else only
        total.count += 1
        total.bytes += c.size_bytes
        items.append(
            ForceItemOut(
                candidate_id=c.id,
                client_id=c.client_id,
                client_name=names.get(c.client_id, ""),
                hash=c.hash,
                name=c.name,
                kind=CandidateKind(c.kind),
                tracker_host=c.tracker_host,
                rule_name=c.rule_name,
                requested=x.requested,
                group=x.group_id,
                action=f.action,
                delete_data=f.delete_data,
                size_bytes=c.size_bytes,
                bytes_freed=f.bytes_freed,
                data_message=x.data_message,
                overrides=_unmet_out(c.unmet),
                blockers=x.blockers,
                hit_and_run=x.facts.hit_and_run,
                unaccounted_files=c.unaccounted_files,
                seeders=c.seeders,
                rare=f.rare,
                not_included=_members(db, x.not_included, names),
            )
        )
    scans = select(func.max(models.Run.started_at)).where(
        models.Run.status == "succeeded", models.Run.trigger != "test"
    )
    return ForcePreviewOut(
        token=token,
        expires_at=req.expires_at if req is not None and token else None,
        evaluated_at=db.scalar(scans),
        items=items,
        torrent_only=only,
        with_data=data,
        warnings=_force_warnings(preview),
        refused=preview.refused or (None if token else "This preview is out of date; ask for a new one."),
    )


def force_out(db: Session, req: models.ForceRequest) -> ForceOut:
    preview = None
    if req.status == ForceStatus.REFUSED.value and req.next_id is not None:
        nxt = db.get(models.ForceRequest, req.next_id)
        if nxt is not None and nxt.status == force.PREVIEWED:
            try:
                current = force.build(db, [ForceItemIn(**i) for i in nxt.items], Mode(get_settings(db)["mode"]))
            except KeyError:
                current = None
            if current is not None:
                same = current.refused is None and force.differs(nxt, current) is None
                preview = force_preview_out(db, current, nxt if same else None)
    return ForceOut(
        id=req.id,
        status=req.status,
        requested_by=req.requested_by or "",
        requested_at=req.requested_at or req.created_at,
        run_id=req.run_id,
        message=req.message,
        results=req.results or [],
        preview=preview,
    )


def candidate_out(
    r: models.Candidate,
    names: dict[int, str],
    torrents: dict[tuple[int, str], models.Torrent] | None = None,
    group: GroupRows | None = None,
    forecast: advance.Forecast | None = None,
    settings: dict | None = None,
    listing: dict[tuple[int, str], list[models.ListingSearch]] | None = None,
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
    if listing is None:
        listing = listing_rows(session, [r]) if session is not None else {}
    if settings is None:
        settings = get_settings(session) if session is not None else SETTINGS_DEFAULTS
    out = CandidateOut(
        advance_approval=_advance_out(r, names, forecast),
        approval=_approval_out(r, settings),
        unmet=_unmet_out(r.unmet),
        seeders=r.seeders,
        rare=bool(r.rare),
        listing=_listing_out(r, listing.get((r.client_id, r.hash)), datetime.now(UTC)),
        auto_removal=_auto_out(r),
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
        approval_revoked=_revoked_out(r.approval_revoked),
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
