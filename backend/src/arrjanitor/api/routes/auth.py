from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import delete
from sqlalchemy.orm import Session

from arrjanitor.auth.passwords import hash_password, new_token, token_digest, verify_password
from arrjanitor.db import models
from arrjanitor.services.audit import audit
from arrjanitor.services.bootstrap import get_settings
from arrjanitor.services.setup_token import discard_setup_token, token_matches

from ..deps import SESSION_COOKIE, Principal, admin_exists, get_db, require_auth, resolve_principal
from ..errors import ApiError, conflict
from ..schemas import AuthStateOut, ErrorCode, LoginIn, PasswordChangeIn, SessionOut, SetupIn

log = logging.getLogger("arrjanitor.auth")
router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _start_session(request: Request, response: Response, db: Session, user: models.AdminUser) -> SessionOut:
    ttl = timedelta(hours=int(get_settings(db)["session_ttl_hours"]))
    token, csrf = new_token(), new_token()
    expires = datetime.now(UTC) + ttl
    db.add(
        models.AuthSession(
            token_hash=token_digest(token),
            csrf_token=csrf,
            user_id=user.id,
            expires_at=expires,
            user_agent=(request.headers.get("user-agent") or "")[:255] or None,
        )
    )
    db.commit()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(ttl.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=request.app.state.env.secure_cookies,
        path="/",
    )
    return SessionOut(username=user.username, csrf_token=csrf, expires_at=expires)


@router.get("/state", response_model=AuthStateOut, summary="Who am I / is setup required (no auth)")
def auth_state(request: Request, db: Session = Depends(get_db)) -> AuthStateOut:
    p = resolve_principal(request, db)
    return AuthStateOut(
        setup_required=not admin_exists(db),
        authenticated=p is not None,
        username=p.username if p else None,
        method=p.method if p else None,
        csrf_token=p.csrf_token if p else None,
    )


@router.post("/setup", response_model=SessionOut, status_code=201, summary="Create the admin (first run only)")
def setup(body: SetupIn, request: Request, response: Response, db: Session = Depends(get_db)) -> SessionOut:
    with request.app.state.setup_lock:  # two correct-token requests at once must not create two admins
        return _setup_locked(body, request, response, db)


def _setup_locked(body: SetupIn, request: Request, response: Response, db: Session) -> SessionOut:
    if admin_exists(db):
        raise conflict("setup already completed")
    limiter = request.app.state.login_limiter
    ip = _client_ip(request)
    if limiter.blocked(ip):
        raise ApiError(429, ErrorCode.RATE_LIMITED, "too many failed attempts, try again later")
    if not token_matches(request.app.state.setup_token, body.setup_token):
        limiter.failure(ip)
        log.warning("first-run setup rejected: wrong setup token (from %s)", ip)
        raise ApiError(
            401, ErrorCode.SETUP_TOKEN_INVALID, "wrong setup token: see the container log or <config>/setup-token"
        )
    user = models.AdminUser(username=body.username, password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    request.app.state.setup_token = None
    discard_setup_token(request.app.state.env.setup_token_path)
    limiter.success(ip)
    audit(db, actor=f"user:{user.username}", event="auth", result="ok", message="admin account created")
    return _start_session(request, response, db, user)


@router.post("/login", response_model=SessionOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> SessionOut:
    limiter = request.app.state.login_limiter
    ip = _client_ip(request)
    if limiter.blocked(ip):
        raise ApiError(429, ErrorCode.RATE_LIMITED, "too many failed logins, try again later")
    if not admin_exists(db):
        raise ApiError(401, ErrorCode.SETUP_REQUIRED, "initial setup required: POST /api/v1/auth/setup")
    user = db.query(models.AdminUser).filter(models.AdminUser.username == body.username).one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        limiter.failure(ip)
        audit(
            db,
            actor="anonymous",
            event="auth",
            result="failed",
            message="login failed",
            details={"username": body.username[:64], "ip": ip},
        )
        raise ApiError(401, ErrorCode.UNAUTHORIZED, "invalid username or password")
    limiter.success(ip)
    audit(db, actor=f"user:{user.username}", event="auth", result="ok", message="login", details={"ip": ip})
    return _start_session(request, response, db, user)


@router.post("/logout", status_code=204)
def logout(response: Response, principal: Principal = Depends(require_auth), db: Session = Depends(get_db)) -> None:
    if principal.session_id is not None:
        db.execute(delete(models.AuthSession).where(models.AuthSession.id == principal.session_id))
        db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.put("/password", status_code=204, summary="Change password; ends all other sessions")
def change_password(
    body: PasswordChangeIn, principal: Principal = Depends(require_auth), db: Session = Depends(get_db)
) -> None:
    if principal.username is None:
        raise ApiError(403, ErrorCode.FORBIDDEN, "password change requires a session login, not the API key")
    user = db.query(models.AdminUser).filter(models.AdminUser.username == principal.username).one()
    if not verify_password(body.current_password, user.password_hash):
        raise ApiError(401, ErrorCode.UNAUTHORIZED, "current password is wrong")
    user.password_hash = hash_password(body.new_password)
    user.password_changed_at = datetime.now(UTC)
    db.execute(delete(models.AuthSession).where(models.AuthSession.id != principal.session_id))
    db.commit()
    audit(db, actor=principal.actor, event="auth", result="ok", message="password changed")
