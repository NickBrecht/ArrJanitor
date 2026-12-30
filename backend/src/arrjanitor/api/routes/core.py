"""Rules, exclusions, runs, torrents, candidates, audit, dashboard."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, delete, func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from arrjanitor.contracts.models import (
    CandidateKind,
    DataChoice,
    ExclusionKind,
    MessageMeaning,
    Mode,
    ReasonCode,
    RuleAction,
    TrackerClass,
)
from arrjanitor.contracts.tracker_messages import sanitize_tracker_message, tracker_message_key
from arrjanitor.db import models
from arrjanitor.scheduler import compute_next_recheck, compute_next_run
from arrjanitor.services import advance as advance_service
from arrjanitor.services import force as force_service
from arrjanitor.services import lifecycle, listings, log_target
from arrjanitor.services import unregistered as unregistered_service
from arrjanitor.services import would_remove as would_remove_service
from arrjanitor.services.audit import audit
from arrjanitor.services.bootstrap import get_settings
from arrjanitor.services.configs import ordered_rules
from arrjanitor.services.runner import RunInProgressError, RunManager

from ..deps import Principal, get_db, require_auth
from ..errors import ApiError, conflict, not_found
from ..schemas import (
    AuditEvent,
    AuditOut,
    BulkApproveTotals,
    BulkBytes,
    BulkError,
    CandidateActionOut,
    CandidateApproveIn,
    CandidateBulkIn,
    CandidateBulkOut,
    CandidateOut,
    CandidateSort,
    CandidateStatus,
    CandidateVerb,
    DashboardListHoldOut,
    DashboardOut,
    ErrorCode,
    ExclusionIn,
    ExclusionOut,
    FileIndexingOut,
    ForceIn,
    ForceItemIn,
    ForceOut,
    ForcePreviewIn,
    ForcePreviewOut,
    ForceStatus,
    MessageMarkIn,
    MessageMarkOut,
    Page,
    RuleIn,
    RuleOut,
    RulePatch,
    RunIn,
    RunOut,
    RunStatus,
    RunTrigger,
    SortOrder,
    SourceHealth,
    TorrentOut,
    TrackerHealthOut,
    TrackerHoldReleaseIn,
    TrackerHoldReleaseOut,
    TrackerMessageOut,
    WouldRemoveOut,
    WouldRemoveOutcome,
    WouldRemovePage,
)
from ..serialize import (
    audit_out,
    candidate_out,
    client_names,
    daily_check_out,
    exclusion_out,
    file_index_progress,
    force_out,
    force_preview_out,
    group_rows,
    list_hold_out,
    listing_rows,
    page,
    rule_out,
    run_out,
    torrent_out,
)

Auth = Annotated[Principal, Depends(require_auth)]
Db = Annotated[Session, Depends(get_db)]
PageNo = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=500)]


def _manager(request: Request) -> RunManager:
    return request.app.state.runs


def _validation(field: str, msg: str) -> ApiError:
    return ApiError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "request validation failed",
        [{"loc": ["body", field], "msg": msg, "type": "value_error"}],
    )


# =============================================================================================== rules
rules = APIRouter(prefix="/rules", tags=["rules"])


def _get_rule(db: Session, rule_id: int) -> models.Rule:
    row = db.get(models.Rule, rule_id)
    if row is None:
        raise not_found("rule")
    return row


def _check_rule(row: models.Rule) -> None:
    if row.action == RuleAction.TAG.value and not row.action_tag:
        raise _validation("action_tag", "action_tag is required when action is 'tag'")
    if not row.is_default and not row.tracker_patterns:
        raise _validation("tracker_patterns", "a non-default rule needs at least one tracker pattern")


def _commit_rule(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("a rule with this name already exists") from exc


@rules.get("", response_model=list[RuleOut], summary="All rules, evaluation order (default last)")
def list_rules(_: Auth, db: Db) -> list[RuleOut]:
    return [rule_out(r) for r in ordered_rules(db)]


@rules.post("", response_model=RuleOut, status_code=201)
def create_rule(body: RuleIn, p: Auth, db: Db) -> RuleOut:
    data = body.model_dump(mode="json")
    data["tracker_patterns"] = sorted(set(data["tracker_patterns"]))
    row = models.Rule(**data, is_default=False)
    _check_rule(row)
    db.add(row)
    _commit_rule(db)
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"rule '{row.name}' added",
        details={"entity": "rule", "id": row.id, "fields": sorted(body.model_fields_set)},
    )
    return rule_out(row)


@rules.get("/{rule_id}", response_model=RuleOut)
def get_rule(rule_id: int, _: Auth, db: Db) -> RuleOut:
    return rule_out(_get_rule(db, rule_id))


@rules.patch("/{rule_id}", response_model=RuleOut)
def patch_rule(rule_id: int, body: RulePatch, p: Auth, db: Db) -> RuleOut:
    row = _get_rule(db, rule_id)
    changes = body.model_dump(exclude_unset=True, mode="json")
    if row.is_default:
        if changes.get("tracker_patterns"):
            raise conflict("the default rule cannot have tracker patterns")
        if changes.get("enabled") is False:
            raise conflict("the default rule cannot be disabled")
    clearable = {"min_seed_time_hours", "min_ratio", "action_tag", "rare_max_seeders"}
    for k, v in changes.items():
        if v is None and k not in clearable:
            continue
        if k == "tracker_patterns":
            v = sorted(set(v))
        if k == "action_tag" and v == "":
            v = None
        setattr(row, k, v)
    _check_rule(row)
    _commit_rule(db)
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"rule '{row.name}' updated",
        details={"entity": "rule", "id": row.id, "fields": sorted(changes)},
    )
    return rule_out(row)


@rules.delete("/{rule_id}", status_code=204, summary="409 for the default rule")
def delete_rule(rule_id: int, p: Auth, db: Db) -> None:
    row = _get_rule(db, rule_id)
    if row.is_default:
        raise conflict("the default rule cannot be deleted")
    name = row.name
    db.delete(row)
    db.commit()
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"rule '{name}' deleted",
        details={"entity": "rule", "id": rule_id, "fields": []},
    )


# ========================================================================================== exclusions
exclusions = APIRouter(prefix="/exclusions", tags=["exclusions"])


def _add_exclusion(db: Session, kind: ExclusionKind, value: str, note: str | None) -> models.Exclusion:
    row = models.Exclusion(kind=kind.value, value=value.strip().lower(), note=note)
    db.add(row)
    return row


@exclusions.get("", response_model=list[ExclusionOut])
def list_exclusions(_: Auth, db: Db) -> list[ExclusionOut]:
    rows = db.scalars(select(models.Exclusion).order_by(models.Exclusion.kind, models.Exclusion.value))
    return [exclusion_out(r) for r in rows]


@exclusions.post("", response_model=ExclusionOut, status_code=201, summary="409 if (kind, value) exists")
def create_exclusion(body: ExclusionIn, p: Auth, db: Db) -> ExclusionOut:
    row = _add_exclusion(db, body.kind, body.value, body.note)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("this exclusion already exists") from exc
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"exclusion {row.kind}={row.value} added",
        details={"entity": "exclusion", "id": row.id, "fields": ["kind", "value"]},
    )
    return exclusion_out(row)


@exclusions.delete(
    "/{exclusion_id}", status_code=204, summary="Hash exclusions: matching 'excluded' candidates return to 'waiting'"
)
def delete_exclusion(exclusion_id: int, p: Auth, db: Db) -> None:
    row = db.get(models.Exclusion, exclusion_id)
    if row is None:
        raise not_found("exclusion")
    kind, value = row.kind, row.value
    db.delete(row)
    if kind == ExclusionKind.HASH.value:
        for cand in db.scalars(
            select(models.Candidate).where(
                models.Candidate.hash == value, models.Candidate.status == CandidateStatus.EXCLUDED.value
            )
        ):
            cand.status = CandidateStatus.WAITING.value
    db.commit()
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"exclusion {kind}={value} deleted",
        details={"entity": "exclusion", "id": exclusion_id, "fields": []},
    )


# =============================================================================================== runs
runs = APIRouter(prefix="/runs", tags=["runs"])


@runs.get("", response_model=Page[RunOut], summary="Newest first")
def list_runs(
    _: Auth,
    db: Db,
    page_no: Annotated[int, Query(ge=1, alias="page")] = 1,
    page_size: PageSize = 50,
    status: RunStatus | None = None,
) -> Page[RunOut]:
    stmt = select(models.Run).order_by(models.Run.id.desc())
    if status is not None:
        stmt = stmt.where(models.Run.status == status.value)
    rows, total = page(db, stmt, page_no, page_size)
    return Page[RunOut](items=[run_out(r) for r in rows], total=total, page=page_no, page_size=page_size)


@runs.post("", response_model=RunOut, status_code=202, summary="Scan now; 409 if a run is in progress")
def start_run(body: RunIn, request: Request, p: Auth, db: Db) -> RunOut:
    try:
        run_id = _manager(request).start(RunTrigger.MANUAL, dry_run=body.dry_run)
    except RunInProgressError as exc:
        raise ApiError(409, ErrorCode.CONFLICT, "a run is already in progress", {"run_id": exc.run_id}) from exc
    row = db.get(models.Run, run_id)
    assert row is not None
    db.refresh(row)
    return run_out(row)


@runs.get("/{run_id}", response_model=RunOut)
def get_run(run_id: int, _: Auth, db: Db) -> RunOut:
    row = db.get(models.Run, run_id)
    if row is None:
        raise not_found("run")
    return run_out(row)


# =========================================================================================== torrents
torrents = APIRouter(prefix="/torrents", tags=["torrents"])


@torrents.get("", response_model=Page[TorrentOut], summary="Latest snapshot, sorted by name")
def list_torrents(
    _: Auth,
    db: Db,
    page_no: Annotated[int, Query(ge=1, alias="page")] = 1,
    page_size: PageSize = 50,
    client_id: int | None = None,
    superseded: bool | None = None,
    arr_only: bool = False,
    q: Annotated[str | None, Query(max_length=200, description="case-insensitive substring of name")] = None,
    hash: Annotated[str | None, Query(max_length=64, description="exact info hash (any case)")] = None,  # noqa: A002
    reason: Annotated[
        ReasonCode | None, Query(description="headline reason, e.g. still_in_media_server (kept by a media server)")
    ] = None,
    cross_seed: Annotated[
        bool | None,
        Query(description="true: only cross-seeds matched to arr-grabbed torrents (SPEC 5.6); false: others"),
    ] = None,
) -> Page[TorrentOut]:
    stmt = select(models.Torrent).order_by(func.lower(models.Torrent.name), models.Torrent.hash)
    if hash is not None:
        stmt = stmt.where(models.Torrent.hash == hash.strip().lower())
    if reason is not None:
        stmt = stmt.where(models.Torrent.headline_reason == reason.value)
    if client_id is not None:
        stmt = stmt.where(models.Torrent.client_id == client_id)
    if superseded is not None:
        stmt = stmt.where(models.Torrent.superseded.is_(superseded))
    if arr_only:
        stmt = stmt.where(models.Torrent.headline_reason != "not_grabbed_by_arr")
    if cross_seed is not None:
        n_parents = func.json_array_length(models.Torrent.cross_seed_parents)
        stmt = stmt.where(n_parents > 0 if cross_seed else n_parents == 0)
    if q:
        stmt = stmt.where(models.Torrent.name.ilike(f"%{_like(q)}%", escape="\\"))
    rows, total = page(db, stmt, page_no, page_size)
    names = client_names(db)
    cand_ids = {
        (cid, h): i
        for cid, h, i in db.execute(select(models.Candidate.client_id, models.Candidate.hash, models.Candidate.id))
    }
    items = [torrent_out(r, names, cand_ids.get((r.client_id, r.hash))) for r in rows]
    return Page[TorrentOut](items=items, total=total, page=page_no, page_size=page_size)


_HASH_PREFIX = re.compile(r"[0-9a-fA-F]{6,64}")


def _like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ========================================================================================= candidates
candidates = APIRouter(prefix="/candidates", tags=["candidates"])


def _get_candidate(db: Session, candidate_id: int) -> models.Candidate:
    row = db.get(models.Candidate, candidate_id)
    if row is None:
        raise not_found("candidate")
    return row


def _check_verb(
    cand: models.Candidate,
    verb: CandidateVerb,
    settings: dict,
    delete_data: bool | None = None,
    in_advance: bool = False,
) -> bool:
    """Raises ApiError 409 when the verb is not allowed. Changes nothing. True: this approves in advance (SPEC 6.7)."""
    current, mode = CandidateStatus(cand.status), Mode(settings["mode"])
    unreg = cand.kind == CandidateKind.UNREGISTERED.value
    if delete_data is not None:
        if not unreg:
            raise conflict("delete_data can only be chosen for a candidate of kind 'unregistered'")
        if delete_data and (cand.unregistered or {}).get("data_choice") == DataChoice.KEEP_REQUIRED.value:
            raise conflict("the data of this torrent may still be in use and is never deleted")
    refused = ApiError(
        409,
        ErrorCode.CONFLICT,
        f"cannot {verb.value} a candidate in status '{current.value}'",
        {"status": current.value},
    )
    if verb is CandidateVerb.APPROVE:
        if mode is not Mode.MANUAL and not (cand.requires_approval and mode is Mode.AUTO):
            raise conflict(
                "approve is only available in manual and automatic mode"
                if cand.requires_approval
                else "approve is only available in manual mode"
            )
        db = object_session(cand)
        if unreg and db is not None and listings.contradicted_now(db, cand, datetime.now(UTC)):
            raise ApiError(409, ErrorCode.CONFLICT, advance_service.STILL_LISTED, {"reason": "still_listed"})
        if current is CandidateStatus.WAITING:
            if not in_advance:
                raise refused
            may = advance_service.can(cand, mode, settings["daily_check_enabled"])
            if not may.in_advance:
                raise conflict(may.message)
            return True
        if current is CandidateStatus.APPROVED and cand.advance_approval is not None:
            return False  # approved in advance and ready: this is an ordinary approval, it acts at once
    if verb is CandidateVerb.CANCEL and current is CandidateStatus.WAITING and cand.advance_approval is None:
        raise conflict("there is no approval to take back")
    ends = verb is CandidateVerb.RESET and current is CandidateStatus.WAITING and cand.advance_approval is not None
    if current not in lifecycle.VERB_FROM[verb] and not ends:
        raise refused
    return False


def _apply_verb(
    db: Session,
    cand: models.Candidate,
    verb: CandidateVerb,
    p: Principal,
    settings: dict,
    delete_data: bool | None = None,
    in_advance: bool = False,
) -> bool:
    """Validate and apply one verb (no commit). Raises ApiError 409 when not allowed. True: approved in advance."""
    advance = _check_verb(cand, verb, settings, delete_data, in_advance)
    current = CandidateStatus(cand.status)
    new = lifecycle.VERB_TO[verb]
    had = cand.advance_approval
    if advance:
        new = CandidateStatus.WAITING
    elif verb is CandidateVerb.CANCEL:
        new = CandidateStatus.WAITING if current is CandidateStatus.WAITING else CandidateStatus.PENDING_APPROVAL
    if cand.kind == CandidateKind.UNREGISTERED.value:  # every decision starts from the default (SPEC 5.7 U7)
        unregistered_service.apply_choice(cand, delete_data)
    if verb is CandidateVerb.EXCLUDE:
        exists = db.scalar(
            select(models.Exclusion).where(
                models.Exclusion.kind == ExclusionKind.HASH.value, models.Exclusion.value == cand.hash
            )
        )
        if exists is None:
            _add_exclusion(db, ExclusionKind.HASH, cand.hash, f"excluded from candidate {cand.id}")
    if verb is CandidateVerb.RESET and current is CandidateStatus.EXCLUDED:
        db.execute(
            delete(models.Exclusion).where(
                models.Exclusion.kind == ExclusionKind.HASH.value, models.Exclusion.value == cand.hash
            )
        )
    cand.status = new.value
    cand.decided_by, cand.decided_at = p.actor, datetime.now(UTC)
    cand.approval_revoked = None  # the owner decided again (SPEC 6.6)
    cand.advance_approval = advance_service.grant(cand, p.actor, cand.decided_at) if advance else None
    if verb is CandidateVerb.CANCEL:
        cand.decided_by = cand.decided_at = None
    if cand.advance_approval is None:  # its reason would be out of date
        cand.reasons = [r for r in cand.reasons or () if r.get("code") != ReasonCode.AWAITS_DAILY_CHECK.value]
    names = client_names(db)
    audit(
        db,
        actor=p.actor,
        log_fields={"candidate": cand},
        event="user_decision",
        result="ok",
        client_id=cand.client_id,
        client_name=names.get(cand.client_id),
        hash=cand.hash,
        torrent_name=cand.name,
        rule_id=cand.rule_id,
        rule_name=cand.rule_name,
        action=cand.planned_action,
        size_bytes=cand.size_bytes,
        reasons=cand.reasons,
        message=(
            f"approve in advance: {cand.name}"
            if advance
            else f"{verb.value}: {cand.name} ({current.value} -> {new.value})"
        ),
        details={
            "verb": verb.value,
            "from": current.value,
            "to": new.value,
            **({} if delete_data is None else {"delete_data": delete_data}),
            **({"in_advance": True} if advance or had is not None else {}),
        },
        commit=False,
    )
    return advance


def _forecast(request: Request, db: Session) -> advance_service.Forecast:
    runs = request.app.state.env.scheduler
    return advance_service.forecast(db, get_settings(db), _manager(request).clock(), running=runs)


def _one(request: Request, db: Session, cand: models.Candidate) -> CandidateOut:
    return candidate_out(cand, client_names(db), forecast=_forecast(request, db))


def _verb_endpoint(verb: CandidateVerb):  # noqa: ANN202
    def approve(
        candidate_id: int, request: Request, p: Auth, db: Db, body: CandidateApproveIn | None = None
    ) -> CandidateActionOut:
        body = body or CandidateApproveIn()
        return act(candidate_id, request, p, db, body.delete_data, body.in_advance)

    def handler(candidate_id: int, request: Request, p: Auth, db: Db) -> CandidateActionOut:
        return act(candidate_id, request, p, db, None)

    def act(
        candidate_id: int, request: Request, p: Principal, db: Session, delete: bool | None, in_advance: bool = False
    ) -> CandidateActionOut:
        cand = _get_candidate(db, candidate_id)
        later = _apply_verb(db, cand, verb, p, get_settings(db), delete, in_advance)
        db.commit()
        apply_id = _manager(request).request_apply() if verb is CandidateVerb.APPROVE and not later else None
        db.refresh(cand)
        return CandidateActionOut(candidate=_one(request, db, cand), apply_run_id=apply_id)

    endpoint = approve if verb is CandidateVerb.APPROVE else handler
    endpoint.__name__ = f"{verb.value}_candidate"
    return endpoint


_CANDIDATE_SORT = {
    CandidateSort.SUPERSEDED_AT: models.Candidate.superseded_at,
    CandidateSort.ELIGIBLE_AT: models.Candidate.eligible_at,
    CandidateSort.SIZE_BYTES: models.Candidate.size_bytes,
    CandidateSort.RECLAIMABLE_BYTES: models.Candidate.reclaimable_bytes,
    CandidateSort.NAME: func.lower(models.Candidate.name),
}


def _media_title_matches(pattern: str):  # noqa: ANN202 - SQL expression
    """EXISTS over the candidate's media JSON list: any item whose title matches (SQLite json_each)."""
    item = func.json_each(models.Candidate.media).table_valued("value").alias("media_item")
    title = func.json_extract(item.c.value, "$.title")
    return select(1).select_from(item).where(title.ilike(pattern, escape="\\")).exists()


