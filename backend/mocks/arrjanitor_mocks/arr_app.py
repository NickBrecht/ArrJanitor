"""Sonarr v4 / Radarr v7 API v3 mock (shapes from sanitized real Sonarr 4.0.20 / Radarr 7.0.3 responses)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .hub import MockHub, generic_fault_response, install_control, strip_url_base
from .world import ArrState, HistoryRecord, LibraryFile, QueueItem

# History eventType filter ints (Sonarr EpisodeHistoryEventType / Radarr MovieHistoryEventType). The apps differ.
# Verified against real Sonarr 4.0.20 (1,3,4,5,6,7) and Radarr 7.0.3 (1,3,4,6,9) filter responses; Sonarr 2 and
# Radarr 7/8 are from the apps' source (no real records). The client never filters by int: it maps strings.
SONARR_EVENT_INTS = {
    1: "grabbed",
    2: "seriesFolderImported",
    3: "downloadFolderImported",
    4: "downloadFailed",
    5: "episodeFileDeleted",
    6: "episodeFileRenamed",
    7: "downloadIgnored",
}
RADARR_EVENT_INTS = {
    1: "grabbed",
    3: "downloadFolderImported",
    4: "downloadFailed",
    6: "movieFileDeleted",
    7: "movieFolderImported",
    8: "movieFileRenamed",
    9: "downloadIgnored",
}

QUALITIES = {
    "SDTV": (1, "television", 480),
    "DVD": (2, "dvd", 480),
    "WEBDL-1080p": (3, "web", 1080),
    "HDTV-720p": (4, "television", 720),
    "WEBDL-720p": (5, "web", 720),
    "Bluray-720p": (6, "bluray", 720),
    "Bluray-1080p": (7, "bluray", 1080),
    "HDTV-1080p": (9, "television", 1080),
    "WEBDL-2160p": (18, "web", 2160),
    "Bluray-2160p": (19, "bluray", 2160),
    "Remux-1080p": (30, "bluray", 1080),
    "Remux-2160p": (31, "bluray", 2160),
}


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def quality_obj(name: str, radarr: bool) -> dict[str, Any]:
    qid, source, res = QUALITIES.get(name, (0, "unknown", 0))
    q: dict[str, Any] = {"id": qid, "name": name, "source": source, "resolution": res}
    if radarr:
        q["source"] = {"web": "webdl"}.get(source, source)
        q["modifier"] = "remux" if name.startswith("Remux") else "none"
    return {"quality": q, "revision": {"version": 1, "real": 0, "isRepack": False}}


ENGLISH = [{"id": 1, "name": "English"}]


def history_json(rec: HistoryRecord, radarr: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if radarr:
        out["movieId"] = rec.movie_id
    else:
        out["episodeId"] = rec.episode_id
        out["seriesId"] = rec.series_id
    out.update(
        {
            "sourceTitle": rec.source_title,
            "languages": ENGLISH,
            "quality": quality_obj(rec.quality, radarr),
            "customFormats": [],
            "customFormatScore": 0,
            "qualityCutoffNotMet": True,
            "date": iso(rec.date),
        }
    )
    if rec.download_id:  # absent (not null) on file-deleted / renamed records, as in the real responses
        out["downloadId"] = rec.download_id
    out["eventType"] = rec.event_type
    out["data"] = dict(rec.data)
    out["id"] = rec.id
    return out


def media_info() -> dict[str, Any]:
    return {
        "audioBitrate": 640000,
        "audioChannels": 5.1,
        "audioCodec": "EAC3",
        "audioLanguages": "eng",
        "audioStreamCount": 1,
        "videoBitDepth": 8,
        "videoBitrate": 0,
        "videoCodec": "h264",
        "videoFps": 23.976,
        "videoDynamicRange": "",
        "videoDynamicRangeType": "",
        "resolution": "1920x1080",
        "runTime": "45:00",
        "scanType": "Progressive",
        "subtitles": "eng",
    }


def episode_file_json(f: LibraryFile, series_path: str) -> dict[str, Any]:
    return {
        "seriesId": f.series_id,
        "seasonNumber": f.season,
        "relativePath": f.path.removeprefix(series_path + "/"),
        "path": f.path,
        "size": f.size,
        "dateAdded": iso(f.date_added),
        "releaseGroup": f.release_group,
        "languages": ENGLISH,
        "quality": quality_obj(f.quality, False),
        "customFormats": [],
        "customFormatScore": 0,
        "indexerFlags": 0,
        "releaseType": "singleEpisode",
        "mediaInfo": media_info(),
        "qualityCutoffNotMet": False,
        "id": f.id,
    }


def movie_file_json(f: LibraryFile, movie_path: str) -> dict[str, Any]:
    return {
        "movieId": f.movie_id,
        "relativePath": f.path.removeprefix(movie_path + "/"),
        "path": f.path,
        "size": f.size,
        "dateAdded": iso(f.date_added),
        "sceneName": f.scene_name,
        "releaseGroup": f.release_group,
        "edition": "",
        "languages": ENGLISH,
        "quality": quality_obj(f.quality, True),
        "indexerFlags": 0,
        "mediaInfo": media_info(),
        "qualityCutoffNotMet": False,
        "id": f.id,
    }


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"message": message, "description": message}, status_code=status)


def _int(value: str | None, name: str, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"The value '{value}' is not valid for {name}.") from exc


def create_arr_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    install_control(app, hub, name)

    def state() -> ArrState:
        return hub.world.instances[name]

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    def handle(full_path: str, request: Request) -> Response:
        path = strip_url_base("/" + full_path, url_base)
        query = request.query_params
        hub.log_request(
            name,
            {
                "method": request.method,
                "path": "/" + full_path,
                "query": {k: ("***" if k.lower() == "apikey" else v) for k, v in query.multi_items()},
                "api_key_header": "x-api-key" in request.headers,
            },
        )
        if path is None:
            return Response(status_code=404)
        fault = hub.take_fault(name, path)
        if fault is not None and fault.mode == "auth":
            return Response(status_code=401)
        if fault is not None:
            resp = generic_fault_response(hub, fault)  # may sleep (timeout): outside the lock
            if resp is not None:
                return resp
        with hub.lock:
            arr = state()
            shuffle = False
            if fault is not None and path == "/api/v3/history":
                shuffle = fault.mode == "shuffle_ties"
                if fault.mode == "insert_history":
                    insert_newer_record(arr)
                elif fault.mode == "delete_history" and arr.history:
                    oldest = min(arr.history, key=lambda r: (r.date, r.id))
                    arr.history.remove(oldest)
            key = request.headers.get("x-api-key") or query.get("apikey")
            if not path.startswith("/api/"):
                return Response("<html><body>SPA</body></html>", media_type="text/html")
            if key != arr.api_key:
                return Response(status_code=401)
            if request.method != "GET":
                return error(405, "Method not allowed in mock")
            try:
                if shuffle:
                    seed = hub.counters.get(f"{name}:shuffle", 0) + 1
                    hub.counters[f"{name}:shuffle"] = seed
                    return JSONResponse(history(arr, query, arr.kind == "radarr", shuffle_seed=seed))
                return route(arr, path, request)
            except ValueError as exc:
                return error(400, str(exc))
            except KeyError as exc:
                return error(404, f"Not found: {exc}")

    def route(arr: ArrState, path: str, request: Request) -> Response:
        radarr = arr.kind == "radarr"
        q = request.query_params
        if path == "/api/v3/system/status":
            return JSONResponse(system_status(arr))
        if path == "/api/v3/history":
            return JSONResponse(history(arr, q, radarr))
        if path == "/api/v3/queue":
            return JSONResponse(queue(arr, q, radarr))
        if not radarr and path == "/api/v3/series":
            return JSONResponse([series_json(arr, s.id) for s in arr.series])
        if not radarr and path == "/api/v3/episode":
            sid = _int(q.get("seriesId"), "seriesId", 0)
            if not sid:
                raise ValueError("seriesId or episodeIds must be provided")
            arr.series_of(sid)
            return JSONResponse([episode_json(arr, e.id) for e in arr.episodes if e.series_id == sid])
        if not radarr and path == "/api/v3/episodefile":
            sid = _int(q.get("seriesId"), "seriesId", 0)
            if not sid:
                raise ValueError("seriesId or episodeFileIds must be provided")
            s = arr.series_of(sid)
            return JSONResponse([episode_file_json(f, s.path) for f in arr.files if f.series_id == sid])
        if radarr and path == "/api/v3/movie":
            return JSONResponse([movie_json(arr, m.id) for m in arr.movies])
        return Response(status_code=404)

    return app


def system_status(arr: ArrState) -> dict[str, Any]:
    """Same keys and value types as real Sonarr 4.0.20 / Radarr 7.0.3 (Radarr adds isContainerized)."""
    radarr = arr.kind == "radarr"
    app_name = "Radarr" if radarr else "Sonarr"
    out: dict[str, Any] = {
        "appName": app_name,
        "instanceName": app_name,
        "version": arr.version,
        "buildTime": "2026-11-01T00:00:00Z",
        "isDebug": False,
        "isProduction": True,
        "isAdmin": False,
        "isUserInteractive": True,
        "startupPath": f"/app/{arr.kind}/bin",
        "appData": "/config",
        "osName": "alpine",
        "osVersion": "3.20.3",
        "isNetCore": True,
        "isLinux": True,
        "isOsx": False,
        "isWindows": False,
        "isDocker": True,
        "mode": "console",
        "branch": "master" if radarr else "main",
        "authentication": "forms",
        "migrationVersion": 243 if radarr else 217,
        "urlBase": "",
        "runtimeVersion": "8.0.11",
        "runtimeName": "netcore" if radarr else ".NET",
        "startTime": "2026-12-01T00:00:00Z",
        "packageVersion": f"{arr.version}-mock",
        "packageAuthor": "mock",
        "packageUpdateMechanism": "docker",
        "databaseVersion": "3.45.3",
        "databaseType": "sqLite",
    }
    if radarr:
        out["isContainerized"] = True
    return out


def insert_newer_record(arr: ArrState) -> None:
    """A new grab arriving while a client pages the history (copies the newest record's media)."""
    if not arr.history:
        return
    newest = max(arr.history, key=lambda r: (r.date, r.id))
    rec = newest.model_copy(deep=True)
    rec.id = max(r.id for r in arr.history) + 1
    rec.date = newest.date + timedelta(seconds=1)
    rec.event_type = "grabbed"
    arr.history.append(rec)


def history(arr: ArrState, q: Any, radarr: bool, *, shuffle_seed: int | None = None) -> dict[str, Any]:
    page = _int(q.get("page"), "page", 1)
    size = _int(q.get("pageSize"), "pageSize", 10)
    sort_key = q.get("sortKey") or "date"
    direction = (q.get("sortDirection") or "descending").lower()
    if sort_key not in ("date", "id"):
        raise ValueError(f"Invalid sort key {sort_key}")
    if direction not in ("ascending", "descending", "default"):
        raise ValueError("Invalid sortDirection")
    recs = list(arr.history)
    types = q.getlist("eventType")
    if types:
        table = RADARR_EVENT_INTS if radarr else SONARR_EVENT_INTS
        wanted = {table.get(_int(t, "eventType", -1)) for t in types}
        recs = [r for r in recs if r.event_type in wanted]
    if q.get("downloadId"):
        did = q.get("downloadId")
        recs = [r for r in recs if r.download_id and r.download_id.lower() == did.lower()]
    media_key = "movieId" if radarr else "episodeId"
    if q.get(media_key):
        mid = _int(q.get(media_key), media_key, 0)
        recs = [r for r in recs if (r.movie_id if radarr else r.episode_id) == mid]
    # Stable order: (date, id) - the real apps sort by date; ties broken by id here. With the "shuffle_ties"
    # fault, ties come back in a different random order per request, as an unstable SQL sort may do.
    if shuffle_seed is not None and sort_key == "date":
        rng = random.Random(shuffle_seed)  # noqa: S311 - test ordering, not security
        tiebreak = {r.id: rng.random() for r in recs}
        recs.sort(key=lambda r: (r.date, tiebreak[r.id]), reverse=direction == "descending")
    else:
        recs.sort(key=lambda r: (r.date, r.id) if sort_key == "date" else (r.id,), reverse=direction == "descending")
    total = len(recs)
    start = max(0, (page - 1) * size)
    return {
        "page": page,
        "pageSize": size,
        "sortKey": sort_key,
        "sortDirection": "descending" if direction == "descending" else "ascending",
        "totalRecords": total,
        "records": [history_json(r, radarr) for r in recs[start : start + size]] if size > 0 else [],
    }


def queue(arr: ArrState, q: Any, radarr: bool) -> dict[str, Any]:
    page = _int(q.get("page"), "page", 1)
    size = _int(q.get("pageSize"), "pageSize", 10)
    unknown_flag = "includeUnknownMovieItems" if radarr else "includeUnknownSeriesItems"
    include_unknown = (q.get(unknown_flag) or "false").lower() == "true"
    items = [i for i in arr.queue if include_unknown or (i.movie_id if radarr else i.episode_id)]
    items.sort(key=lambda i: i.id)
    start = max(0, (page - 1) * size)
    shown, total = items[start : start + size], len(items)
    if arr.queue_fault == "short_page" and (page > 1 or total <= size):
        shown = []
    elif arr.queue_fault in ("changes_once", "changes_always") and page > 1:
        total += 1
        if arr.queue_fault == "changes_once":
            arr.queue_fault = None
    return {
        "page": page,
        "pageSize": size,
        "sortKey": "timeleft",
        "sortDirection": "descending",
        "totalRecords": total,
        "records": [queue_json(i, radarr) for i in shown],
    }


def queue_json(i: QueueItem, radarr: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if radarr and i.movie_id:
        out["movieId"] = i.movie_id
    if not radarr and i.episode_id:
        out.update({"seriesId": i.series_id, "episodeId": i.episode_id, "seasonNumber": 1})
    out.update(
        {
            "languages": ENGLISH,
            "quality": quality_obj("WEBDL-1080p", radarr),
            "customFormats": [],
            "customFormatScore": 0,
            "size": i.size,
            "title": i.title,
            "sizeleft": i.sizeleft,
            "timeleft": "00:10:00",
            "estimatedCompletionTime": "2026-12-01T12:10:00Z",
            "added": "2026-12-01T11:00:00Z",
            "status": i.status,
            "trackedDownloadStatus": "ok",
            "trackedDownloadState": "downloading",
            "statusMessages": [],
            "protocol": "torrent",
            "downloadClient": "Deluge",
            "downloadClientHasPostImportCategory": False,
            "indexer": "MockIndexer (Prowlarr)",
            "outputPath": f"/downloads/incomplete/{i.title}",
            "id": i.id,
        }
    )
    if i.download_id:
        out["downloadId"] = i.download_id
    return out


def series_json(arr: ArrState, sid: int) -> dict[str, Any]:
    s = arr.series_of(sid)
    eps = [e for e in arr.episodes if e.series_id == sid]
    files = [f for f in arr.files if f.series_id == sid]
    return {
        "title": s.title,
        "sortTitle": s.title.lower(),
        "status": "continuing",
        "ended": False,
        "overview": "",
        "network": "Mock TV",
        "airTime": "21:00",
        "images": [],
        "originalLanguage": ENGLISH[0],
        "seasons": [{"seasonNumber": n, "monitored": True} for n in sorted({e.season for e in eps})],
        "year": s.year or 2020,
        "path": s.path,
        "qualityProfileId": 1,
        "seasonFolder": True,
        "monitored": True,
        "monitorNewItems": "all",
        "useSceneNumbering": False,
        "runtime": 45,
        "tvdbId": 70000 + sid,
        "tvRageId": 0,
        "tvMazeId": 0,
        "seriesType": "standard",
        "cleanTitle": s.title.lower().replace(" ", ""),
        "titleSlug": s.title.lower().replace(" ", "-"),
        "rootFolderPath": s.path.rsplit("/", 1)[0] + "/",
        "genres": [],
        "tags": [],
        "added": "2020-01-01T00:00:00Z",
        "ratings": {"votes": 0, "value": 0},
        "statistics": {
            "seasonCount": len({e.season for e in eps}),
            "episodeFileCount": len(files),
            "episodeCount": len(eps),
            "totalEpisodeCount": len(eps),
            "sizeOnDisk": sum(f.size for f in files),
            "releaseGroups": [],
            "percentOfEpisodes": 100.0,
        },
        "languageProfileId": 1,
        "id": s.id,
    }


def episode_json(arr: ArrState, eid: int) -> dict[str, Any]:
    e = arr.episode(eid)
    has_file = arr.file(e.file_id) is not None
    return {
        "seriesId": e.series_id,
        "tvdbId": 900000 + e.id,
        "episodeFileId": e.file_id if has_file else 0,
        "seasonNumber": e.season,
        "episodeNumber": e.episode,
        "title": e.title,
        "airDate": "2020-01-01",
        "airDateUtc": "2020-01-02T02:00:00Z",
        "runtime": 45,
        "overview": "",
        "hasFile": has_file,
        "monitored": True,
        "unverifiedSceneNumbering": False,
        "id": e.id,
    }


def movie_json(arr: ArrState, mid: int) -> dict[str, Any]:
    m = arr.movie(mid)
    f = arr.file(m.file_id)
    out: dict[str, Any] = {
        "title": m.title,
        "originalTitle": m.title,
        "originalLanguage": ENGLISH[0],
        "alternateTitles": [],
        "secondaryYearSourceId": 0,
        "sortTitle": m.title.lower(),
        "sizeOnDisk": f.size if f else 0,
        "status": "released",
        "overview": "",
        "inCinemas": f"{m.year}-06-01T00:00:00Z",
        "images": [],
        "website": "",
        "year": m.year,
        "youTubeTrailerId": "",
        "studio": "Mock Studio",
        "path": m.path,
        "qualityProfileId": 1,
        "hasFile": f is not None,
        "movieFileId": f.id if f else 0,
        "monitored": True,
        "minimumAvailability": "released",
        "isAvailable": True,
        "folderName": m.path,
        "runtime": 100,
        "cleanTitle": m.title.lower().replace(" ", ""),
        "imdbId": f"tt{1000000 + m.id}",
        "tmdbId": 10000 + m.id,
        "titleSlug": str(10000 + m.id),
        "rootFolderPath": m.path.rsplit("/", 1)[0],
        "genres": [],
        "keywords": [],
        "tags": [],
        "added": "2020-01-01T00:00:00Z",
        "ratings": {},
    }
    if f is not None:
        out["movieFile"] = movie_file_json(f, m.path)
    out["popularity"] = 1.0
    out["statistics"] = {"movieFileCount": 1 if f else 0, "sizeOnDisk": f.size if f else 0, "releaseGroups": []}
    out["id"] = m.id
    return out
