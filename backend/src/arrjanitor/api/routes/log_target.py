"""Sending log events elsewhere (SPEC 11.1)."""

from __future__ import annotations

import dataclasses
import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from arrjanitor.contracts.events import LogTargetConfig
from arrjanitor.db import models
from arrjanitor.services import events, log_target
from arrjanitor.services.audit import audit
from arrjanitor.services.runner import safe_error
from arrjanitor.services.urls import UrlError, normalize_service_url

from ..deps import Principal, get_db, require_auth
from ..errors import ApiError
from ..schemas import ErrorCode, LoggingOut, LoggingPatch, LogStatusOut, LogTargetOut, LogTestOut

router = APIRouter(prefix="/logging", tags=["logging"])
Auth = Annotated[Principal, Depends(require_auth)]
Db = Annotated[Session, Depends(get_db)]


def _bad(field: str, message: str) -> ApiError:
    return ApiError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "request validation failed",
        [{"loc": ["body", field], "msg": message, "type": field}],
    )


def _values(db: Session) -> dict[str, Any]:
    row = log_target.get(db)
    if row is None:
        return LogTargetOut().model_dump(mode="json")
    return {k: getattr(row, k) for k in LogTargetOut.model_fields}


def _merged(db: Session, body: LoggingPatch) -> LogTargetOut:
    v = LogTargetOut(**{**_values(db), **body.model_dump(exclude_unset=True, exclude_none=True, mode="json")})
    if v.tls and v.protocol.value.endswith("udp"):
        raise _bad("tls", "TLS needs TCP")
    if v.host:
        host = f"[{v.host}]" if ":" in v.host else v.host
        try:
            if any(ch in v.host for ch in "/@?# "):
                raise UrlError("enter a host name or an IP address only")
            normalize_service_url(f"http://{host}:{v.port}")
        except UrlError as exc:
            raise _bad("host", str(exc)) from exc
    return v


def _out(request: Request, db: Session) -> LoggingOut:
    env, sink = request.app.state.env, events.remote.sink
    status = None
    if sink is not None:
        status = LogStatusOut(**dataclasses.asdict(sink.status()))
    elif log_target.startup_error is not None:
        status = LogStatusOut(
            queued=0, sent=0, dropped=0, last_sent_at=None, last_error=log_target.startup_error, last_error_at=None
        )
    return LoggingOut(
        local_format=env.log_format,
        local_level=env.log_level.lower(),
        remote=LogTargetOut(**_values(db)),
        status=status,
    )


@router.get("", response_model=LoggingOut)
def get_logging(request: Request, _: Auth, db: Db) -> LoggingOut:
    return _out(request, db)


@router.patch("", response_model=LoggingOut, summary="Takes effect at once")
def patch_logging(body: LoggingPatch, request: Request, p: Auth, db: Db) -> LoggingOut:
    v = _merged(db, body)
    if v.enabled and not v.host:
        raise _bad("host", "enter the address of the log server")
    row = log_target.get(db)
    if row is None:
        row = models.LogTarget(id=1)
        db.add(row)
    for k, value in v.model_dump(mode="json").items():
        setattr(row, k, value)
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message="log target changed",
        details={"entity": "log_target", "id": 1, "fields": sorted(body.model_fields_set)},
    )
    log_target.apply(db, request.app.state.integrations)
    return _out(request, db)


@router.post("/test", response_model=LogTestOut, summary="Sends one test event with the given, unsaved values")
def test_logging(body: LoggingPatch, request: Request, _: Auth, db: Db) -> LogTestOut:
    v, integ = _merged(db, body), request.app.state.integrations
    if not v.host:
        raise _bad("host", "enter the address of the log server")
    cfg = LogTargetConfig(**v.model_dump(exclude={"enabled"}))
    db.commit()
    sink, code = None, secrets.token_hex(4)
    try:
        log_target.check(integ, cfg)
        sink = integ.make_log_sink(cfg)
        error = sink.send_test(log_target.test_event(code))
    except Exception as exc:  # noqa: BLE001 - reported to the owner
        error = safe_error(exc)
    finally:
        if sink is not None:
            sink.close(0.0)
    if error is not None:
        return LogTestOut(ok=False, message=error)
    udp = v.protocol.value.endswith("udp")
    text = f'Search your log server for "{code}".'
    if udp:
        text = f'Sent. UDP does not confirm that it arrived: search your log server for "{code}".'
    return LogTestOut(ok=True, code=code, message=text if udp else f"The log server accepted it. {text}")