@candidates.get("", response_model=Page[CandidateOut], summary="Filter, sort and page candidates")
def list_candidates(
    request: Request,
    _: Auth,
    db: Db,
    page_no: Annotated[int, Query(ge=1, alias="page")] = 1,
    page_size: PageSize = 50,
    status: Annotated[list[CandidateStatus] | None, Query(description="repeatable")] = None,
    client_id: int | None = None,
    rule_id: int | None = None,
    tracker_host: Annotated[str | None, Query(max_length=255, description="exact, case-insensitive")] = None,
    q: Annotated[
        str | None,
        Query(max_length=200, description="substring of the torrent name or a media title, or a hash prefix"),
    ] = None,
    sort: CandidateSort = CandidateSort.SUPERSEDED_AT,
    order: SortOrder = SortOrder.ASC,
    advance: Annotated[
        bool | None, Query(description="true: only candidates approved in advance (SPEC 6.7); false: only others")
    ] = None,
    cross_seed: Annotated[
        bool | None, Query(description="true: only superseded cross-seeds (SPEC 5.6); false: only arr-grabbed")
    ] = None,
    kind: Annotated[CandidateKind | None, Query(description="superseded or unregistered (SPEC 5.7)")] = None,
    rare: Annotated[bool | None, Query(description="few seeders, or an unknown number (SPEC 6.9)")] = None,
    would_remove: Annotated[
        bool | None, Query(description="true: automatic mode would remove it without asking (SPEC 5.10)")
    ] = None,
) -> Page[CandidateOut]:
    key = _CANDIDATE_SORT[sort]
    primary = key.desc() if order is SortOrder.DESC else key.asc()
    # NULL eligible_at (not yet computable) always last; id keeps paging stable
    tie = models.Candidate.id.desc() if order is SortOrder.DESC else models.Candidate.id.asc()
    stmt = select(models.Candidate).order_by(key.is_(None), primary, tie)
    if status:
        stmt = stmt.where(models.Candidate.status.in_([s.value for s in status]))
    if client_id is not None:
        stmt = stmt.where(models.Candidate.client_id == client_id)
    if rule_id is not None:
        stmt = stmt.where(models.Candidate.rule_id == rule_id)
    if kind is not None:
        stmt = stmt.where(models.Candidate.kind == kind.value)
    if rare is not None:
        stmt = stmt.where(models.Candidate.rare.is_(rare))
    if would_remove is not None:
        ready = func.coalesce(models.Candidate.auto_removal["ready"].as_boolean(), False)
        stmt = stmt.where(ready.is_(would_remove))
    if advance is not None:
        has = models.Candidate.advance_approval.is_not(None) & models.Candidate.status.in_(("waiting", "approved"))
        stmt = stmt.where(has if advance else ~has)
    if cross_seed is not None:
        n_parents = func.json_array_length(models.Candidate.cross_seed_parents)
        stmt = stmt.where(n_parents > 0 if cross_seed else n_parents == 0)
    if tracker_host:
        stmt = stmt.where(models.Candidate.tracker_host == tracker_host.strip().lower().rstrip("."))
    if q and q.strip():
        needle = q.strip()
        pattern = f"%{_like(needle)}%"
        cond = or_(models.Candidate.name.ilike(pattern, escape="\\"), _media_title_matches(pattern))
        if _HASH_PREFIX.fullmatch(needle):
            cond = or_(cond, models.Candidate.hash.startswith(needle.lower(), autoescape=True))
        stmt = stmt.where(cond)
    rows, total = page(db, stmt, page_no, page_size)
    names = client_names(db)
    keys = [(r.client_id, r.hash) for r in rows]
    torrents = (
        {
            (t.client_id, t.hash): t
            for t in db.scalars(
                select(models.Torrent).where(tuple_(models.Torrent.client_id, models.Torrent.hash).in_(keys))
            )
        }
        if keys
        else {}
    )
    group = group_rows(db, rows)
    settings, forecast = get_settings(db), _forecast(request, db)
    listing = listing_rows(db, rows)
    return Page[CandidateOut](
        items=[candidate_out(r, names, torrents, group, forecast, settings, listing) for r in rows],
        total=total,
        page=page_no,
        page_size=page_size,
    )


