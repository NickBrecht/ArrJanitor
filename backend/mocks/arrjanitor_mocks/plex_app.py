"""Plex Media Server mock (read-only library listing). Shapes from sanitized real Plex 1.43.5 responses.

Auth: ``X-Plex-Token`` header only; a ``?X-Plex-Token=`` query parameter is rejected with 401 (by design, so a
client that sends the token in the URL fails tests; real Plex would accept it). ``/identity`` answers without a
token, like real Plex. Without ``Accept: application/json`` the mock answers XML, like real Plex.
Paging: ``X-Plex-Container-Start`` / ``X-Plex-Container-Size`` as headers or query parameters; ``totalSize`` is
only included when paging was requested (real Plex behaves the same as far as we know).
"""

from __future__ import annotations

from datetime import UTC
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .hub import MockHub, generic_fault_response, install_control, strip_url_base
from .world import PlexItem, PlexSection, PlexServer


def _epoch(dt: Any) -> int:
    return int(dt.astimezone(UTC).timestamp())


def directory_json(s: PlexSection) -> dict[str, Any]:
    agent, scanner = {
        "movie": ("tv.plex.agents.movie", "Plex Movie"),
        "show": ("tv.plex.agents.series", "Plex TV Series"),
        "artist": ("tv.plex.agents.music", "Plex Music"),
        "photo": ("com.plexapp.agents.none", "Plex Photo Scanner"),
    }[s.type]
    return {
        "allowSync": True,
        "filters": True,
        "refreshing": False,
        "key": s.key,
        "type": s.type,
        "title": s.title,
        "agent": agent,
        "scanner": scanner,
        "language": "en-US",
        "uuid": s.uuid,
        "updatedAt": 1798000000,
        "createdAt": 1537000000,
        "scannedAt": 1798000000,
        "content": True,
        "directory": True,
        "contentChangedAt": 21000000,
        "hidden": 0,
        "Location": [{"id": i + 10, "path": p} for i, p in enumerate(s.locations)],
    }


def metadata_json(item: PlexItem, section: PlexSection) -> dict[str, Any]:
    media = []
    for mi, parts in enumerate(item.media):
        media.append(
            {
                "id": item.rating_key * 10 + mi,
                "duration": 2700000,
                "bitrate": 8000,
                "width": 1920,
                "height": 1080,
                "aspectRatio": 1.78,
                "audioChannels": 6,
                "audioCodec": "eac3",
                "videoCodec": "h264",
                "videoResolution": "1080",
                "container": "mkv",
                "videoFrameRate": "24p",
                "videoProfile": "high",
                "hasVoiceActivity": False,
                "Part": [
                    {
                        "id": item.rating_key * 100 + mi * 10 + pi,
                        "key": f"/library/parts/{item.rating_key}{pi}/1/file.mkv",
                        "duration": 2700000,
                        "file": p.file,
                        "size": p.size,
                        "container": "mkv",
                        "indexes": "sd",
                        "videoProfile": "high",
                    }
                    for pi, p in enumerate(parts)
                ],
            }
        )
    out: dict[str, Any] = {
        "ratingKey": str(item.rating_key),
        "key": f"/library/metadata/{item.rating_key}",
        "guid": f"plex://{item.type}/{item.rating_key:024x}",
        "type": item.type,
        "title": item.title,
    }
    if item.type == "episode":
        show_key = item.rating_key + 1_000_000
        out.update(
            {
                "parentRatingKey": str(show_key + 1),
                "grandparentRatingKey": str(show_key),
                "grandparentTitle": item.grandparent_title,
                "parentTitle": f"Season {item.parent_index}",
                "grandparentKey": f"/library/metadata/{show_key}",
                "parentKey": f"/library/metadata/{show_key + 1}",
                "index": item.index,
                "parentIndex": item.parent_index,
            }
        )
    else:
        out.update({"titleSort": item.title, "studio": "Mock Studio"})
    if item.year:
        out["year"] = item.year
    out.update(
        {
            "summary": "",
            "duration": 2700000,
            "addedAt": _epoch(item.added_at),
            "updatedAt": _epoch(item.added_at),
            "Media": media,
        }
    )
    return out


def _xml(tag: str = "MediaContainer") -> Response:
    return Response(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<{tag} size="0"></{tag}>\n', media_type="text/xml;charset=utf-8"
    )


def _int(v: str | None) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except ValueError:
        return None


