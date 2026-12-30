"""Deluge 2.x Web UI JSON-RPC mock (POST /json, ``_session_id`` cookie).

Behaviour modelled on deluge/ui/web/json_api.py (2.x): errors are HTTP 200 with
``{"result": null, "error": {"message", "code"}, "id"}``; code 1 = "Not authenticated", 2 = "Unknown method";
remote methods (core.*, daemon.*, label.*) are unknown until web.connect. Error code 3 / message text for
exceptions raised by the daemon (e.g. removing an unknown torrent) is an assumption.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .clients_common import DELUGE_LABEL_RE, epoch, faulty_files, faulty_rows, host_of, new_session
from .hub import MockHub, generic_fault_response, install_control, late_response, strip_url_base
from .world import ClientState, DaemonHost, Torrent

HOST_ID = "c4f1d2e3b4a5968778695a4b3c2d1e0f"  # the default world's only Connection Manager entry
STATE_NAMES = {
    "seeding": "Seeding",
    "downloading": "Downloading",
    "paused": "Paused",
    "queued": "Queued",
    "checking": "Checking",
    "moving": "Moving",
    "error": "Error",
}


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


HEAVY_STATUS_KEYS = {"files", "peers", "file_progress", "file_priorities"}


def torrent_status(t: Torrent, keys: list[str], label_plugin: bool) -> dict[str, Any]:
    state = "Error" if t.error else STATE_NAMES[t.state]
    if t.state == "seeding" and t.progress < 1:
        state = "Downloading"
    offset = 0
    files = []
    for i, f in enumerate(t.files):
        files.append({"index": i, "path": f.path, "size": f.size, "offset": offset})
        offset += f.size
    full: dict[str, Any] = {
        "hash": t.hash,
        "name": t.name,
        "save_path": t.save_path,
        "download_location": t.save_path,
        "total_wanted": t.wanted,
        "total_size": t.size,
        "total_done": int(t.size * t.progress),
        "state": state,
        "progress": round(t.progress * 100.0, 4),
        "is_finished": t.progress >= 1.0,
        "is_seed": t.progress >= 1.0,
        "time_added": epoch(t.added_at),  # int in real Deluge 2 responses
        "completed_time": epoch(t.completed_at) if t.progress >= 1.0 else 0,
        "seeding_time": t.seeding_time_s,
        "active_time": t.seeding_time_s + 600,
        "ratio": t.ratio if t.ratio is not None else -1.0,
        "total_uploaded": t.uploaded,
        "trackers": [
            {
                "url": u,
                "tier": i,
                "fail_limit": 0,
                "verified": False,
                "message": "",
                "source": 1,
                "trackerid": "",
                "send_stats": True,
                "fails": 0,
                "updating": False,
                "start_sent": True,
                "complete_sent": True,
            }
            for i, u in enumerate(t.trackers)
        ],
        "tracker_host": host_of(t.trackers[0]) if t.trackers else "",
        "tracker_status": t.tracker_status,
        "paused": t.state == "paused",
        "total_seeds": t.seeders,
        "files": faulty_files(t, files, "path", "size") if t.has_metadata else [],
        "num_files": len(t.files) if t.has_metadata else 0,
        "move_completed_path": t.save_path,
        "message": "OK",
    }
    if label_plugin:
        full["label"] = t.label or ""
    return {k: full[k] for k in keys if k in full} if keys else full


def create_deluge_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    install_control(app, hub, name)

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
        if method == "core.get_torrents_status" and isinstance(body.get("params"), list):
            p = body["params"]
            flt = p[0] if p and isinstance(p[0], dict) else {}
            ids = flt.get("id")
            entry["keys"] = list(p[1]) if len(p) > 1 and isinstance(p[1], list) else []
            entry["ids"] = None if ids is None else (1 if isinstance(ids, str) else len(ids))
        hub.log_request(name, entry)
        if path is None or path not in ("/json", "/json/"):
            return Response("<html>Deluge WebUI</html>", media_type="text/html", status_code=404)
        if request.method != "POST":
            return Response("Method not allowed", status_code=405)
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
        if not isinstance(body, dict) or "method" not in body or "id" not in body:
            return JSONResponse(
                {"result": None, "error": {"message": "JSONException: invalid request", "code": 5}, "id": None}
            )
        rid = body.get("id")
        params = body.get("params") or []
        sid = request.cookies.get("_session_id")
        new_cookies: list[str] = []
        with hub.lock:
            c = hub.world.clients[name]
            try:
                result = dispatch(
                    hub,
                    name,
                    c,
                    str(method),
                    list(params),
                    sid,
                    new_cookies,
                    auth_fault=fault is not None and fault.mode == "auth",
                )
                payload = {"result": result, "error": None, "id": rid}
            except RpcError as exc:
                payload = {"result": None, "error": {"message": exc.message, "code": exc.code}, "id": rid}
        response = JSONResponse(payload)
        for value in new_cookies:
            response.set_cookie("_session_id", value, path="/")
        return response

    return app


def _host(c: ClientState, params: list[Any]) -> DaemonHost | None:
    return next((x for x in c.hosts if params and x.id == params[0]), None)


def _current_host(c: ClientState) -> DaemonHost | None:
    if not c.daemon_connected or not c.hosts:
        return None
    return next((x for x in c.hosts if x.id == c.connected_host), c.hosts[0])


def dispatch(
    hub: MockHub,
    name: str,
    c: ClientState,
    method: str,
    params: list[Any],
    sid: str | None,
    new_cookies: list[str],
    *,
    auth_fault: bool,
) -> Any:
    sessions = hub.sessions.setdefault(name, set())
    if method == "auth.login":
        if not auth_fault and params and params[0] == c.password:
            new = new_session()
            sessions.add(new)
            new_cookies.append(new)
            return True
        return False
    if method == "auth.check_session":
        return sid in sessions and not auth_fault
    if auth_fault or sid not in sessions:
        raise RpcError(1, "Not authenticated")
    if method == "auth.delete_session":
        sessions.discard(sid or "")
        return True
    if method == "web.connected":
        return c.daemon_connected
    if method == "web.get_hosts":
        return [[x.id, x.host, x.port, "localclient"] for x in c.hosts]
    if method == "web.get_host_status":
        host = _host(c, params)
        if host is None or not host.online:
            return [params[0] if params else "", "Offline", ""]
        return [host.id, "Connected" if host is _current_host(c) else "Online", c.version]
    if method == "web.connect":
        host = _host(c, params)
        if host is None or not host.online:
            return None  # the real Web UI logs the failure and answers null
        c.daemon_connected, c.connected_host = True, host.id
        return ["core.get_torrents_status", "core.remove_torrent", "daemon.get_version"]
    if method == "web.disconnect":
        c.daemon_connected = False
        return True
    if not c.daemon_connected:
        raise RpcError(2, "Unknown method")
    label_plugin = "Label" in c.plugins
    if method == "daemon.get_version":
        return c.version
    if method == "core.get_enabled_plugins":
        return list(c.plugins)
    if method == "core.get_torrents_status":
        flt = params[0] if params and isinstance(params[0], dict) else {}
        keys = params[1] if len(params) > 1 and isinstance(params[1], list) else []
        out = {}
        full_listing = not flt
        for t in c.listing() if full_listing else c.torrents:
            ids = flt.get("id")
            if ids is not None and t.hash not in ([ids] if isinstance(ids, str) else ids):
                continue
            if "label" in flt and (t.label or "") != flt["label"]:
                continue
            out[t.hash] = torrent_status(t, keys, label_plugin)
        heavy = HEAVY_STATUS_KEYS.intersection(keys) if keys else HEAVY_STATUS_KEYS
        if c.max_heavy_torrents is not None and heavy and len(out) > c.max_heavy_torrents:
            # what an overloaded daemon looks like through the web UI: the call fails after a long wait
            raise RpcError(3, "Exception: Timed out waiting for the daemon")
        if full_listing and out and c.list_fault is not None:
            last = next(reversed(out))
            row = out.pop(last)
            out["" if c.list_fault == "missing_hash" else last] = faulty_rows(c, [row], None, "save_path")[0]
        return out
    if method == "core.get_torrent_status":
        t = c.torrent(str(params[0])) if params else None
        keys = params[1] if len(params) > 1 and isinstance(params[1], list) else []
        return torrent_status(t, keys, label_plugin) if t else {}
    if method == "core.remove_torrent":
        h, remove_data = str(params[0]), bool(params[1]) if len(params) > 1 else False
        hub.record_call(name, method, [h, remove_data])
        if c.remove(h, delete_data=remove_data) is None:
            raise RpcError(3, f"InvalidTorrentError: torrent_id {h} not in session")
        return True
    if method in ("core.pause_torrent", "core.pause_torrents"):
        ids = params[0] if params else []
        ids = [ids] if isinstance(ids, str) else list(ids)
        hub.record_call(name, method, [params[0] if params else None])
        for h in ids:
            t = c.torrent(str(h))
            if t is None:
                raise RpcError(3, f"InvalidTorrentError: torrent_id {h} not in session")
            t.state = "paused"
        return None
    if method.startswith("label."):
        if not label_plugin:
            raise RpcError(2, "Unknown method")
        if method == "label.get_labels":
            return sorted(c.labels)
        if method == "label.add":
            label = str(params[0]) if params else ""
            hub.record_call(name, method, [label])
            if not DELUGE_LABEL_RE.match(label):
                raise RpcError(3, "Exception: Invalid label, valid characters:[a-z0-9_-]")
            if label in c.labels:
                raise RpcError(3, "Exception: Label already exists")
            c.labels.append(label)
            return None
        if method == "label.set_torrent":
            h, label = str(params[0]), str(params[1]) if len(params) > 1 else ""
            hub.record_call(name, method, [h, label])
            if label and label not in c.labels:
                raise RpcError(3, "Exception: Unknown Label")
            t = c.torrent(h)
            if t is None:
                raise RpcError(3, "Exception: Unknown Torrent")
            t.label = label or None
            return None
    raise RpcError(2, "Unknown method")