@candidates.post("/force/preview", response_model=ForcePreviewOut, summary="What forcing the named candidates would do")
def preview_force(body: ForcePreviewIn, request: Request, _: Auth, db: Db) -> ForcePreviewOut:
    """SPEC 6.8. Changes nothing. Lists per torrent the rules that would be overridden, with real numbers, what happens
    to the files, and who else is affected. 404 for an unknown id."""
    now = _manager(request).clock()
    if len(body.items) > 1 and any(i.delete_data for i in body.items):
        raise conflict("deleting files that would be kept has to be chosen for one torrent at a time")
    try:
        preview = force_service.build(db, body.items, Mode(get_settings(db)["mode"]))
    except KeyError as exc:
        raise not_found(f"candidate {exc.args[0]}") from exc
    req = None
    if preview.refused is None:
        force_service.prune(db, now)
        req = force_service.store(db, preview, body.items, now)
    db.commit()
    return force_preview_out(db, preview, req)


@candidates.post("/force", response_model=ForceOut, status_code=202, summary="Force exactly what a preview showed")
def force_candidates(body: ForceIn, request: Request, p: Auth, db: Db) -> ForceOut:
    """Starts a fresh scan and then removes the previewed torrents, and nothing else. 409 when the token is unknown,
    used or expired, or in report mode; also when the situation is worse than previewed (``details.preview`` holds the
    new preview). What only the fresh scan finds is reported by GET /candidates/force/{id} as "refused"."""
    now, mode = _manager(request).clock(), Mode(get_settings(db)["mode"])
    req = force_service.find(db, body.token)
    if req is None:
        raise conflict("this confirmation is not known; ask for a new preview")
    if req.status != force_service.PREVIEWED:
        raise conflict("this confirmation was used already; ask for a new preview")
    if now > req.expires_at:
        raise conflict("this confirmation has expired; ask for a new preview")
    if mode is Mode.REPORT:
        raise conflict(force_service.REPORT_MODE)
    items = [ForceItemIn(**i) for i in req.items]
    try:
        current = force_service.build(db, items, mode)
    except KeyError as exc:
        raise conflict("one of these candidates no longer exists; ask for a new preview") from exc
    why = current.refused or force_service.differs(req, current)
    if why:
        new = force_service.store(db, current, items, now) if current.refused is None else None
        db.commit()
        preview = force_preview_out(db, current, new).model_dump(mode="json")
        raise ApiError(409, ErrorCode.CONFLICT, f"the situation has changed: {why}", {"preview": preview})
    # one confirmation, one removal: only the request that turns "previewed" into "queued" goes on
    claimed = db.execute(
        update(models.ForceRequest)
        .where(models.ForceRequest.id == req.id, models.ForceRequest.status == force_service.PREVIEWED)
        .values(
            status=ForceStatus.QUEUED.value,
            requested_by=p.actor,
            requested_at=now,
            message="Waiting for the fresh scan.",
        )
    )
    db.commit()
    if claimed.rowcount != 1:
        raise conflict("this confirmation was used already; ask for a new preview")
    _manager(request).request_force(req.id)
    db.expire_all()
    return force_out(db, db.get(models.ForceRequest, req.id))


