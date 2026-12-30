from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.auth.passwords import new_api_key
from arrjanitor.contracts.models import Mode
from arrjanitor.db import models
from arrjanitor.services import daily, lifecycle, unregistered
from arrjanitor.services.audit import audit
from arrjanitor.services.bootstrap import get_settings

from ..deps import Principal, get_db, require_auth
from ..errors import not_implemented
from ..schemas import MASK, ApiKeyOut, CandidateStatus, SettingsOut, SettingsPatch

router = APIRouter(prefix="/settings", tags=["settings"])


def _out(db: Session) -> SettingsOut:
    values = get_settings(db)
    values["api_key"] = MASK
    return SettingsOut(**values)


@router.get("", response_model=SettingsOut)
def read_settings(db: Session = Depends(get_db), _: Principal = Depends(require_auth)) -> SettingsOut:
    return _out(db)


@router.patch("", response_model=SettingsOut)
def patch_settings(
    body: SettingsPatch,
    request: Request,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_auth),
) -> SettingsOut:
    changes = body.model_dump(exclude_unset=True, exclude_none=True, mode="json")
    if changes.get("protect_rare") or changes.get("unregistered_auto", "off") != "off":
        raise not_implemented("this setting")  # never accept a protection that does not protect yet
    old_mode = Mode(get_settings(db)["mode"])
    for key, value in changes.items():
        row = db.get(models.Setting, key)
        if row is None:
            db.add(models.Setting(key=key, value=value))
        else:
            row.value = value
    if changes.get("clean_unregistered") is False:
        unregistered.clear(db)  # SPEC 5.7: off = nothing about trackers is kept (the owner's marks are)
    if {"daily_check_enabled", "daily_check_time"} & changes.keys():
        daily.reset(db, request.app.state.runs.clock())  # SPEC 6.7 V3: counts from now on
    db.commit()
    if changes:
        audit(
            db,
            actor=principal.actor,
            event="config_changed",
            result="ok",
            message="settings updated",
            details={"entity": "settings", "fields": sorted(changes)},
        )
    if "mode" in changes and Mode(changes["mode"]) is not old_mode:
        _replan_queue(db, Mode(changes["mode"]), principal.actor)
    return _out(db)


def _replan_queue(db: Session, mode: Mode, actor: str) -> None:
    """Mode change re-plans existing candidates at once (SPEC 6.6); one summary audit entry, not one per row."""
    moved: Counter[str] = Counter()
    ended = 0  # approvals in advance
    for cand in db.scalars(select(models.Candidate)):
        prev = CandidateStatus(cand.status)
        if cand.advance_approval is not None and (mode is Mode.REPORT or not cand.requires_approval):
            if mode is not Mode.MANUAL:  # SPEC 6.7 V5
                ended += 1
                cand.advance_approval = cand.owner_delete_data = cand.decided_by = cand.decided_at = None
        new = lifecycle.status_on_mode_change(prev, mode, bool(cand.requires_approval))
        if new is not prev:
            moved[f"{prev.value} -> {new.value}"] += 1
            cand.status = new.value
            if prev is CandidateStatus.APPROVED:
                cand.decided_by = cand.decided_at = cand.owner_delete_data = None
    db.commit()
    if ended:
        text = f"mode changed to {mode.value}: {ended} approval(s) in advance ended"
        audit(db, actor=actor, event="approval_withdrawn", result="ok", message=text, details={"mode": mode.value})
    if moved:
        total = sum(moved.values())
        parts = ", ".join(f"{n} {k}" for k, n in sorted(moved.items()))
        audit(
            db,
            actor=actor,
            event="candidate_status",
            result="ok",
            message=f"mode changed to {mode.value}: {total} candidate(s) re-planned ({parts})",
            details={"mode": mode.value, "moved": dict(moved)},
        )


@router.post("/api-key/regenerate", response_model=ApiKeyOut, summary="New API key (only time it is shown)")
def regenerate_api_key(db: Session = Depends(get_db), principal: Principal = Depends(require_auth)) -> ApiKeyOut:
    key = new_api_key()
    row = db.get(models.Setting, "api_key")
    if row is None:
        db.add(models.Setting(key="api_key", value=key))
    else:
        row.value = key
    db.commit()
    audit(db, actor=principal.actor, event="auth", result="ok", message="API key regenerated")
    return ApiKeyOut(api_key=key)
