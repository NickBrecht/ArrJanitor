"""Prowlarr v3 mock (API v1, read-only): system/status, indexer, indexerstatus, search, history.

Modelled on Prowlarr's source (SearchController, ReleaseSearchService, HttpIndexerBase, HistoryService): a search that
failed looks like one without results, history records tell some failures apart, ``limit`` does not cut the list. Every
place where the real one returns secrets holds PLANTED ones: tests check that none of them leaves the client.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .hub import MockHub, generic_fault_response, install_control, strip_url_base
from .world import ProwlarrIndexer, ProwlarrRecord, ProwlarrRelease, ProwlarrServer

PLANTED = ("PLANTEDcookie0123", "PLANTEDpasskey0123", "PLANTEDlink0123", "PLANTEDguid0123")


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^\w]+", text.casefold()) if w}


def indexer_json(i: ProwlarrIndexer) -> dict[str, Any]:
    return {
        "id": i.id,
        "name": i.name,
        "enable": i.enabled,
        "protocol": "torrent",
        "privacy": i.privacy,
        "supportsSearch": True,
        "supportsRss": True,
        "supportsPagination": False,
        "indexerUrls": [i.base_url],
        "legacyUrls": [],
        "fields": [
            {"order": 0, "name": "definitionFile", "value": "mock"},
            {"order": 1, "name": "baseUrl", "value": i.base_url},
            {"order": 2, "name": "baseSettings.queryLimit", "value": i.query_limit},
            {"order": 3, "name": "baseSettings.limitsUnit", "value": 0},
            {"order": 4, "name": "cookie", "value": PLANTED[0]},
            {"order": 5, "name": "freeleech", "value": i.only_freeleech},
        ],
    }


def release_json(i: ProwlarrIndexer, r: ProwlarrRelease, api_key: str) -> dict[str, Any]:
    link = hashlib.sha1(r.info_hash.encode(), usedforsecurity=False).hexdigest()[:8]
    out: dict[str, Any] = {
        "guid": f"{i.base_url}torrents/{link}?passkey={PLANTED[3]}",
        "age": 10,
        "size": r.size,
        "grabs": 3,
        "indexerId": i.id,
        "indexer": i.name,
        "title": r.title,
        "sortTitle": r.title.lower(),
        "imdbId": 0,
        "tmdbId": 0,
        "tvdbId": 0,
        "tvMazeId": 0,
        "publishDate": "2026-11-01T00:00:00Z",
        "downloadUrl": f"http://127.0.0.1/{i.id}/download?apikey={api_key}&link={PLANTED[2]}&file={r.title}",
        "infoUrl": f"{i.base_url}torrents/{link}?key={PLANTED[1]}",
        "indexerFlags": ["freeleech"] if r.freeleech else [],
        "categories": [{"id": 5000, "name": "TV", "subCategories": []}],
        "seeders": r.seeders,
        "leechers": 0,
        "protocol": "torrent",
        "fileName": f"{r.title}.torrent",
    }
    if i.gives_hashes:
        out["infoHash"] = r.info_hash.upper()
    return out


def search(hub: MockHub, p: ProwlarrServer, i: ProwlarrIndexer, query: str) -> list[ProwlarrRelease]:
    if i.query_limit is not None and i.queries >= i.query_limit:
        return []
    i.queries += 1

    def record(results: int, *, ok: bool) -> None:
        rid = max((r.id for r in p.history), default=100) + 1
        p.history.append(
            ProwlarrRecord(id=rid, indexer_id=i.id, date=datetime.now(UTC), query=query, results=results, successful=ok)
        )

    if i.failure is not None:
        if i.failure != "silent":
            record(0, ok=i.failure == "unreadable")
        if i.failure != "http_error":
            i.blocked = True
        return []

    def found(title: str) -> bool:
        have = _words(title)
        return all(w in have or (not i.whole_words and any(h.startswith(w) for h in have)) for w in _words(query))

    hits = [r for r in i.releases if found(r.title) and not r.unsearchable]
    if i.only_freeleech:
        hits = [r for r in hits if r.freeleech]
    if i.page_size is not None:
        hits = hits[: i.page_size]
    record(len(hits), ok=True)
    return hits


def create_prowlarr_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    install_control(app, hub, name)

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    def handle(full_path: str, request: Request) -> Response:
        path = strip_url_base("/" + full_path, url_base)
        q = request.query_params
        hub.log_request(name, {"method": request.method, "path": "/" + full_path, "query": dict(q)})
        if path is None:
            return Response(status_code=404)
        fault = hub.take_fault(name, path)
        if fault is not None and fault.mode != "auth":
            resp = generic_fault_response(hub, fault)
            if resp is not None:
                return resp
        if not path.startswith("/api/"):
            return HTMLResponse("<html>Prowlarr</html>")
        p = hub.world.prowlarr
        assert p is not None
        # the real one also accepts ?apikey=; the mock does not, so that a client sending it there fails
        if request.headers.get("x-api-key") != p.api_key or (fault is not None and fault.mode == "auth"):
            return Response(status_code=401)
        if request.method != "GET":
            return JSONResponse({"message": "read-only mock"}, status_code=405)
        with hub.lock:
            return route(hub, p, path, q)

    return app


def route(hub: MockHub, p: ProwlarrServer, path: str, q: Any) -> Response:
    if path == "/api/v1/system/status":
        return JSONResponse({"appName": "Prowlarr", "instanceName": "Prowlarr", "version": p.version})
    if path == "/api/v1/indexer":
        return JSONResponse([indexer_json(i) for i in p.indexers])
    if path == "/api/v1/indexerstatus":
        till = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return JSONResponse([{"id": i.id, "indexerId": i.id, "disabledTill": till} for i in p.indexers if i.blocked])
    if path == "/api/v1/search":
        ids = [int(x) for x in q.getlist("indexerIds")]
        usable = [i for i in p.indexers if i.id in ids and i.enabled and not i.blocked]
        if not usable:
            message = "Search failed due to all selected indexers being unavailable"
            return JSONResponse({"message": message}, status_code=400)
        query = (q.get("query") or "").strip()
        return JSONResponse([release_json(i, r, p.api_key) for i in usable for r in search(hub, p, i, query)])
    if path == "/api/v1/history":
        ids = [int(x) for x in q.getlist("indexerIds")]
        rows = sorted((r for r in p.history if not ids or r.indexer_id in ids), key=lambda r: -r.id)
        size = int(q.get("pageSize") or 10)
        return JSONResponse(
            {
                "page": 1,
                "pageSize": size,
                "sortKey": "date",
                "sortDirection": "descending",
                "totalRecords": len(rows),
                "records": [record_json(r) for r in rows[:size]],
            }
        )
    return JSONResponse({"message": "NotFound"}, status_code=404)


def record_json(r: ProwlarrRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "indexerId": r.indexer_id,
        "date": r.date.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "successful": r.successful,
        "eventType": "indexerQuery",
        "data": {
            "limit": "100",
            "elapsedTime": "400",
            "query": r.query,
            "queryType": "search",
            "categories": "",
            "source": "Prowlarr",
            "host": "127.0.0.1",
            "queryResults": str(r.results),
            "url": f"https://site.example/api?apikey={PLANTED[1]}&q={r.query}",
            "cached": "0",
        },
    }