@candidates.get("/force/{force_id}", response_model=ForceOut, summary="Poll until done, refused or failed")
def get_force(force_id: int, _: Auth, db: Db) -> ForceOut:
    req = db.get(models.ForceRequest, force_id)
    if req is None or req.status == force_service.PREVIEWED:
        raise not_found("forced removal")
    return force_out(db, req)


@candidates.get("/{candidate_id}", response_model=CandidateOut)
def get_candidate(candidate_id: int, request: Request, _: Auth, db: Db) -> CandidateOut:
    return _one(request, db, _get_candidate(db, candidate_id))


@candidates.post("/bulk", response_model=CandidateBulkOut)
def bulk_candidates(body: CandidateBulkIn, request: Request, p: Auth, db: Db) -> CandidateBulkOut:
    settings = get_settings(db)
    updated: list[int] = []
    errors: list[BulkError] = []
    only, data = BulkBytes(count=0, bytes=0), BulkBytes(count=0, bytes=0)
    later, act_now = BulkBytes(count=0, bytes=0), False
    for cid in dict.fromkeys(body.ids):
        cand = db.get(models.Candidate, cid)
        if cand is None:
            errors.append(BulkError(id=cid, code=ErrorCode.NOT_FOUND, message="candidate not found"))
            continue
        try:
            if body.preview:
                advance = _check_verb(cand, body.verb, settings, None, body.in_advance)
            else:
                advance = _apply_verb(db, cand, body.verb, p, settings, None, body.in_advance)
            updated.append(cid)
            deletes = cand.delete_data
            if cand.kind == CandidateKind.UNREGISTERED.value:  # bulk never carries the per-item choice
                deletes = (cand.unregistered or {}).get("data_choice") == DataChoice.DELETE.value
            for total in (data if deletes else only, *([later] if advance else [])):
                total.count += 1
                total.bytes += cand.size_bytes
            act_now = act_now or not advance
        except ApiError as exc:
            errors.append(BulkError(id=cid, code=exc.code, message=exc.message))
    db.commit()
    approve = body.verb is CandidateVerb.APPROVE
    apply_id = _manager(request).request_apply() if approve and act_now and not body.preview else None
    return CandidateBulkOut(
        updated=updated,
        errors=errors,
        apply_run_id=apply_id,
        approve_totals=BulkApproveTotals(torrent_only=only, with_data=data, in_advance=later) if approve else None,
        preview=body.preview,
    )


