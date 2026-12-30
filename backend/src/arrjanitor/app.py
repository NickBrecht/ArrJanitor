"""Application factory. ``uvicorn --factory arrjanitor.app:create_app`` or ``python -m arrjanitor``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import DISPLAY_VERSION
from . import engine as engine_module
from .api import errors
from .api.deps import admin_exists
from .api.middleware import SecurityMiddleware
from .api.routes import auth, core, docs, prowlarr, settings, sources, system
from .api.routes import log_target as log_target_routes
from .api.schemas import ErrorResponse
from .auth.ratelimit import FailureLog, LoginLimiter
from .config import EnvConfig, get_env_config
from .contracts.events import EventName, LogLevel
from .db.session import DatabaseDamagedError, make_engine, make_sessionmaker, migrate
from .fsperms import harden_config_dir
from .scheduler import scheduler_loop
from .services import events, log_target
from .services.bootstrap import seed_defaults
from .services.runner import Integrations, RunManager
from .services.setup_token import ensure_setup_token

log = logging.getLogger("arrjanitor")
API_PREFIX = "/api/v1"
ERROR_RESPONSES = {
    401: {"model": ErrorResponse, "description": "unauthorized / setup_required"},
    403: {"model": ErrorResponse, "description": "csrf_failed / forbidden"},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse, "description": "validation_error"},
    429: {"model": ErrorResponse, "description": "rate_limited"},
}


def create_app(
    env: EnvConfig | None = None, *, integrations: Integrations | None = None, engine_impl: Any = None
) -> FastAPI:
    """``integrations`` / ``engine_impl`` override the real factories and engine (tests inject fakes)."""
    env = env or get_env_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        harden_config_dir(env.config_dir)
        env.config_dir.mkdir(parents=True, exist_ok=True)
        migration_engine = make_engine(env.db_path)
        try:
            app.state.db_revision = migrate(migration_engine, backup_dir=env.backup_dir)
        except DatabaseDamagedError as exc:
            log.error("%s", exc)
            raise
        finally:
            migration_engine.dispose()
        engine = make_engine(env.db_path)  # serving engine: no connection left over from the migration
        app.state.sessionmaker = make_sessionmaker(engine)
        with app.state.sessionmaker() as session:
            seed_defaults(session)
            app.state.setup_token = ensure_setup_token(env.setup_token_path, admin_exists(session))
        harden_config_dir(env.config_dir)  # files created by this start (db, wal, migration backup)
        if env.allowed_host_names() is None:
            log.warning("ARRJANITOR_ALLOWED_HOSTS=* : any Host header is accepted (no DNS-rebinding protection)")
        integrations = app.state.integrations or Integrations.default()
        app.state.integrations = integrations
        app.state.runs = RunManager(app.state.sessionmaker, integrations, app.state.engine or engine_module)
        app.state.runs.recover()
        lines = events.LogLineHandler(level=logging.WARNING)
        logging.getLogger().addHandler(lines)
        with app.state.sessionmaker() as session:
            log_target.apply(session, integrations)
        events.emit(EventName.APP_STARTED, LogLevel.INFO, f"ArrJanitor {DISPLAY_VERSION} started")
        task = None
        if env.scheduler:
            task = asyncio.create_task(scheduler_loop(app.state.runs, app.state.started_at))
        log.info("ArrJanitor %s started, config dir %s", DISPLAY_VERSION, env.config_dir)
        yield
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        app.state.runs.wait(timeout=30)
        engine.dispose()
        events.emit(EventName.APP_STOPPED, LogLevel.INFO, "ArrJanitor stopped")
        logging.getLogger().removeHandler(lines)
        events.remote.use(None, None)

    app = FastAPI(
        title="ArrJanitor",
        version=DISPLAY_VERSION,
        description="Removes superseded Sonarr/Radarr torrents once private-tracker rules allow it.",
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,  # self-hosted script-free page in api/routes/docs.py (security N2)
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.env = env
    app.state.started_at = datetime.now(UTC)
    app.state.login_limiter = LoginLimiter()
    app.state.db_revision = None
    app.state.integrations = integrations
    app.state.engine = engine_impl
    app.state.setup_token = None
    app.state.setup_lock = threading.Lock()
    app.state.api_key_failures = FailureLog("X-Api-Key")
    errors.install(app)
    app.add_middleware(SecurityMiddleware, allowed_hosts=env.allowed_host_names())

    api = APIRouter(prefix=API_PREFIX, responses=ERROR_RESPONSES)
    for r in (
        docs.router,
        system.router,
        auth.router,
        settings.router,
        sources.instances,
        sources.clients,
        sources.media_servers,
        prowlarr.router,
        log_target_routes.router,
        *core.ROUTERS,
    ):
        api.include_router(r)
    app.include_router(api)

    static_dir = env.resolved_static_dir()
    if static_dir is not None:
        _mount_spa(app, static_dir)
    return app


def _mount_spa(app: FastAPI, static_dir: Path) -> None:
    assets = static_dir / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")
    index = static_dir / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        candidate = (static_dir / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(static_dir.resolve()):
            return FileResponse(candidate)
        if path.startswith("api/"):
            from .api.errors import not_found

            raise not_found("endpoint")
        return FileResponse(index)
