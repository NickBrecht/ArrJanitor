"""Arr instances and download clients: CRUD + connection tests.

Secret rules (SPEC 8.4): responses mask; PATCH with MASK/omitted keeps the stored secret; changing the
URL origin (scheme/host/port) requires the secret again (422 secret_required), and so does testing an
unsaved form against a different origin with a stored secret. Connection tests resolve the host and refuse
link-local/metadata targets first.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from arrjanitor.contracts.models import (
    RETIRED_TORRENT_DAYS,
    ArrInstanceConfig,
    ArrKind,
    ClientKind,
    DownloadClientConfig,
    MediaServerConfig,
    MediaServerKind,
    PathMapping,
    normalize_path,
)
from arrjanitor.db import models
from arrjanitor.services import client_lists
from arrjanitor.services.audit import audit
from arrjanitor.services.runner import Integrations, retire_client_torrents, safe_error
from arrjanitor.services.urls import UrlError, normalize_service_url, same_origin

from ..deps import Principal, get_db, require_auth
from ..errors import ApiError, conflict, not_found
from ..schemas import (
    MASK,
    ClientAcceptListIn,
    ClientIn,
    ClientListHoldReason,
    ClientOut,
    ClientPatch,
    ClientTestIn,
    ErrorCode,
    InstanceIn,
    InstanceOut,
    InstancePatch,
    InstanceTestIn,
    MediaServerIn,
    MediaServerOut,
    MediaServerPatch,
    MediaServerTestIn,
    PathMappingIn,
    TestResultOut,
)
from ..serialize import client_out, file_index_progress, instance_out, media_server_out

Auth = Annotated[Principal, Depends(require_auth)]
Db = Annotated[Session, Depends(get_db)]


def _url(value: str) -> str:
    try:
        return normalize_service_url(value)
    except UrlError as exc:
        raise ApiError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "request validation failed",
            [{"loc": ["body", "url"], "msg": str(exc), "type": "url"}],
        ) from exc


def _secret_required(field: str) -> ApiError:
    return ApiError(
        422,
        ErrorCode.SECRET_REQUIRED,
        f"re-enter the {field.replace('_', ' ')} when changing the URL's host, port or scheme",
        [{"loc": ["body", field], "msg": "required when the URL origin changes", "type": "secret_required"}],
    )


def _real(secret: str | None) -> bool:
    return secret is not None and secret != MASK


def _integrations(request: Request) -> Integrations:
    return request.app.state.integrations


def _commit_unique(db: Session, what: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise conflict(f"a {what} with this name already exists") from exc


def _run_test(fn: Any, close: bool = True) -> TestResultOut:
    obj = None
    try:
        obj = fn()
        r = obj.test_connection()
        return TestResultOut(ok=r.ok, message=r.message, version=r.version)
    except Exception as exc:  # noqa: BLE001 - reported to the user, sanitized
        return TestResultOut(ok=False, message=safe_error(exc))
    finally:
        if obj is not None and close:
            try:
                obj.close()
            except Exception:  # noqa: BLE001, S110
                pass


def _test_arr(integ: Integrations, cfg: ArrInstanceConfig) -> TestResultOut:
    def make() -> Any:
        integ.check_target(cfg.url)
        return integ.make_arr_client(cfg)

    return _run_test(make)


def _test_client(integ: Integrations, cfg: DownloadClientConfig) -> TestResultOut:
    def make() -> Any:
        integ.check_target(cfg.url)
        return integ.make_download_client(cfg)

    return _run_test(make)


# =========================================================================================== instances
instances = APIRouter(prefix="/instances", tags=["instances"])


def _get_instance(db: Session, instance_id: int) -> models.ArrInstance:
    row = db.get(models.ArrInstance, instance_id)
    if row is None:
        raise not_found("instance")
    return row


@instances.get("", response_model=list[InstanceOut])
def list_instances(_: Auth, db: Db) -> list[InstanceOut]:
    return [instance_out(r) for r in db.scalars(select(models.ArrInstance).order_by(models.ArrInstance.name))]


@instances.post("", response_model=InstanceOut, status_code=201)
def create_instance(body: InstanceIn, p: Auth, db: Db) -> InstanceOut:
    if not _real(body.api_key):
        raise _secret_required("api_key")
    row = models.ArrInstance(**body.model_dump(exclude={"url"}), url=_url(body.url))
    db.add(row)
    _commit_unique(db, "instance")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"instance '{row.name}' added",
        details={"entity": "instance", "id": row.id, "fields": sorted(body.model_fields_set)},
    )
    return instance_out(row)


@instances.post("/test", response_model=TestResultOut, summary="Test unsaved settings")
def test_instance_settings(body: InstanceTestIn, request: Request, _: Auth, db: Db) -> TestResultOut:
    url = _url(body.url)
    api_key = body.api_key
    if not _real(api_key):
        stored = db.get(models.ArrInstance, body.id) if body.id is not None else None
        if stored is None or not same_origin(stored.url, url):
            raise _secret_required("api_key")
        api_key = stored.api_key
    cfg = ArrInstanceConfig(
        id=body.id or 0,
        name=body.name,
        kind=ArrKind(body.kind),
        url=url,
        api_key=api_key,
        timeout_s=body.timeout_s,
        verify_tls=body.verify_tls,
    )
    return _test_arr(_integrations(request), cfg)


@instances.get("/{instance_id}", response_model=InstanceOut)
def get_instance(instance_id: int, _: Auth, db: Db) -> InstanceOut:
    return instance_out(_get_instance(db, instance_id))


@instances.patch("/{instance_id}", response_model=InstanceOut)
def patch_instance(instance_id: int, body: InstancePatch, p: Auth, db: Db) -> InstanceOut:
    row = _get_instance(db, instance_id)
    changes = body.model_dump(exclude_unset=True)
    if "url" in changes and changes["url"] is not None:
        changes["url"] = _url(changes["url"])
        if not same_origin(row.url, changes["url"]) and not _real(changes.get("api_key")):
            raise _secret_required("api_key")
    if not _real(changes.get("api_key")):
        changes.pop("api_key", None)
    for k, v in changes.items():
        if v is not None:
            setattr(row, k, v)
    _commit_unique(db, "instance")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"instance '{row.name}' updated",
        details={"entity": "instance", "id": row.id, "fields": sorted(changes)},
    )
    return instance_out(row)


@instances.delete("/{instance_id}", status_code=204)
def delete_instance(instance_id: int, p: Auth, db: Db) -> None:
    row = _get_instance(db, instance_id)
    name = row.name
    db.delete(row)
    db.commit()
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"instance '{name}' deleted",
        details={"entity": "instance", "id": instance_id, "fields": []},
    )


@instances.post("/{instance_id}/test", response_model=TestResultOut, summary="Test saved instance")
def test_instance(instance_id: int, request: Request, _: Auth, db: Db) -> TestResultOut:
    from arrjanitor.services.configs import arr_config

    return _test_arr(_integrations(request), arr_config(_get_instance(db, instance_id)))


# ===================================================================================== download clients
clients = APIRouter(prefix="/download-clients", tags=["download-clients"])


def _get_client(db: Session, client_id: int) -> models.DownloadClient:
    row = db.get(models.DownloadClient, client_id)
    if row is None:
        raise not_found("download client")
    return row


@clients.get("", response_model=list[ClientOut])
def list_clients(_: Auth, db: Db) -> list[ClientOut]:
    progress = file_index_progress(db)
    rows = db.scalars(select(models.DownloadClient).order_by(models.DownloadClient.name))
    return [client_out(r, progress) for r in rows]


@clients.post("", response_model=ClientOut, status_code=201)
def create_client(body: ClientIn, p: Auth, db: Db) -> ClientOut:
    if body.password == MASK:
        raise _secret_required("password")
    data = body.model_dump(exclude={"url"})
    data["username"] = data["username"] or None
    row = models.DownloadClient(**data, url=_url(body.url))
    db.add(row)
    _commit_unique(db, "download client")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"download client '{row.name}' added",
        details={"entity": "download_client", "id": row.id, "fields": sorted(body.model_fields_set)},
    )
    return client_out(row)


@clients.post("/test", response_model=TestResultOut, summary="Test unsaved settings")
def test_client_settings(body: ClientTestIn, request: Request, _: Auth, db: Db) -> TestResultOut:
    url = _url(body.url)
    password = body.password
    if password == MASK:
        stored = db.get(models.DownloadClient, body.id) if body.id is not None else None
        if stored is None or not same_origin(stored.url, url):
            raise _secret_required("password")
        password = stored.password
    cfg = DownloadClientConfig(
        id=body.id or 0,
        name=body.name,
        kind=ClientKind(body.kind),
        url=url,
        username=body.username or None,
        password=password or None,
        timeout_s=body.timeout_s,
        verify_tls=body.verify_tls,
    )
    return _test_client(_integrations(request), cfg)


@clients.get("/{client_id}", response_model=ClientOut)
def get_client(client_id: int, _: Auth, db: Db) -> ClientOut:
    return client_out(_get_client(db, client_id))


@clients.patch("/{client_id}", response_model=ClientOut)
def patch_client(client_id: int, body: ClientPatch, p: Auth, db: Db) -> ClientOut:
    row = _get_client(db, client_id)
    changes = body.model_dump(exclude_unset=True)
    if "url" in changes and changes["url"] is not None:
        changes["url"] = _url(changes["url"])
        if row.password and not same_origin(row.url, changes["url"]) and not _real(changes.get("password")):
            raise _secret_required("password")
    if "password" in changes:
        pw = changes["password"]
        if pw is None or pw == MASK:
            changes.pop("password")
        elif pw == "":
            changes["password"] = None
    if changes.get("username") == "":
        changes["username"] = None
    if changes.get("url") and changes["url"] != row.url:
        client_lists.forget(row)
    nullable = {"username", "password"}
    for k, v in changes.items():
        if v is not None or k in nullable:
            setattr(row, k, v)
    _commit_unique(db, "download client")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"download client '{row.name}' updated",
        details={"entity": "download_client", "id": row.id, "fields": sorted(changes)},
    )
    return client_out(row)


@clients.post(
    "/{client_id}/accept-list",
    response_model=ClientOut,
    summary="Accept a much shorter torrent list as real",
)
def accept_client_list(client_id: int, body: ClientAcceptListIn, p: Auth, db: Db) -> ClientOut:
    """SPEC 4.6. 409 when the list is not held, cannot be accepted, or ``listed`` is not the count shown now."""
    row = _get_client(db, client_id)
    hold = row.list_hold
    if hold is None:
        raise conflict("the torrent list of this client is trusted; there is nothing to accept")
    if hold["reason"] == ClientListHoldReason.UNSTABLE.value:
        raise conflict("the list kept changing; it cannot be accepted, wait for the next scan")
    if hold["listed"] != body.listed:
        raise conflict(f"the client listed {hold['listed']:,} torrent(s) in the last scan, not {body.listed:,}; reload")
    row.list_accepted = {
        "listed": body.listed,
        "at": datetime.now(UTC).isoformat(),
        "actor": p.actor,
        "identity": hold.get("identity"),
    }
    audit(
        db,
        actor=p.actor,
        event="client_list_accepted",
        result="ok",
        client_id=row.id,
        client_name=row.name,
        message=f"{row.name}: {body.listed:,} torrent(s) accepted as the new count ({hold['missing']:,} missing)",
        details={k: hold[k] for k in ("reason", "known", "listed", "missing")},
        commit=False,
    )
    db.commit()
    return client_out(row)


@clients.delete("/{client_id}", status_code=204, summary="Also deletes its torrent snapshot and candidates")
def delete_client(client_id: int, p: Auth, db: Db) -> None:
    row = _get_client(db, client_id)
    name = row.name
    kept = retire_client_torrents(db, row)  # SPEC 6.4b: its last-seen torrents keep protecting shared data
    db.delete(row)
    db.commit()
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"download client '{name}' deleted"
        + (f"; {kept} last-seen torrent(s) kept {RETIRED_TORRENT_DAYS} days to protect shared data" if kept else ""),
        details={"entity": "download_client", "id": client_id, "fields": [], "retired_torrents": kept},
    )


@clients.post("/{client_id}/test", response_model=TestResultOut, summary="Test saved client")
def test_client(client_id: int, request: Request, _: Auth, db: Db) -> TestResultOut:
    from arrjanitor.services.configs import client_config

    return _test_client(_integrations(request), client_config(_get_client(db, client_id)))


# ======================================================================================= media servers
media_servers = APIRouter(prefix="/media-servers", tags=["media-servers"])


def _get_media_server(db: Session, server_id: int) -> models.MediaServer:
    row = db.get(models.MediaServer, server_id)
    if row is None:
        raise not_found("media server")
    return row


def _mappings(items: list[PathMappingIn]) -> list[dict[str, str]]:
    out = []
    for m in items:
        sp, ap = normalize_path(m.server_prefix), normalize_path(m.arr_prefix)
        if not sp or not ap or ".." in sp.split("/") or ".." in ap.split("/"):
            raise ApiError(
                422,
                ErrorCode.VALIDATION_ERROR,
                "request validation failed",
                [{"loc": ["body", "path_mappings"], "msg": "invalid path", "type": "value_error"}],
            )
        out.append({"server_prefix": sp, "arr_prefix": ap})
    return out


def _test_media(integ: Integrations, cfg: MediaServerConfig) -> TestResultOut:
    def make() -> Any:
        integ.check_target(cfg.url)
        return integ.media_server_factory()(cfg)

    return _run_test(make)


@media_servers.get("", response_model=list[MediaServerOut])
def list_media_servers(_: Auth, db: Db) -> list[MediaServerOut]:
    return [media_server_out(r) for r in db.scalars(select(models.MediaServer).order_by(models.MediaServer.name))]


@media_servers.post("", response_model=MediaServerOut, status_code=201)
def create_media_server(body: MediaServerIn, p: Auth, db: Db) -> MediaServerOut:
    if not _real(body.token):
        raise _secret_required("token")
    data = body.model_dump(exclude={"url", "path_mappings"}, mode="json")
    row = models.MediaServer(**data, url=_url(body.url), path_mappings=_mappings(body.path_mappings))
    db.add(row)
    _commit_unique(db, "media server")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"media server '{row.name}' added",
        details={"entity": "media_server", "id": row.id, "fields": sorted(body.model_fields_set)},
    )
    return media_server_out(row)


@media_servers.post("/test", response_model=TestResultOut, summary="Test unsaved settings")
def test_media_server_settings(body: MediaServerTestIn, request: Request, _: Auth, db: Db) -> TestResultOut:
    url = _url(body.url)
    token = body.token
    if not _real(token):
        stored = db.get(models.MediaServer, body.id) if body.id is not None else None
        if stored is None or not same_origin(stored.url, url):
            raise _secret_required("token")
        token = stored.token
    cfg = MediaServerConfig(
        id=body.id or 0,
        name=body.name,
        kind=MediaServerKind(body.kind),
        url=url,
        token=token,
        path_mappings=tuple(PathMapping(**m) for m in _mappings(body.path_mappings)),
        timeout_s=body.timeout_s,
        verify_tls=body.verify_tls,
    )
    return _test_media(_integrations(request), cfg)


@media_servers.get("/{server_id}", response_model=MediaServerOut)
def get_media_server(server_id: int, _: Auth, db: Db) -> MediaServerOut:
    return media_server_out(_get_media_server(db, server_id))


@media_servers.patch("/{server_id}", response_model=MediaServerOut)
def patch_media_server(server_id: int, body: MediaServerPatch, p: Auth, db: Db) -> MediaServerOut:
    row = _get_media_server(db, server_id)
    changes = body.model_dump(exclude_unset=True, mode="json")
    if changes.get("url") is not None:
        changes["url"] = _url(changes["url"])
        if not same_origin(row.url, changes["url"]) and not _real(changes.get("token")):
            raise _secret_required("token")
    if not _real(changes.get("token")):
        changes.pop("token", None)
    if changes.get("path_mappings") is not None:
        changes["path_mappings"] = _mappings(body.path_mappings or [])
    for k, v in changes.items():
        if v is not None:
            setattr(row, k, v)
    _commit_unique(db, "media server")
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"media server '{row.name}' updated",
        details={"entity": "media_server", "id": row.id, "fields": sorted(changes)},
    )
    return media_server_out(row)


@media_servers.delete("/{server_id}", status_code=204)
def delete_media_server(server_id: int, p: Auth, db: Db) -> None:
    row = _get_media_server(db, server_id)
    name = row.name
    db.delete(row)
    db.commit()
    audit(
        db,
        actor=p.actor,
        event="config_changed",
        result="ok",
        message=f"media server '{name}' deleted",
        details={"entity": "media_server", "id": server_id, "fields": []},
    )


@media_servers.post("/{server_id}/test", response_model=TestResultOut, summary="Test saved media server")
def test_media_server(server_id: int, request: Request, _: Auth, db: Db) -> TestResultOut:
    from arrjanitor.services.configs import media_server_config

    return _test_media(_integrations(request), media_server_config(_get_media_server(db, server_id)))