def create_plex_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    install_control(app, hub, name)

    def server() -> PlexServer:
        for p in hub.world.plex:
            if p.name == name:
                return p
        raise KeyError(name)

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    def handle(full_path: str, request: Request) -> Response:
        path = strip_url_base("/" + full_path, url_base)
        q = request.query_params
        hub.log_request(
            name,
            {
                "method": request.method,
                "path": "/" + full_path,
                "query": {k: ("***" if k.lower() == "x-plex-token" else v) for k, v in q.multi_items()},
                "token_header": "x-plex-token" in request.headers,
                "token_in_query": any(k.lower() == "x-plex-token" for k in q),
                "accept": request.headers.get("accept", ""),
            },
        )
        if path is None:
            return Response(status_code=404)
        fault = hub.take_fault(name, path)
        unauthorized = HTMLResponse(
            "<html><head><title>Unauthorized</title></head><body><h1>401 Unauthorized</h1></body></html>",
            status_code=401,
        )
        if fault is not None and fault.mode == "auth":
            return unauthorized
        if fault is not None:
            resp = generic_fault_response(hub, fault)
            if resp is not None:
                return resp
        with hub.lock:
            srv = server()
            if any(k.lower() == "x-plex-token" for k in q):
                return unauthorized  # see module docstring
            wants_json = "json" in request.headers.get("accept", "").lower()
            if path == "/identity":
                body = {
                    "MediaContainer": {
                        "size": 0,
                        "apiVersion": "1.2.3",
                        "claimed": True,
                        "machineIdentifier": srv.machine_identifier,
                        "version": srv.version,
                    }
                }
                return JSONResponse(body) if wants_json else _xml()
            if request.headers.get("x-plex-token") != srv.token:
                return unauthorized
            if request.method != "GET":
                return Response(status_code=405)
            if not wants_json:
                return _xml()
            if path == "/library/sections":
                return JSONResponse(
                    {
                        "MediaContainer": {
                            "size": len(srv.sections),
                            "allowSync": False,
                            "title1": "Plex Library",
                            "Directory": [directory_json(s) for s in srv.sections],
                        }
                    }
                )
            parts = path.strip("/").split("/")
            if len(parts) == 4 and parts[:2] == ["library", "sections"] and parts[3] == "all":
                sec = next((s for s in srv.sections if s.key == parts[2]), None)
                if sec is None:
                    return Response(status_code=404)
                return JSONResponse(section_all(sec, request))
            return Response(status_code=404)

    return app


def section_all(sec: PlexSection, request: Request) -> dict[str, Any]:
    q = request.query_params
    h = request.headers
    wanted = _int(q.get("type"))
    if sec.type == "movie":
        items = [i for i in sec.items if i.type == "movie"] if wanted in (None, 1) else []
        listed: list[dict[str, Any]] = [
            metadata_json(i, sec) for i in sorted(items, key=lambda i: (i.title, i.rating_key))
        ]
    elif sec.type == "show":
        eps = sorted(
            (i for i in sec.items if i.type == "episode"),
            key=lambda i: (i.grandparent_title or "", i.parent_index or 0, i.index or 0, i.rating_key),
        )
        if wanted == 4:
            listed = [metadata_json(i, sec) for i in eps]
        elif wanted in (None, 2):  # shows: no Media/Part at this level
            shows = sorted({i.grandparent_title or "" for i in eps})
            listed = [{"ratingKey": str(2_000_000 + n), "type": "show", "title": t} for n, t in enumerate(shows)]
        else:
            listed = []
    else:
        listed = []
    start = (
        _int(h.get("x-plex-container-start"))
        if "x-plex-container-start" in h
        else _int(q.get("X-Plex-Container-Start"))
    )
    size = (
        _int(h.get("x-plex-container-size")) if "x-plex-container-size" in h else _int(q.get("X-Plex-Container-Size"))
    )
    paged = start is not None or size is not None
    total = len(listed)
    if paged:
        start = max(0, start or 0)
        size = total if size is None else max(0, size)
        page = listed[start : start + size]
    else:
        start, page = 0, listed
    mc: dict[str, Any] = {"size": len(page)}
    if paged:
        mc["totalSize"] = total
    mc.update(
        {
            "offset": start,
            "allowSync": True,
            "identifier": "com.plexapp.plugins.library",
            "librarySectionID": int(sec.key),
            "librarySectionTitle": sec.title,
            "librarySectionUUID": sec.uuid,
            "title1": sec.title,
            "title2": "All",
            "viewGroup": "movie" if sec.type == "movie" else "show",
            "viewMode": 65592,
        }
    )
    if page:  # real Plex omits Metadata for an empty page
        mc["Metadata"] = page
    return {"MediaContainer": mc}
