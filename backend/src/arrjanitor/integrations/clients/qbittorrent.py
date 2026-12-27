"""qBittorrent WebUI API v2 adapter (4.1+ and 5.x).

Login: POST /api/v2/auth/login (form) -> "Ok." + SID cookie, "Fails." on bad credentials, 403 when the IP is
banned. Unauthenticated API calls answer 403 -> one re-login. qBittorrent 5 renamed pause/resume to
stop/start (/torrents/pause is 404 there); we try /stop first and fall back to /pause.
Mutating endpoints answer 200 even for unknown hashes, so existence is checked with /torrents/info first.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import httpx

from arrjanitor.contracts.download_client import ensure_hashes
from arrjanitor.contracts.errors import AuthenticationError, ProtocolError, TorrentNotFoundError
from arrjanitor.contracts.models import (
    ClientCapabilities,
    ClientKind,
    TorrentFiles,
    TorrentInfo,
    TorrentState,
    normalize_path,
)

from ..common import epoch_to_dt, sanitize_tracker, seconds, to_float, to_int, unique
from ..http import tag
from .base import HASH_RE, AdapterBase

log = logging.getLogger("arrjanitor.integrations.qbittorrent")

STATES = {
    "uploading": TorrentState.SEEDING,
    "stalledup": TorrentState.SEEDING,
    "forcedup": TorrentState.SEEDING,
    "pausedup": TorrentState.PAUSED,
    "stoppedup": TorrentState.PAUSED,
    "pauseddl": TorrentState.PAUSED,
    "stoppeddl": TorrentState.PAUSED,
    "queuedup": TorrentState.QUEUED,
    "queueddl": TorrentState.QUEUED,
    "checkingup": TorrentState.CHECKING,
    "checkingdl": TorrentState.CHECKING,
    "checkingresumedata": TorrentState.CHECKING,
    "allocating": TorrentState.CHECKING,
    "moving": TorrentState.CHECKING,
    "downloading": TorrentState.DOWNLOADING,
    "stalleddl": TorrentState.DOWNLOADING,
    "forceddl": TorrentState.DOWNLOADING,
    "metadl": TorrentState.DOWNLOADING,
    "forcedmetadl": TorrentState.DOWNLOADING,
    "error": TorrentState.ERROR,
    "missingfiles": TorrentState.ERROR,
}
NOT_COMPLETE = {
    "checkingup",
    "checkingdl",
    "checkingresumedata",
    "allocating",
    "moving",
    "error",
    "missingfiles",
    "metadl",
    "forcedmetadl",
    "unknown",
}


class QBittorrentAdapter(AdapterBase):
    KIND = ClientKind.QBITTORRENT
    APP_NAME = "qBittorrent"
    URL_SUFFIXES = ("/api/v2",)

    def __init__(self, config: Any, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self._logged_in = False
        self._pause_path: str | None = None

    @property
    def capabilities(self) -> ClientCapabilities:
        return ClientCapabilities(categories=True, tags=True, pause=True, seeding_time=True)

    # --------------------------------------------------------------------------------------------- http
    def _login(self) -> None:
        self._http.client.cookies.clear()
        resp = self._http.request(
            "POST",
            "/api/v2/auth/login",
            idempotent=True,
            data={"username": self.config.username or "", "password": self.config.password or ""},
        )
        text = resp.text.strip()
        if resp.status_code == 403:
            raise AuthenticationError(
                f"{self.service}: qBittorrent has banned this IP after too many failed logins: wait for the ban to "
                "expire (Options > Web UI > ban duration) or restart qBittorrent, then fix the password",
                service=self.service,
            )
        if text.lower().startswith("fails"):
            raise AuthenticationError(
                f"{self.service}: username or password rejected (qBittorrent > Tools > Options > Web UI > "
                "Authentication)",
                service=self.service,
            )
        if resp.status_code == 401:
            raise AuthenticationError(
                f"{self.service}: login rejected (HTTP 401) without a qBittorrent answer: is this really qBittorrent's "
                "Web UI address? Behind a reverse proxy, qBittorrent's Host header validation or CSRF protection "
                "can also reject it",
                service=self.service,
            )
        self._http.raise_for_status(resp)
        if text and text.lower() != "ok.":
            raise tag(
                ProtocolError(f"{self.service}: unexpected login response (not qBittorrent?)", service=self.service),
                "bad_json",
            )
        self._logged_in = True

    def _request(self, method: str, path: str, *, idempotent: bool = True, **kwargs: Any) -> httpx.Response:
        self._check_config()
        for attempt in (1, 2):
            if not self._logged_in:
                self._login()
            resp = self._http.request(method, path, idempotent=idempotent, **kwargs)
            if resp.status_code == 403 and attempt == 1:
                log.debug("%s: 403, logging in again", self.service)
                self._logged_in = False
                continue
            if resp.status_code == 403:
                raise AuthenticationError(f"{self.service}: HTTP 403 after re-login", service=self.service)
            return resp
        raise AuthenticationError(f"{self.service}: not authenticated", service=self.service)  # pragma: no cover

    def _get_json(self, path: str, **params: Any) -> Any:
        resp = self._request("GET", path, params=params or None)
        return self._http.expect_json(resp)

    def _post(self, path: str, data: dict[str, str]) -> httpx.Response:
        return self._request("POST", path, idempotent=False, data=data)

    # ------------------------------------------------------------------------------------------- public
    def version(self) -> str:
        resp = self._request("GET", "/api/v2/app/version")
        self._http.raise_for_status(resp)
        version = resp.text.strip()
        if not version or len(version) > 40 or "<" in version:
            raise ProtocolError(f"{self.service}: unexpected version response (not qBittorrent?)", service=self.service)
        api = self._request("GET", "/api/v2/app/webapiVersion")
        api_v = api.text.strip() if api.status_code == 200 else ""
        return f"{version} (Web API {api_v})" if api_v else version

    def list_torrents(self) -> list[TorrentInfo]:
        """Every torrent from ONE ``/sync/maindata`` request (torrents + the announce-URL -> hashes map);
        ``files``/``file_sizes`` stay None (see fetch_files).

        Fallbacks: no maindata torrents -> ``/torrents/info``; no tracker map (older builds) -> one
        ``/torrents/trackers`` per torrent. That is N requests, but tracker hosts select the rule (a private
        tracker's seeding rule), so they are never guessed.
        """
        torrents, tracker_map = self._bulk()
        if tracker_map is None and torrents:
            log.warning(
                "%s: no tracker map in /sync/maindata; reading trackers per torrent (%d requests)",
                self.service,
                len(torrents),
            )
        out: list[TorrentInfo] = []
        for t in torrents:
            h = str(t["hash"]).lower()
            trackers = tracker_map.get(h, []) if tracker_map is not None else self._trackers_of(h)
            out.append(self._parse(t, trackers))
        return out

    def fetch_files(self, hashes: Sequence[str]) -> dict[str, TorrentFiles]:
        """One ``/torrents/files?hash=`` per hash (qBittorrent has no bulk file endpoint). 404 = not in the
        client (omitted); any other failure fails the whole call."""
        out: dict[str, TorrentFiles] = {}
        for h in [h for h in ensure_hashes(hashes) if HASH_RE.fullmatch(h)]:
            resp = self._request("GET", "/api/v2/torrents/files", params={"hash": h})
            if resp.status_code == 404:
                continue
            names, sizes = _files(self._http.expect_json(resp))
            if names is None or sizes is None:
                raise ProtocolError(f"{self.service}: unexpected file list for {h}", service=self.service)
            out[h] = TorrentFiles(names, sizes)
        return out

    def _bulk(self) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]] | None]:
        resp = self._request("GET", "/api/v2/sync/maindata", params={"rid": 0})
        if resp.status_code != 404:
            data = self._http.expect_json(resp)
            raw = data.get("torrents") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                torrents = [{**t, "hash": h} for h, t in raw.items() if isinstance(t, dict) and h]
                tmap = data.get("trackers")
                if not isinstance(tmap, dict):
                    return torrents, None
                by_hash: dict[str, list[dict[str, Any]]] = {}
                for url, hashes in tmap.items():
                    for h in hashes if isinstance(hashes, list) else []:
                        by_hash.setdefault(str(h).lower(), []).append({"url": url})
                return torrents, by_hash
        data = self._get_json("/api/v2/torrents/info")
        if not isinstance(data, list):
            raise ProtocolError(f"{self.service}: unexpected torrent list", service=self.service)
        return [t for t in data if isinstance(t, dict) and t.get("hash")], None

    def _trackers_of(self, h: str) -> Any:
        return self._get_json("/api/v2/torrents/trackers", hash=h)

    def _parse(self, t: dict[str, Any], trackers: Any) -> TorrentInfo:
        h = str(t["hash"]).lower()
        name = str(t.get("name") or h)
        save_path = normalize_path(str(t.get("save_path") or "")) or ""
        content = normalize_path(str(t.get("content_path") or "")) or normalize_path(f"{save_path}/{name}") or name
        state_raw = str(t.get("state") or "unknown").lower()
        progress = min(1.0, max(0.0, to_float(t.get("progress")) or 0.0))
        size = to_int(t.get("size"))
        if size is None or size < 0:
            size = to_int(t.get("total_size")) or 0
        tracker_urls = [x.get("url") for x in trackers if isinstance(x, dict)] if isinstance(trackers, list) else []
        tags_raw = t.get("tags")
        tags = tuple(x.strip() for x in str(tags_raw).split(",") if x.strip()) if tags_raw else ()
        category = t.get("category")
        ratio = to_float(t.get("ratio"))
        return TorrentInfo(
            client_id=self.config.id,
            hash=h,
            name=name,
            save_path=save_path,
            content_path=content,
            size_bytes=size,
            state=STATES.get(state_raw, TorrentState.UNKNOWN),
            progress=progress,
            is_complete=progress >= 1.0 and state_raw not in NOT_COMPLETE,
            added_at=epoch_to_dt(t.get("added_on")),
            completed_at=epoch_to_dt(t.get("completion_on")),
            seeding_time=seconds(t.get("seeding_time")) if "seeding_time" in t else None,
            ratio=ratio if ratio is not None and ratio >= 0 else None,
            uploaded_bytes=to_int(t.get("uploaded")),
            trackers=unique(sanitize_tracker(u) for u in tracker_urls),
            category=str(category) if category else None,
            tags=tags,
            files=None,
            file_sizes=None,
        )

    def _require(self, h: str) -> None:
        data = self._get_json("/api/v2/torrents/info", hashes=h)
        if not isinstance(data, list) or not any(
            isinstance(t, dict) and str(t.get("hash", "")).lower() == h for t in data
        ):
            raise TorrentNotFoundError(f"{self.service}: torrent {h} not found", service=self.service)

    def _check_ok(self, resp: httpx.Response) -> None:
        if resp.status_code == 404:
            raise TorrentNotFoundError(f"{self.service}: torrent not found", service=self.service)
        self._http.raise_for_status(resp)

    def remove(self, torrent_hash: str, *, delete_data: bool) -> None:
        h = self._h(torrent_hash)
        self._require(h)
        resp = self._post("/api/v2/torrents/delete", {"hashes": h, "deleteFiles": "true" if delete_data else "false"})
        self._check_ok(resp)

    def pause(self, torrent_hash: str) -> None:
        h = self._h(torrent_hash)
        self._require(h)
        paths = [self._pause_path] if self._pause_path else ["/api/v2/torrents/stop", "/api/v2/torrents/pause"]
        for path in paths:
            resp = self._post(path, {"hashes": h})
            if resp.status_code == 404 and path.endswith("/stop") and len(paths) > 1:
                continue  # qBittorrent 4.x
            self._check_ok(resp)
            self._pause_path = path
            return
        raise ProtocolError(f"{self.service}: no pause endpoint", service=self.service)  # pragma: no cover

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        h = self._h(torrent_hash)
        tag = (tag or "").strip()
        if not tag or "," in tag:
            raise ProtocolError(f"{self.service}: invalid tag (empty or contains a comma)", service=self.service)
        self._require(h)
        resp = self._post("/api/v2/torrents/addTags", {"hashes": h, "tags": tag})
        self._check_ok(resp)


def _files(files: Any) -> tuple[tuple[str, ...] | None, tuple[int, ...] | None]:
    if not isinstance(files, list):
        return None, None
    entries = [f for f in files if isinstance(f, dict)]
    return (
        tuple(normalize_path(str(f.get("name"))) or "" for f in entries),
        tuple(to_int(f.get("size")) or 0 for f in entries),
    )