for _verb in CandidateVerb:
    candidates.add_api_route(
        f"/{{candidate_id}}/{_verb.value}",
        _verb_endpoint(_verb),
        methods=["POST"],
        response_model=CandidateActionOut,
        summary={
            CandidateVerb.APPROVE: "Manual mode only (409 otherwise); starts an apply run",
            CandidateVerb.SKIP: "Do not act on this candidate until reset",
            CandidateVerb.EXCLUDE: "Creates a hash exclusion",
            CandidateVerb.CANCEL: "Takes an approval back",
            CandidateVerb.RESET: "From skipped/approved/excluded back to waiting (removes a hash exclusion)",
        }[_verb],
    )


# ======================================================================================= unregistered
unregistered = APIRouter(prefix="/unregistered", tags=["unregistered"])


@unregistered.get("/messages", response_model=list[TrackerMessageOut], summary="Tracker messages seen in the last scan")
def list_tracker_messages(request: Request, _: Auth, db: Db) -> list[TrackerMessageOut]:
    """Every distinct error message with how it is classified; unknown ones first, then by number of torrents."""
    classify = _manager(request).engine.classify_message
    marks = unregistered_service.marks(db)
    ids = {(m.message_key, m.tracker_host): m.id for m in db.scalars(select(models.TrackerMessageMark))}
    seen: dict[tuple[str, str], tuple[str, set[tuple[int, str]]]] = {}
    stmt = (
        select(models.Torrent.client_id, models.Torrent.hash, models.Torrent.tracker_status)
        .join(models.DownloadClient)
        .where(models.DownloadClient.enabled.is_(True))
        .order_by(models.Torrent.client_id, models.Torrent.hash)
    )
    for cid, h, statuses in db.execute(stmt):
        for st in statuses or ():
            if st["message"] and st["tracker_class"] != TrackerClass.OK.value:
                key = (tracker_message_key(st["message"]), st["host"] or "")
                seen.setdefault(key, (st["message"], set()))[1].add((cid, h))
    out = []
    for (key, host), (message, torrents) in seen.items():
        builtin = classify(message, host or None)
        out.append(
            TrackerMessageOut(
                message=message,
                message_key=key,
                tracker_host=host or None,
                tracker_class=classify(message, host or None, marks),
                builtin_class=builtin,
                torrents=len(torrents),
                torrents_all_trackers=0,  # below
                mark_id=ids.get((key, host), ids.get((key, ""))),
                can_mark_removed=builtin is not TrackerClass.TRACKER_PROBLEM,
            )
        )
    everywhere: dict[str, set[tuple[int, str]]] = {}
    for (key, _host), (_message, torrents) in seen.items():
        everywhere.setdefault(key, set()).update(torrents)
    for m in out:
        m.torrents_all_trackers = len(everywhere[m.message_key])
    unknown = TrackerClass.UNKNOWN_ERROR
    return sorted(out, key=lambda m: (m.tracker_class is not unknown, -m.torrents, m.message_key, m.tracker_host or ""))


