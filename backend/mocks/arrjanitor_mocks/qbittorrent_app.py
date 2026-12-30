"""qBittorrent WebUI API v2 mock (4.x / 5.x behaviour selected by ``webapi_version``)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from .clients_common import content_root, epoch, faulty_files, faulty_rows, new_session, tracker_result
from .hub import MockHub, generic_fault_response, install_control, late_response, strip_url_base
from .world import ClientState, Torrent

MAX_FAILED_LOGINS = 5
POST_ONLY = {
    "/api/v2/auth/login",
    "/api/v2/torrents/delete",
    "/api/v2/torrents/stop",
    "/api/v2/torrents/pause",
    "/api/v2/torrents/addTags",
    "/api/v2/torrents/start",
    "/api/v2/torrents/resume",
}


def _version(c: ClientState) -> list[int]:
    return [int(p) for p in c.webapi_version.split(".") if p.isdigit()]


def _v5(c: ClientState) -> bool:
    return _version(c) >= [2, 11]


def qbit_state(t: Torrent, v5: bool) -> str:
    done = t.progress >= 1.0
    if t.error:
        return "error"
    if t.state == "moving":
        return "moving"
    if t.state == "paused":
        return ("stoppedUP" if done else "stoppedDL") if v5 else ("pausedUP" if done else "pausedDL")
    if t.state == "queued":
        return "queuedUP" if done else "queuedDL"
    if t.state == "checking":
        return "checkingUP" if done else "checkingDL"
    if not t.has_metadata:
        return "metaDL"
    if t.state == "downloading" or not done:
        return "downloading"
    return "stalledUP"


def info_json(t: Torrent, v5: bool) -> dict[str, Any]:
    done = t.progress >= 1.0
    content = content_root(t)
    trackers = "&".join(f"tr={u}" for u in t.trackers)
    return {
        "added_on": epoch(t.added_at),
        "amount_left": int(t.size * (1 - t.progress)),
        "auto_tmm": False,
        "availability": -1,
        "category": t.label or "",
        "completed": int(t.size * t.progress),
        "completion_on": epoch(t.completed_at) if done and t.completed_at else -1,
        "content_path": content if t.has_metadata else "",
        "dl_limit": -1,
        "dlspeed": 0,
        "download_path": "",
        "downloaded": t.size,
        "downloaded_session": 0,
        "eta": 8640000,
        "f_l_piece_prio": False,
        "force_start": False,
        "has_metadata": t.has_metadata,
        "hash": t.hash,
        "inactive_seeding_time_limit": -2,
        "infohash_v1": t.hash,
        "infohash_v2": "",
        "last_activity": epoch(t.completed_at),
        "magnet_uri": f"magnet:?xt=urn:btih:{t.hash}&dn={t.name}&{trackers}",
        "max_inactive_seeding_time": -1,
        "max_ratio": -1,
        "max_seeding_time": -1,
        "name": t.name,
        "num_complete": t.seeders if t.seeders >= 0 else t.known_seeders,
        "num_incomplete": 0,
        "num_leechs": 0,
        "num_seeds": 0,
        "popularity": 0,
        "priority": 0,
        "private": True,
        "progress": t.progress,
        "ratio": t.ratio if t.ratio is not None else 0,
        "ratio_limit": -2,
        "reannounce": 1000,
        "root_path": content if len(t.files) > 1 else "",
        "save_path": t.save_path.rstrip("/") + "/",
        "seeding_time": t.seeding_time_s,
        "seeding_time_limit": -2,
        "seen_complete": epoch(t.completed_at),
        "seq_dl": False,
        "size": t.wanted,
        "state": qbit_state(t, v5),
        "super_seeding": False,
        "tags": ", ".join(t.tags),
        "time_active": t.seeding_time_s + 600,
        "total_size": t.size if t.has_metadata else -1,
        "tracker": t.trackers[0] if t.trackers else "",
        "trackers_count": len(t.trackers),
        "up_limit": -1,
        "uploaded": t.uploaded,
        "uploaded_session": 0,
        "upspeed": 0,
    }


def create_qbittorrent_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    install_control(app, hub, name)

    @app.api_route("/{full_path:path}", methods=["GET", "POST"])
    async def handle(full_path: str, request: Request) -> Response:
        path = strip_url_base("/" + full_path, url_base)
        form: dict[str, Any] = {}
        if request.method == "POST":  # application/x-www-form-urlencoded (no python-multipart dependency)
            form = {k: v[-1] for k, v in parse_qs((await request.body()).decode(), keep_blank_values=True).items()}
        hub.log_request(
            name,
            {
                "method": request.method,
                "path": "/" + full_path,
                "query": dict(request.query_params),
                "form_keys": sorted(form),
            },
        )
        if path is None:
            return Response(status_code=404)
        fault = hub.take_fault(name, path)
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
        auth_fault = fault is not None and fault.mode == "auth"
        with hub.lock:
            c = hub.world.clients[name]
            sessions = hub.sessions.setdefault(name, set())
            if not path.startswith("/api/"):  # unknown non-API paths are 404 even without a session, as in qBittorrent
                return PlainTextResponse("Not Found", status_code=404)
            if path in POST_ONLY and request.method != "POST":
                return PlainTextResponse("Method Not Allowed", status_code=405)
            if path == "/api/v2/auth/login":
                fails_key = f"{name}:failed_logins"
                if hub.counters.get(fails_key, 0) >= MAX_FAILED_LOGINS:
                    return PlainTextResponse(
                        "Your IP address has been banned for too many failed login attempts.", status_code=403
                    )
                if auth_fault or form.get("username") != c.username or form.get("password") != c.password:
                    hub.counters[fails_key] = hub.counters.get(fails_key, 0) + 1
                    return (
                        PlainTextResponse("Unauthorized", status_code=401)
                        if c.login_204
                        else PlainTextResponse("Fails.")
                    )
                hub.counters[fails_key] = 0
                sid = new_session()
                sessions.add(sid)
                resp = Response(status_code=204) if c.login_204 else PlainTextResponse("Ok.")
                resp.set_cookie("SID", sid, path="/", httponly=True, samesite="strict")
                return resp
            if auth_fault or request.cookies.get("SID") not in sessions:
                return PlainTextResponse("Forbidden", status_code=403)
            return route(hub, name, c, path, request, form)

    return app


def route(hub: MockHub, name: str, c: ClientState, path: str, request: Request, form: dict[str, Any]) -> Response:
    q = request.query_params
    v5 = _v5(c)
    if path == "/api/v2/app/version":
        return PlainTextResponse(c.version)
    if path == "/api/v2/app/webapiVersion":
        return PlainTextResponse(c.webapi_version)
    if path == "/api/v2/torrents/info":
        filtered = any(q.get(k) for k in ("hashes", "category", "tag"))
        ts = list(c.torrents) if filtered else c.listing()
        if q.get("hashes"):
            wanted = {h.lower() for h in q["hashes"].split("|")}
            ts = [t for t in ts if t.hash in wanted]
        if q.get("category") is not None and "category" in q:
            ts = [t for t in ts if (t.label or "") == q["category"]]
        if q.get("tag"):
            ts = [t for t in ts if q["tag"] in t.tags]
        rows = [info_json(t, v5) for t in ts]
        return JSONResponse(rows if filtered else faulty_rows(c, rows, "hash", "save_path"))
    if path == "/api/v2/sync/maindata":
        # full update (rid=0). Shape per the WebAPI docs and synccontroller.cpp (empty containers are left out).
        ts = c.listing()
        rows = faulty_rows(c, [info_json(t, v5) for t in ts], "hash", "save_path")
        torrents = {
            ("" if c.list_fault == "missing_hash" and t is ts[-1] else t.hash): (
                {k: v for k, v in row.items() if k != "hash"} if row is not None else None
            )
            for t, row in zip(ts, rows, strict=True)
        }
        data: dict[str, Any] = {
            "rid": 1,
            "full_update": True,
            "categories": {},
            "tags": sorted({tag for t in c.torrents for tag in t.tags}),
            "server_state": {"connection_status": "connected"},
        }
        if c.sync_trackers:
            trackers: dict[str, list[str]] = {}
            for t in ts:
                for u in t.trackers:
                    trackers.setdefault(u, []).append(t.hash)
            if trackers:
                data["trackers"] = trackers
        if torrents:
            data["torrents"] = torrents
        if _version(c) >= [2, 11, 7]:
            for t in ts:
                row = torrents.get(t.hash)
                if row is not None:
                    kinds = {tracker_result(t, i)[0] for i in range(len(t.trackers))}
                    row |= {
                        "has_tracker_error": "error" in kinds,
                        "has_tracker_warning": "warning" in kinds,
                        "has_other_announce_error": False,
                    }
        return JSONResponse(data)
    if path in ("/api/v2/torrents/trackers", "/api/v2/torrents/files", "/api/v2/torrents/properties"):
        h = q.get("hash")
        if not h:
            return PlainTextResponse("Bad Request", status_code=400)
        t = c.torrent(h)
        if t is None:
            return PlainTextResponse("Torrent hash was not found", status_code=404)
        if path.endswith("/trackers"):
            pseudo = [
                {
                    "url": f"** [{n}] **",
                    "status": 2 if n != "LSD" else 0,
                    "tier": -1,
                    "num_peers": 0,
                    "num_seeds": 0,
                    "num_leeches": 0,
                    "num_downloaded": 0,
                    "msg": "",
                }
                for n in ("DHT", "PeX", "LSD")
            ]
            real = [
                {
                    "url": u,
                    # TrackerEndpointState: 1 not contacted, 2 working, 3 updating, 4 not working, 5 tracker error
                    "status": {
                        "none": 1,
                        "sent": 3,
                        "ok": 2,
                        "warning": 2,
                        "error": 5 if _version(c) >= [2, 13] else 4,
                    }[tracker_result(t, i)[0]],
                    "tier": i,
                    "num_peers": 5,
                    "num_seeds": 3,
                    "num_leeches": 0,
                    "num_downloaded": 10,
                    "msg": tracker_result(t, i)[1],
                }
                for i, u in enumerate(t.trackers)
            ]
            return JSONResponse(pseudo + real)
        if path.endswith("/files"):
            entries = [
                {
                    "index": i,
                    "name": f.path,
                    "size": f.size,
                    "progress": t.progress,
                    "priority": 1,
                    "is_seed": t.progress >= 1,
                    "piece_range": [0, 1],
                    "availability": 1,
                }
                for i, f in enumerate(t.files if t.has_metadata else [])
            ]
            return JSONResponse(faulty_files(t, entries, "name", "size", not_a_list={}))
        return JSONResponse({"save_path": t.save_path, "seeding_time": t.seeding_time_s})
    if path == "/api/v2/torrents/delete":
        hashes = str(form.get("hashes", ""))
        delete_files = str(form.get("deleteFiles", "false")).lower() == "true"
        hub.record_call(name, "torrents/delete", {"hashes": hashes, "deleteFiles": delete_files})
        wanted = {h.lower() for h in hashes.split("|")}
        for h in [t.hash for t in c.torrents if "all" in wanted or t.hash in wanted]:
            c.remove(h, delete_data=delete_files)
        return Response(status_code=200)
    if path in ("/api/v2/torrents/stop", "/api/v2/torrents/pause"):
        if (path.endswith("/stop")) != v5:
            return PlainTextResponse("Not Found", status_code=404)
        hashes = str(form.get("hashes", ""))
        hub.record_call(name, path.removeprefix("/api/v2/"), {"hashes": hashes})
        for h in hashes.split("|"):
            t = c.torrent(h)
            if t is not None:
                t.state = "paused"
        return Response(status_code=200)
    if path == "/api/v2/torrents/addTags":
        hashes, tags = str(form.get("hashes", "")), str(form.get("tags", ""))
        hub.record_call(name, "torrents/addTags", {"hashes": hashes, "tags": tags})
        for h in hashes.split("|"):
            t = c.torrent(h)
            if t is not None:
                for tag in (x.strip() for x in tags.split(",")):
                    if tag and tag not in t.tags:
                        t.tags.append(tag)
        return Response(status_code=200)
    return PlainTextResponse("Not Found", status_code=404)
