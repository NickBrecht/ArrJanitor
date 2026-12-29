from __future__ import annotations

import platform

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from arrjanitor import DISPLAY_VERSION
from arrjanitor.services import daily

from ..deps import Principal, admin_exists, get_db, require_auth
from ..schemas import HealthOut, SystemStatusOut

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthOut, summary="Liveness/readiness (no auth)")
def health(db: Session = Depends(get_db)) -> HealthOut:
    try:
        db.execute(text("SELECT 1"))
        status = "ok"
    except Exception:  # noqa: BLE001
        status = "degraded"
    return HealthOut(status=status, version=DISPLAY_VERSION)


@router.get("/system/status", response_model=SystemStatusOut)
def system_status(
    request: Request, db: Session = Depends(get_db), _: Principal = Depends(require_auth)
) -> SystemStatusOut:
    return SystemStatusOut(
        version=DISPLAY_VERSION,
        started_at=request.app.state.started_at,
        db_revision=request.app.state.db_revision,
        python_version=platform.python_version(),
        setup_required=not admin_exists(db),
        timezone=daily.timezone_name(),
    )