def _held_back(db: Session) -> list[tuple[list[str], models.UnregisteredWatch]]:
    """Tracker hosts and streak of every torrent the last scan held back (SPEC 5.7 U5), released ones included."""
    code = ReasonCode.UNREGISTERED_TRACKER_HOLD.value
    same = lambda m: (m.client_id == models.Candidate.client_id) & (m.hash == models.Candidate.hash)  # noqa: E731
    stmt = (
        select(models.Candidate.reasons, models.Torrent.tracker_hosts, models.UnregisteredWatch)
        .join(models.Torrent, same(models.Torrent))
        .join(models.UnregisteredWatch, same(models.UnregisteredWatch))
        .where(models.UnregisteredWatch.scans > 0)
    )
    return [
        (hosts or [], watch)
        for reasons, hosts, watch in db.execute(stmt).all()
        if any(r.get("code") == code for r in reasons or ())
    ]


def _released_hosts(db: Session) -> set[str]:
    """Hosts of which the owner released every torrent held back by the last scan."""
    open_, released = set(), set()
    for hosts, watch in _held_back(db):
        (released if watch.guard_released else open_).update(hosts)
    return released - open_


@unregistered.get("/would-remove", response_model=WouldRemovePage, summary='The record of "Show only" (SPEC 5.10)')
def list_would_remove(
    _: Auth,
    db: Db,
    page_no: Annotated[int, Query(ge=1, alias="page")] = 1,
    page_size: PageSize = 50,
    outcome: Annotated[list[WouldRemoveOutcome] | None, Query(description="repeatable")] = None,
) -> WouldRemovePage:
    """Every torrent that automatic mode would have removed, with what became of it. "working_again" means that the
    removal would have been wrong. Kept for 180 days after the last change, also when the torrent is gone."""
    w = models.WouldRemove
    wrong_first = case((w.outcome == "working_again", 0), (w.outcome == "listed_again", 1), else_=2)
    stmt = select(w).order_by(wrong_first, w.first_at.desc(), w.id.desc())
    if outcome:
        stmt = stmt.where(w.outcome.in_([x.value for x in outcome]))
    rows, total = page(db, stmt, page_no, page_size)
    counts = {x: 0 for x in WouldRemoveOutcome}
    counts |= {WouldRemoveOutcome(k): n for k, n in db.execute(select(w.outcome, func.count()).group_by(w.outcome))}
    keys = [(r.client_id, r.hash) for r in rows]
    cand = models.Candidate
    ids = {
        (cid, h): i
        for i, cid, h in db.execute(
            select(cand.id, cand.client_id, cand.hash).where(tuple_(cand.client_id, cand.hash).in_(keys))
        )
    }
    fields = (
        "id", "client_name", "hash", "name", "size_bytes", "tracker_host", "tracker_message", "reported_since",
        "first_at", "outcome", "outcome_at",
    )  # fmt: skip
    return WouldRemovePage(
        items=[
            WouldRemoveOut(
                **{f: getattr(r, f) for f in fields},
                candidate_id=ids.get((r.client_id, r.hash)),
                evidence=r.evidence,
                message=would_remove_service.message(WouldRemoveOutcome(r.outcome)),
            )
            for r in rows
        ],
        total=total,
        page=page_no,
        page_size=page_size,
        totals=counts,
        wrong=counts[WouldRemoveOutcome.WORKING_AGAIN],
        since=db.scalar(select(func.min(w.first_at))),
    )


@unregistered.get("/trackers", response_model=list[TrackerHealthOut], summary="Every tracker in the last scan")
def list_trackers(_: Auth, db: Db) -> list[TrackerHealthOut]:
    """How each tracker answered, and whether its unregistered torrents are held back. Held ones first."""
    rows = [
        r for r in db.scalars(select(models.TrackerHostState)) if r.working + r.problems + r.unregistered + r.silent
    ]
    released = _released_hosts(db)
    out = [
        TrackerHealthOut(
            tracker_host=r.tracker_host,
            torrents=r.working + r.problems + r.unregistered + r.silent,
            working=r.working,
            problems=r.problems,
            unregistered=r.unregistered,
            silent=r.silent,
            healthy=r.healthy,
            hold=r.hold,
            held=r.held,
            since=r.hold_since,
            until=r.hold_until,
            can_release=r.hold in ("share", "burst") and r.tracker_host not in released,
            released=r.hold in ("share", "burst") and r.tracker_host in released,
        )
        for r in rows
    ]
    return sorted(out, key=lambda t: (t.hold is None, t.healthy is not False, -t.torrents, t.tracker_host))


def _mark_out(m: models.TrackerMessageMark) -> MessageMarkOut:
    return MessageMarkOut(
        id=m.id,
        message=m.message,
        message_key=m.message_key,
        tracker_host=m.tracker_host or None,
        meaning=m.meaning,
        created_at=m.created_at,
    )


@unregistered.get("/marks", response_model=list[MessageMarkOut])
def list_message_marks(_: Auth, db: Db) -> list[MessageMarkOut]:
    return [_mark_out(m) for m in db.scalars(select(models.TrackerMessageMark).order_by(models.TrackerMessageMark.id))]


