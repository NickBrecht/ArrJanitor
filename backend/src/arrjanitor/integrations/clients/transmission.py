"""Transmission RPC adapter (2.40+ legacy JSON dialect; labels need RPC version 16 = Transmission 3.0).

POST <base>/transmission/rpc with optional basic auth. The first request (and any later one after the
daemon rotates it) gets 409 + ``X-Transmission-Session-Id``; we store it and resend once.
torrent-remove / torrent-stop / torrent-set succeed silently for unknown ids, so existence is checked first.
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
    TrackerReport,
    TrackerState,
    TrackerStatus,
    normalize_path,
    tracker_host,
)
from arrjanitor.contracts.tracker_messages import sanitize_tracker_message

from ..common import epoch_to_dt, sanitize_tracker, seconds, to_float, to_int, unique
from ..http import BaseUrl, tag
from .base import HASH_RE, AdapterBase, bad_row, file_list, known_size, list_hash, require_fields, swarm_seeders

log = logging.getLogger("arrjanitor.integrations.transmission")

SESSION_HEADER = "X-Transmission-Session-Id"
FIELDS = [
    "hashString",
    "name",
    "downloadDir",
    "totalSize",
    "sizeWhenDone",
    "status",
    "percentDone",
    "leftUntilDone",
    "doneDate",
    "addedDate",
    "secondsSeeding",
    "uploadRatio",
    "uploadedEver",
    "trackers",
    "trackerStats",
    "labels",
    "error",
]  # list_torrents: one torrent-get, never "files" (SPEC 4.4)
FILE_CHUNK = 100  # hashes per torrent-get in fetch_files
STATUS = {
    0: TorrentState.PAUSED,
    1: TorrentState.CHECKING,
    2: TorrentState.CHECKING,
    3: TorrentState.QUEUED,
    4: TorrentState.DOWNLOADING,
    5: TorrentState.QUEUED,
    6: TorrentState.SEEDING,
}
LOCAL_ERROR = 3
SEEDING = 6
ANNOUNCING = 3  # announceState: an announce is running right now


class TransmissionAdapter(AdapterBase):
    KIND = ClientKind.TRANSMISSION
    APP_NAME = "Transmission"
    URL_SUFFIXES = ("/rpc", "/transmission")
    RPC_PATH = "/transmission/rpc"

    def __init__(self, config: Any, *, file_chunk: int = FILE_CHUNK, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self.file_chunk = max(1, min(file_chunk, FILE_CHUNK))
        self._session_id: str | None = None
        self._tag = 0
        self._rpc_version: int | None = None

    def _auth(self, base: BaseUrl) -> httpx.Auth | tuple[str, str] | None:
        user = self.config.username or base.username
        password = self.config.password if self.config.password is not None else base.password
        if user or password:
            return (user or "", password or "")
        return None

    @property
    def capabilities(self) -> ClientCapabilities:
        tags = self._rpc_version is None or self._rpc_version >= 16
        return ClientCapabilities(categories=False, tags=tags, pause=True, seeding_time=True)

    # ---------------------------------------------------------------------------------------------- rpc
    def _rpc_call(self, method: str, arguments: dict[str, Any] | None = None, *, idempotent: bool = True) -> Any:
        self._check_config()
        self._tag += 1
        body = {"method": method, "arguments": arguments or {}, "tag": self._tag}
        resp: httpx.Response | None = None
        for _ in range(3):
            headers = {SESSION_HEADER: self._session_id} if self._session_id else {}
            resp = self._http.request("POST", self.RPC_PATH, idempotent=idempotent, json=body, headers=headers)
            if resp.status_code == 409 and resp.headers.get(SESSION_HEADER):
                self._session_id = resp.headers[SESSION_HEADER]
                continue  # a 409 is answered before the request is processed: safe to resend
            break
        assert resp is not None
        if resp.status_code in (401, 403):
            raise tag(
                AuthenticationError(f"{self.service}: HTTP {resp.status_code} from the RPC", service=self.service),
                f"http_{resp.status_code}",
            )
        if resp.status_code == 409:
            raise ProtocolError(f"{self.service}: session-id handshake failed", service=self.service)
        data = self._http.expect_json(resp)
        if isinstance(data, dict) and "jsonrpc" in data:
            # Transmission 4.1 added a JSON-RPC 2.0 dialect (snake_case methods/fields). This adapter speaks the
            # legacy dialect, which 4.1 still accepts; a server answering in JSON-RPC 2.0 has dropped it.
            raise ProtocolError(
                f"{self.service}: this Transmission only accepts JSON-RPC 2.0 requests (legacy RPC disabled or "
                "removed); that dialect is not supported yet",
                service=self.service,
            )
        if not isinstance(data, dict) or "result" not in data:
            raise tag(
                ProtocolError(f"{self.service}: not a Transmission RPC response", service=self.service), "bad_json"
            )
        if data["result"] != "success":
            raise ProtocolError(f"{self.service}: {method} failed ({str(data['result'])[:160]})", service=self.service)
        args = data.get("arguments")
        return args if isinstance(args, dict) else {}

    # ------------------------------------------------------------------------------------------- public
    def version(self) -> str:
        args = self._rpc_call("session-get", {"fields": ["version", "rpc-version"]})
        self._rpc_version = to_int(args.get("rpc-version"))
        version = str(args.get("version") or "unknown")
        return f"{version} (RPC {self._rpc_version})" if self._rpc_version else version

    def list_torrents(self) -> list[TorrentInfo]:
        """Every torrent in one torrent-get; ``files``/``file_sizes`` stay None (see fetch_files). Any unusable
        row fails the whole listing."""
        out = []
        for i, t in enumerate(self._torrent_get(FIELDS), start=1):
            if not isinstance(t, dict):
                raise bad_row(self.service, i, "is not a torrent")
            h = list_hash(t.get("hashString"), service=self.service, row=i)
            require_fields(t, ("name", "downloadDir"), ("status", "sizeWhenDone"), service=self.service, h=h)
            out.append(self._parse(t))
        return out

    def fetch_files(self, hashes: Sequence[str]) -> dict[str, TorrentFiles]:
        """File lists for ``hashes``, ``file_chunk`` (<= 100) per torrent-get. Unknown hashes are omitted."""
        wanted = [h for h in ensure_hashes(hashes) if HASH_RE.fullmatch(h)]
        out: dict[str, TorrentFiles] = {}
        for i in range(0, len(wanted), self.file_chunk):
            chunk = wanted[i : i + self.file_chunk]
            for t in self._torrent_get(["hashString", "files"], chunk):
                h = str(t.get("hashString") or "").lower() if isinstance(t, dict) else ""
                if h not in chunk:
                    continue
                out[h] = file_list(t.get("files"), "name", "length", service=self.service, h=h)
        return out

    def fetch_trackers(self, hashes: Sequence[str]) -> dict[str, TrackerReport]:
        """``trackerStats`` of ``hashes``, ``file_chunk`` (<= 100) per torrent-get. Unknown hashes are omitted."""
        wanted = [h for h in ensure_hashes(hashes) if HASH_RE.fullmatch(h)]
        out: dict[str, TrackerReport] = {}
        for i in range(0, len(wanted), self.file_chunk):
            chunk = wanted[i : i + self.file_chunk]
            for t in self._torrent_get(["hashString", "trackerStats"], chunk):
                h = str(t.get("hashString") or "").lower() if isinstance(t, dict) else ""
                if h in chunk:
                    out[h] = _tracker_report(t)
        return out

    def _torrent_get(self, fields: list[str], ids: list[str] | None = None) -> list[Any]:
        arguments: dict[str, Any] = {"fields": fields}
        if ids is not None:
            arguments["ids"] = ids
        torrents = self._rpc_call("torrent-get", arguments).get("torrents")
        if not isinstance(torrents, list):
            raise ProtocolError(f"{self.service}: unexpected torrent list", service=self.service)
        return torrents

    def _parse(self, t: dict[str, Any]) -> TorrentInfo:
        h = str(t["hashString"]).lower()
        name = str(t.get("name") or h)
        save_path = normalize_path(str(t.get("downloadDir") or "")) or ""
        status = to_int(t.get("status"))
        local_error = to_int(t.get("error")) == LOCAL_ERROR
        pct = min(1.0, max(0.0, to_float(t.get("percentDone")) or 0.0))
        left = to_int(t.get("leftUntilDone"))
        size = known_size(t.get("sizeWhenDone"), t.get("totalSize"))
        ratio = to_float(t.get("uploadRatio"))  # -1 = not available, -2 = infinite (nothing downloaded)
        labels = t.get("labels")
        report = _tracker_report(t)
        return TorrentInfo(
            client_id=self.config.id,
            hash=h,
            name=name,
            save_path=save_path,
            content_path=normalize_path(f"{save_path}/{name}") or name,
            size_bytes=size,
            state=TorrentState.ERROR
            if local_error
            else STATUS.get(status, TorrentState.UNKNOWN)
            if status is not None
            else TorrentState.UNKNOWN,
            progress=pct,
            is_complete=pct >= 1.0 and left == 0 and status not in (1, 2) and not local_error,
            added_at=epoch_to_dt(t.get("addedDate")),
            completed_at=epoch_to_dt(t.get("doneDate")),
            seeding_time=seconds(t.get("secondsSeeding")) if "secondsSeeding" in t else None,
            ratio=ratio if ratio is not None and ratio >= 0 else None,
            uploaded_bytes=to_int(t.get("uploadedEver")),
            trackers=unique(
                sanitize_tracker(x.get("announce")) for x in t.get("trackers") or [] if isinstance(x, dict)
            ),
            category=None,
            tags=tuple(str(x) for x in labels if str(x).strip()) if isinstance(labels, list) else (),
            files=None,
            file_sizes=None,
            tracker_status=report.status,
            tracker_count=report.count,
            seeders=_seeders(t, seeding=status == SEEDING),
        )

    def _get_one(self, h: str, fields: list[str]) -> dict[str, Any]:
        args = self._rpc_call("torrent-get", {"ids": [h], "fields": ["hashString", *fields]})
        for t in args.get("torrents") or []:
            if isinstance(t, dict) and str(t.get("hashString", "")).lower() == h:
                return t
        raise TorrentNotFoundError(f"{self.service}: torrent {h} not found", service=self.service)

    def remove(self, torrent_hash: str, *, delete_data: bool) -> None:
        h = self._h(torrent_hash)
        self._get_one(h, [])
        self._rpc_call("torrent-remove", {"ids": [h], "delete-local-data": bool(delete_data)}, idempotent=False)

    def pause(self, torrent_hash: str) -> None:
        h = self._h(torrent_hash)
        self._get_one(h, [])
        self._rpc_call("torrent-stop", {"ids": [h]}, idempotent=False)

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        """Append a label (torrent-set replaces the whole list, so read-modify-write)."""
        h = self._h(torrent_hash)
        tag = (tag or "").strip()
        if not tag or "," in tag:
            raise ProtocolError(f"{self.service}: invalid label (empty or contains a comma)", service=self.service)
        if self._rpc_version is None:
            self.version()
        if self._rpc_version is not None and self._rpc_version < 16:
            raise ProtocolError(f"{self.service}: labels need Transmission 3.0 or newer", service=self.service)
        current = self._get_one(h, ["labels"]).get("labels") or []
        labels = [str(x) for x in current if str(x)]
        if tag in labels:
            return
        self._rpc_call("torrent-set", {"ids": [h], "labels": [*labels, tag]}, idempotent=False)


def _seeders(t: dict[str, Any], *, seeding: bool) -> int | None:
    """The highest count of any tracker (as libtorrent does it in the other clients): their swarms overlap."""
    stats = t.get("trackerStats")
    counts = [
        n
        for s in (stats if isinstance(stats, list) else [])
        if isinstance(s, dict) and (n := swarm_seeders(s.get("seederCount"), seeding=seeding)) is not None
    ]
    return max(counts, default=None)


def _tracker_report(t: dict[str, Any]) -> TrackerReport:
    """One status per tracker. A backup tracker (``isBackup``) has not been asked: Transmission announces to one
    tracker per tier and uses the others only when that one fails."""
    stats = t.get("trackerStats")
    if not isinstance(stats, list):
        return TrackerReport((), None)
    out = []
    for s in stats:
        if not isinstance(s, dict):
            out.append(TrackerStatus(None, TrackerState.UNKNOWN))
            continue
        host = tracker_host(sanitize_tracker(s.get("announce")) or "")
        message = ""
        if s.get("isBackup") is True:
            state = TrackerState.NOT_CONTACTED
        elif s.get("hasAnnounced") is not True:
            state = (
                TrackerState.UPDATING if to_int(s.get("announceState")) == ANNOUNCING else TrackerState.NOT_CONTACTED
            )
        elif s.get("lastAnnounceSucceeded") is True:
            state = TrackerState.WORKING  # the result is "Success" or the tracker's warning
            message = (
                ""
                if s.get("lastAnnounceResult") == "Success"
                else sanitize_tracker_message(s.get("lastAnnounceResult"))
            )
        else:
            state, message = TrackerState.ERROR, sanitize_tracker_message(s.get("lastAnnounceResult"))
        out.append(TrackerStatus(host, state, message))
    return TrackerReport(tuple(out), len(stats))
