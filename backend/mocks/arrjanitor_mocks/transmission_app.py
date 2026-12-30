"""Transmission RPC mock (legacy JSON dialect, rpc-version from the world; labels need >= 16).

Order of checks follows rpc-server.cc: basic auth (401) before the CSRF session id (409).
"""

from __future__ import annotations

import base64
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .clients_common import epoch, faulty_files, faulty_rows, host_of, tracker_result
from .hub import MockHub, generic_fault_response, install_control, late_response, strip_url_base
from .world import ClientState, Torrent

SESSION_HEADER = "X-Transmission-Session-Id"
STATUS = {
    "paused": 0,
    "checking": 2,
    "queued": 3,
    "downloading": 4,
    "seeding": 6,
    "moving": 6,
}  # Transmission has no "moving"


def _tracker_stats(t: Torrent, i: int, url: str) -> dict[str, Any]:
    kind, text = tracker_result(t, i)
    announced = kind != "none"
    return {
        "announce": url,
        "announceState": 3 if kind == "sent" else 1,  # 0 inactive, 1 waiting, 2 queued, 3 active
        "hasAnnounced": announced,
        "host": host_of(url),
        "id": i,
        "isBackup": False,
        "lastAnnounceResult": text if kind == "error" else ("Success" if announced else ""),
        "lastAnnounceSucceeded": announced and kind != "error",
        "lastAnnounceTimedOut": False,
        "seederCount": t.seeders,
        "tier": i,
    }


def tr_fields(t: Torrent, tid: int, rpc_version: int) -> dict[str, Any]:
    done = t.progress >= 1.0
    status = STATUS[t.state]
    if t.state == "seeding" and not done:
        status = 4
    out: dict[str, Any] = {
        "id": tid,
        "hashString": t.hash,
        "name": t.name,
        "downloadDir": t.save_path,
        "totalSize": t.size,
        "sizeWhenDone": t.wanted,
        "status": status,
        "percentDone": t.progress,
        "leftUntilDone": int(round(t.size * (1 - t.progress))),
        "doneDate": epoch(t.completed_at) if done else 0,
        "addedDate": epoch(t.added_at),
        "secondsSeeding": t.seeding_time_s,
        "uploadRatio": t.ratio if t.ratio is not None else -1,
        "uploadedEver": t.uploaded,
        "isFinished": False,
        "error": 3 if t.error else 0,
        "errorString": "No data found!" if t.error else "",
        "trackers": [
            {
                "announce": u,
                "id": i,
                "scrape": u.replace("/announce", "/scrape"),
                "sitename": host_of(u).split(".")[-2] if host_of(u).count(".") else host_of(u),
                "tier": i,
            }
            for i, u in enumerate(t.trackers)
        ],
        "trackerStats": [_tracker_stats(t, i, u) for i, u in enumerate(t.trackers)],
        "files": faulty_files(
            t,
            [
                {"name": f.path, "length": f.size, "bytesCompleted": int(f.size * t.progress)}
                for f in (t.files if t.has_metadata else [])
            ],
            "name",
            "length",
        ),
    }
    if rpc_version >= 16:
        out["labels"] = list(t.tags)
    return out