@unregistered.post(
    "/marks",
    response_model=MessageMarkOut,
    status_code=201,
    summary="Mark a message as 'removed' or 'ignore', for one tracker or all; replaces an existing mark",
)
def create_message_mark(body: MessageMarkIn, request: Request, p: Auth, db: Db) -> MessageMarkOut:
    """409 when ``removed`` is asked for a message that is a tracker problem or too general. Applies from the next
    scan; a torrent that already shows the message counts from when it was first seen."""
    message = sanitize_tracker_message(body.message)
    key, host = tracker_message_key(message), (body.tracker_host or "").rstrip(".")
    if not key:
        raise _validation("message", "the message is empty")
    if body.meaning is MessageMeaning.REMOVED:
        if _manager(request).engine.classify_message(message, host or None) is TrackerClass.TRACKER_PROBLEM:
            raise conflict(
                "this message describes a problem with the tracker or is too general; it cannot mean removed"
            )
    row = db.scalar(
        select(models.TrackerMessageMark).where(
            models.TrackerMessageMark.message_key == key, models.TrackerMessageMark.tracker_host == host
        )
    )
    if row is None:
        row = models.TrackerMessageMark(message_key=key, tracker_host=host)
        db.add(row)
    row.message, row.meaning, row.created_at = message, body.meaning.value, datetime.now(UTC)
    db.flush()
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"tracker message '{message}' marked as {body.meaning.value} for {host or 'all trackers'}",
        details={"entity": "tracker_message_mark", "id": row.id, "fields": ["meaning"]},
        commit=False,
    )
    db.commit()
    return _mark_out(row)


@unregistered.delete("/marks/{mark_id}", status_code=204)
def delete_message_mark(mark_id: int, p: Auth, db: Db) -> None:
    row = db.get(models.TrackerMessageMark, mark_id)
    if row is None:
        raise not_found("tracker message mark")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"mark on tracker message '{row.message}' removed",
        details={"entity": "tracker_message_mark", "id": mark_id, "fields": []},
        commit=False,
    )
    db.delete(row)
    db.commit()


@unregistered.post(
    "/holds/release",
    response_model=TrackerHoldReleaseOut,
    summary="Release the torrents of one tracker from the outage hold",
)
def release_tracker_hold(body: TrackerHoldReleaseIn, p: Auth, db: Db) -> TrackerHoldReleaseOut:
    """404 when the tracker is not held. Takes effect with the next scan; every torrent still needs its approval."""
    host = body.tracker_host.rstrip(".")
    state = db.get(models.TrackerHostState, host)
    if state is not None and state.hold == "unhealthy":
        raise conflict("this tracker has problems; its torrents are looked at again when it works")
    n = 0
    for hosts, watch in _held_back(db):
        if host in hosts and not watch.guard_released:
            watch.guard_released = True
            n += 1
    if not n:
        raise not_found("tracker hold")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"{n} torrent(s) of {host} released from the outage hold",
        details={"entity": "tracker_hold", "id": host, "fields": ["guard_released"]},
        commit=False,
    )
    db.commit()
    return TrackerHoldReleaseOut(released=n)


# ============================================================================================== audit
audit_log = APIRouter(prefix="/audit", tags=["audit"])


@audit_log.get("", response_model=Page[AuditOut], summary="Newest first")
def list_audit(
    _: Auth,
    db: Db,
    page_no: Annotated[int, Query(ge=1, alias="page")] = 1,
    page_size: PageSize = 50,
    event: Annotated[list[AuditEvent] | None, Query(description="repeatable")] = None,
    run_id: int | None = None,
    hash: Annotated[str | None, Query(max_length=64)] = None,  # noqa: A002
    since: datetime | None = None,
    until: datetime | None = None,
    include_dry_run: bool = True,
    group: Annotated[str | None, Query(max_length=160, description="data group id (SPEC 5.6 X10)")] = None,
) -> Page[AuditOut]:
    stmt = select(models.AuditEntry).order_by(models.AuditEntry.id.desc())
    if event:
        stmt = stmt.where(models.AuditEntry.event.in_([e.value for e in event]))
    if run_id is not None:
        stmt = stmt.where(models.AuditEntry.run_id == run_id)
    if hash:
        stmt = stmt.where(models.AuditEntry.hash == hash.lower())
    for value, op in ((since, "ge"), (until, "le")):
        if value is not None:
            value = value if value.tzinfo else value.replace(tzinfo=UTC)
            col = models.AuditEntry.ts
            stmt = stmt.where(col >= value if op == "ge" else col <= value)
    if not include_dry_run:
        stmt = stmt.where(models.AuditEntry.dry_run.is_(False))
    if group:
        stmt = stmt.where(models.AuditEntry.group == group)
    rows, total = page(db, stmt, page_no, page_size)
    return Page[AuditOut](items=[audit_out(r) for r in rows], total=total, page=page_no, page_size=page_size)


# ========================================================================================== dashboard
dashboard = APIRouter(prefix="/dashboard", tags=["dashboard"])


def _open_holds(db: Session, stats: dict | None) -> list[dict]:
    """Holds of the last evaluated scan, with the ones the owner has released since marked."""
    holds = (stats or {}).get("tracker_holds", [])
    released = _released_hosts(db) if holds else set()
    return [
        {**h, "released": True, "can_release": False}
        if h["kind"] != "unhealthy" and h["tracker_host"] in released
        else h
        for h in holds
    ]


def _last_run(db: Session, *where: Any) -> RunOut | None:
    done = models.Run.finished_at.is_not(None)
    row = db.scalar(select(models.Run).where(done, *where).order_by(models.Run.id.desc()).limit(1))
    return run_out(row) if row is not None else None


def _active(db: Session, *where: Any) -> int:
    active = models.Candidate.status.in_([x.value for x in lifecycle.ACTIVE])
    return db.scalar(select(func.count()).where(active, *where)) or 0


