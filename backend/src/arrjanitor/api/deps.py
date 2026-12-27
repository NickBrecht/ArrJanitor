"""FastAPI dependencies: DB session, authentication principal, CSRF."""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from arrjanitor.auth.passwords import token_digest
from arrjanitor.db import models

from .errors import ApiError
from .schemas import ErrorCode

SESSION_COOKIE = "arrjanitor_session"
API_KEY_HEADER = "X-Api-Key"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.sessionmaker() as session:
        yield session


@dataclass(frozen=True)
class Principal:
    method: str  # "session" | "api_key"
    actor: str  # "user:<name>" | "api_key"
    username: str | None
    session_id: int | None = None
    csrf_token: str | None = None


def admin_exists(db: Session) -> bool:
    return db.scalar(select(models.AdminUser.id).limit(1)) is not None


def resolve_principal(request: Request, db: Session) -> Principal | None:
    key = request.headers.get(API_KEY_HEADER)
    if key:
        stored = db.get(models.Setting, "api_key")
        if stored is not None and hmac.compare_digest(key.encode(), str(stored.value).encode()):
            return Principal(method="api_key", actor="api_key", username=None)
        request.app.state.api_key_failures.failure(request.client.host if request.client else "unknown")
        return None
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    sess = db.scalar(select(models.AuthSession).where(models.AuthSession.token_hash == token_digest(token)))
    now = datetime.now(UTC)
    if sess is None or sess.expires_at <= now:
        return None
    user = db.get(models.AdminUser, sess.user_id)
    if user is None:
        return None
    sess.last_seen_at = now
    db.commit()
    return Principal("session", f"user:{user.username}", user.username, sess.id, sess.csrf_token)


def require_auth(request: Request, db: Session = Depends(get_db)) -> Principal:
    principal = resolve_principal(request, db)
    if principal is None:
        if not admin_exists(db):
            raise ApiError(401, ErrorCode.SETUP_REQUIRED, "initial setup required: POST /api/v1/auth/setup")
        raise ApiError(401, ErrorCode.UNAUTHORIZED, "authentication required")
    if principal.method == "session" and request.method not in SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not principal.csrf_token or not hmac.compare_digest(sent.encode(), principal.csrf_token.encode()):
            raise ApiError(403, ErrorCode.CSRF_FAILED, f"missing or invalid {CSRF_HEADER} header")
    return principal