def create_transmission_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    install_control(app, hub, name)
    session_id = {"value": "mock-session-0001"}

    @app.post("/__mock__/rotate_session_id")
    def rotate() -> JSONResponse:
        n = int(session_id["value"].rsplit("-", 1)[1]) + 1
        session_id["value"] = f"mock-session-{n:04d}"
        return JSONResponse({"ok": True})

    @app.api_route("/{full_path:path}", methods=["GET", "POST"])
    async def handle(full_path: str, request: Request) -> Response:
        path = strip_url_base("/" + full_path, url_base)
        raw = await request.body()
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        method = body.get("method") if isinstance(body, dict) else None
        entry: dict[str, Any] = {"method": request.method, "path": "/" + full_path, "rpc": method}
        if method == "torrent-get" and isinstance(body.get("arguments"), dict):
            a = body["arguments"]
            entry["fields"] = list(a.get("fields") or [])
            entry["ids"] = None if a.get("ids") is None else len(a["ids"]) if isinstance(a["ids"], list) else 1
        hub.log_request(name, entry)
        if path is None or path.rstrip("/") != "/transmission/rpc":
            return HTMLResponse("<h1>404: Not Found</h1>", status_code=404)
        fault = hub.take_fault(name, str(method)) or hub.take_fault(name, path)
        if fault is not None and fault.mode != "auth":
            import anyio

            if fault.mode in ("timeout", "slow"):
                await anyio.to_thread.run_sync(hub.sleep, fault.delay_s)
                if fault.mode == "timeout":
                    return late_response()
            else:
                resp = generic_fault_response(hub, fault)
                if resp is not None:
                    return resp
        with hub.lock:
            c = hub.world.clients[name]
            if (fault is not None and fault.mode == "auth") or not _auth_ok(request, c):
                return HTMLResponse(
                    "<h1>401: Unauthorized</h1>Unauthorized User",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Transmission"'},
                )
            if request.headers.get(SESSION_HEADER) != session_id["value"]:
                return HTMLResponse(
                    "<h1>409: Conflict</h1><p>Your request had an invalid session-id header.</p>",
                    status_code=409,
                    headers={SESSION_HEADER: session_id["value"]},
                )
            if c.rpc_dialect == "jsonrpc2_only" and not (isinstance(body, dict) and body.get("jsonrpc") == "2.0"):
                # assumed behaviour of a JSON-RPC 2.0-only build (not observed on a real 4.1)
                return JSONResponse(
                    {"jsonrpc": "2.0", "error": {"code": -32600, "message": "Invalid Request"}, "id": None}
                )
            if not isinstance(body, dict) or not isinstance(method, str):
                return JSONResponse({"arguments": {}, "result": "couldn't parse JSON"})
            args = body.get("arguments") or {}
            try:
                result_args = dispatch(hub, name, c, method, args)
                payload: dict[str, Any] = {"arguments": result_args, "result": "success"}
            except ValueError as exc:
                payload = {"arguments": {}, "result": str(exc)}
            if "tag" in body:
                payload["tag"] = body["tag"]
            return JSONResponse(payload)

    return app


def _auth_ok(request: Request, c: ClientState) -> bool:
    if c.username is None and not c.password:
        return True
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return False
    try:
        user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
    except ValueError:
        return False
    return user == (c.username or "") and pw == c.password


def _select(c: ClientState, ids: Any) -> list[tuple[int, Torrent]]:
    indexed = list(enumerate(c.torrents, start=1))
    if ids is None:
        return indexed
    if isinstance(ids, int | str):
        ids = [ids]
    out = []
    for i, t in indexed:
        if i in ids or t.hash in [str(x).lower() for x in ids if isinstance(x, str)]:
            out.append((i, t))
    return out


def dispatch(hub: MockHub, name: str, c: ClientState, method: str, args: dict[str, Any]) -> dict[str, Any]:
    if method == "session-get":
        full = {
            "version": c.version,
            "rpc-version": c.rpc_version,
            "rpc-version-minimum": 14,
            "download-dir": "/downloads/complete",
            "rpc-version-semver": "5.3.0",
        }
        fields = args.get("fields")
        return {k: v for k, v in full.items() if not fields or k in fields}
    if method == "torrent-get":
        fields = args.get("fields")
        if not fields:
            raise ValueError("no fields specified")
        rows = []
        ids = args.get("ids")
        chosen = list(enumerate(c.listing(), start=1)) if ids is None else _select(c, ids)
        for tid, t in chosen:
            full = tr_fields(t, tid, c.rpc_version)
            rows.append({k: full[k] for k in fields if k in full})
        return {"torrents": faulty_rows(c, rows, "hashString", "downloadDir") if ids is None else rows}
    if method == "torrent-remove":
        hub.record_call(
            name, method, {"ids": args.get("ids"), "delete-local-data": bool(args.get("delete-local-data"))}
        )
        delete_data = bool(args.get("delete-local-data"))
        for h in [t.hash for _, t in _select(c, args.get("ids"))]:
            c.remove(h, delete_data=delete_data)
        return {}
    if method == "torrent-stop":
        hub.record_call(name, method, {"ids": args.get("ids")})
        for _, t in _select(c, args.get("ids")):
            t.state = "paused"
        return {}
    if method == "torrent-set":
        hub.record_call(name, method, dict(args))
        labels = args.get("labels")
        if labels is not None and c.rpc_version >= 16:
            if any("," in str(x) for x in labels):
                raise ValueError("labels cannot contain comma (,) character")
            for _, t in _select(c, args.get("ids")):
                t.tags = [str(x) for x in labels]
        return {}
    raise ValueError("method name not recognized")