@dashboard.get("", response_model=DashboardOut)
def get_dashboard(request: Request, _: Auth, db: Db) -> DashboardOut:
    settings, prowlarr = get_settings(db), listings.get(db)
    counts = {s: 0 for s in CandidateStatus}
    reclaimable = ready = reclaimable_uncertain = ready_uncertain = 0
    for status, n, size in db.execute(
        select(
            models.Candidate.status, func.count(), func.coalesce(func.sum(models.Candidate.reclaimable_bytes), 0)
        ).group_by(models.Candidate.status)
    ):
        st = CandidateStatus(status)
        counts[st] = n
        if st in lifecycle.ACTIVE:
            reclaimable += size
    reclaimable_uncertain = (
        db.scalar(
            select(func.coalesce(func.sum(models.Candidate.reclaimable_bytes), 0)).where(
                models.Candidate.status.in_([x.value for x in lifecycle.ACTIVE]),
                models.Candidate.reclaimable_uncertain.is_(True),
            )
        )
        or 0
    )
    held = 0  # ready candidates whose data deletion waits for file-list indexing (SPEC 4.4)
    for reasons, size, uncertain in db.execute(
        select(
            models.Candidate.reasons, models.Candidate.reclaimable_bytes, models.Candidate.reclaimable_uncertain
        ).where(models.Candidate.status.in_([x.value for x in lifecycle.READY]))
    ):
        if any(r.get("code") == ReasonCode.FILE_LISTS_INCOMPLETE.value for r in reasons or ()):
            held += size or 0
        else:
            ready += size or 0
            ready_uncertain += (size or 0) if uncertain else 0
    kept_by_media = db.scalar(
        select(func.count()).where(models.Torrent.headline_reason == ReasonCode.STILL_IN_MEDIA_SERVER.value)
    )
    freed_q = select(func.coalesce(func.sum(models.AuditEntry.bytes_freed), 0)).where(
        models.AuditEntry.event.in_([AuditEvent.ACTION.value, AuditEvent.REMOVAL_CONFIRMED.value]),
        models.AuditEntry.result == "ok",
        models.AuditEntry.dry_run.is_(False),
    )
    freed_total = db.scalar(freed_q) or 0
    freed_30d = db.scalar(freed_q.where(models.AuditEntry.ts >= datetime.now(UTC) - timedelta(days=30))) or 0
    last = db.scalar(select(models.Run).order_by(models.Run.id.desc()).limit(1))
    evaluated_at = db.scalar(
        select(models.Run.started_at)
        .where(models.Run.status == "succeeded", models.Run.trigger != RunTrigger.RECHECK.value)
        .order_by(models.Run.id.desc())
        .limit(1)
    )
    recent = db.scalars(
        select(models.AuditEntry)
        .where(models.AuditEntry.event == AuditEvent.ACTION.value)
        .order_by(models.AuditEntry.id.desc())
        .limit(10)
    )

    def health(model: type) -> tuple[int, int, int]:
        total = db.scalar(select(func.count()).select_from(model)) or 0
        enabled = db.scalar(select(func.count()).select_from(model).where(model.enabled.is_(True))) or 0
        failing = (
            db.scalar(
                select(func.count()).select_from(model).where(model.enabled.is_(True), model.last_error.is_not(None))
            )
            or 0
        )
        return total, enabled, failing

    unregistered_counts = {s: 0 for s in CandidateStatus}
    for status, n in db.execute(
        select(models.Candidate.status, func.count())
        .where(models.Candidate.kind == CandidateKind.UNREGISTERED.value)
        .group_by(models.Candidate.status)
    ):
        unregistered_counts[CandidateStatus(status)] = n
    evaluated_stats = db.scalar(
        select(models.Run.stats).where(models.Run.status == "succeeded").order_by(models.Run.id.desc()).limit(1)
    )
    progress = file_index_progress(db)
    it, ie, ifl = health(models.ArrInstance)
    ct, ce, cf = health(models.DownloadClient)
    mt, me, mf = health(models.MediaServer)
    return DashboardOut(
        mode=settings["mode"],
        reclaimable_bytes=reclaimable,
        ready_bytes=ready,
        ready_after_indexing_bytes=held,
        reclaimable_uncertain_bytes=reclaimable_uncertain,
        ready_uncertain_bytes=ready_uncertain,
        kept_by_media_server=kept_by_media or 0,
        evaluated_at=evaluated_at,
        freed_bytes_total=freed_total,
        freed_bytes_30d=freed_30d,
        candidate_counts=counts,
        last_run=run_out(last) if last else None,
        running_run_id=_manager(request).running_run_id,
        # the env switch ARRJANITOR_SCHEDULER=false means no scheduler task runs at all
        next_run_at=compute_next_run(db, request.app.state.started_at, _manager(request).clock())
        if request.app.state.env.scheduler
        else None,
        next_recheck_at=compute_next_recheck(db, request.app.state.started_at)
        if request.app.state.env.scheduler
        else None,
        last_recheck=_last_run(db, models.Run.trigger == RunTrigger.RECHECK.value),
        last_full_scan=_last_run(db, models.Run.trigger.not_in([RunTrigger.RECHECK.value, RunTrigger.FORCE.value])),
        recent_actions=[audit_out(r) for r in recent],
        sources=SourceHealth(
            instances_total=it,
            instances_enabled=ie,
            instances_failing=ifl,
            clients_total=ct,
            clients_enabled=ce,
            clients_failing=cf,
            media_servers_total=mt,
            media_servers_enabled=me,
            media_servers_failing=mf,
        ),
        rare_pending=db.scalar(
            select(func.count()).where(models.Candidate.rare.is_(True), models.Candidate.status == "pending_approval")
        )
        or 0,
        rare=_active(db, models.Candidate.rare.is_(True)),
        would_remove_not_yet=_active(
            db,
            models.Candidate.auto_removal["ready"].as_boolean().is_(False),
            models.Candidate.kind == CandidateKind.UNREGISTERED.value,
        ),
        would_remove_wrong=db.scalar(
            select(func.count()).where(models.WouldRemove.outcome == WouldRemoveOutcome.WORKING_AGAIN.value)
        )
        or 0,
        would_remove=_active(db, models.Candidate.auto_removal["ready"].as_boolean().is_(True)),
        prowlarr_error=prowlarr.last_error if prowlarr is not None and prowlarr.enabled else None,
        log_error=log_target.problem(),
        daily_check=daily_check_out(db, settings, _forecast(request, db)),
        client_list_holds=[
            DashboardListHoldOut(client_id=r.id, client_name=r.name, hold=hold)
            for r in db.scalars(
                select(models.DownloadClient)
                .where(models.DownloadClient.enabled.is_(True))
                .order_by(models.DownloadClient.name)
            )
            if (hold := list_hold_out(r)) is not None
        ],
        unregistered_counts=unregistered_counts,
        unregistered_pending=unregistered_counts[CandidateStatus.PENDING_APPROVAL],
        tracker_holds=_open_holds(db, evaluated_stats) if settings["clean_unregistered"] else [],
        file_indexing=[
            FileIndexingOut(client_id=cid, client_name=cname, indexed=k, total=n)
            for cid, cname in db.execute(
                select(models.DownloadClient.id, models.DownloadClient.name)
                .where(models.DownloadClient.enabled.is_(True))
                .order_by(models.DownloadClient.name)
            )
            for k, n in [progress.get(cid, (0, 0))]
            if k < n
        ],
    )


ROUTERS = [rules, exclusions, runs, torrents, candidates, unregistered, audit_log, dashboard]
