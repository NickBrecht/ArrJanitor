"""Deluge 2.x Web UI JSON-RPC adapter (POST <base>/json, ``_session_id`` cookie).

Flow: auth.login(password) -> web.connected -> (web.get_hosts + web.get_host_status + web.connect) ->
daemon.get_version. Remote methods (core.*, daemon.*, label.*) only exist while the web UI is connected to
a daemon; before that Deluge answers "Unknown method" (error code 2). "Not authenticated" is code 1 and
triggers one re-login.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from arrjanitor.contracts.download_client import ensure_hashes
from arrjanitor.contracts.errors import (
    AuthenticationError,
    ProtocolError,
    ServiceUnreachableError,
    TorrentNotFoundError,
)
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

log = logging.getLogger("arrjanitor.integrations.deluge")

ERR_NOT_AUTHENTICATED = 1
ERR_UNKNOWN_METHOD = 2

# list_torrents: ONE core.get_torrents_status call for every torrent. Scalar keys (all but total_wanted and
# total_uploaded seen in a real Deluge 2 response) plus "trackers" (needed for tracker rules; small per torrent).
# "files" is never requested here: a real daemon with ~3,600 torrents chokes on it (SPEC 4.4).
LIST_KEYS = [
    "name",
    "save_path",
    "total_wanted",
    "total_size",
    "state",
    "progress",
    "is_finished",
    "time_added",
    "completed_time",
    "seeding_time",
    "ratio",
    "total_uploaded",
    "label",
    "trackers",
]
FILE_CHUNK = 100  # hashes per core.get_torrents_status({"id": [...]}, ["files"]) in fetch_files

STATES = {
    "downloading": TorrentState.DOWNLOADING,
    "seeding": TorrentState.SEEDING,
    "paused": TorrentState.PAUSED,
    "queued": TorrentState.QUEUED,
    "checking": TorrentState.CHECKING,
    "allocating": TorrentState.CHECKING,
    "moving": TorrentState.CHECKING,
    "error": TorrentState.ERROR,
}
NOT_COMPLETE_STATES = {"checking", "allocating", "moving", "error"}


class _RpcError(Exception):
    def __init__(self, code: int | None, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class DelugeAdapter(AdapterBase):
    KIND = ClientKind.DELUGE
    APP_NAME = "Deluge"
    URL_SUFFIXES = ("/json",)

    def __init__(self, config: Any, *, file_chunk: int = FILE_CHUNK, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self.file_chunk = max(1, min(file_chunk, FILE_CHUNK))
        self._id = 0
        self._logged_in = False
        self._daemon_ready = False
        self._plugins: set[str] | None = None
        self._caps = ClientCapabilities(categories=True, tags=False, pause=True, seeding_time=True)

    @property
    def capabilities(self) -> ClientCapabilities:
        return self._caps

    # -------------------------------------------------------------------------------------------- rpc
    def _raw(self, method: str, params: list[Any], *, idempotent: bool) -> Any:
        self._id += 1
        body = {"method": method, "params": params, "id": self._id}
        resp = self._http.request("POST", "/json", idempotent=idempotent, json=body)
        data = self._http.expect_json(resp)
        if not isinstance(data, dict) or "result" not in data and "error" not in data:
            raise tag(
                ProtocolError(f"{self.service}: not a Deluge JSON-RPC response (wrong URL?)", service=self.service),
                "bad_json",
            )
        err = data.get("error")
        if err:
            code = to_int(err.get("code")) if isinstance(err, dict) else None
            msg = str(err.get("message", "")) if isinstance(err, dict) else str(err)
            raise _RpcError(code, msg)
        return data.get("result")

    def _login(self) -> None:
        if not self.config.password:
            raise AuthenticationError(f"{self.service}: password is not set", service=self.service)
        try:
            ok = self._raw("auth.login", [self.config.password], idempotent=True)
        except _RpcError as exc:
            raise ProtocolError(
                f"{self.service}: auth.login failed ({_short(exc.message)})", service=self.service
            ) from None
        if ok is not True:
            raise AuthenticationError(
                f"{self.service}: Web UI password rejected (the Deluge Web UI password, Preferences > Interface; "
                "not the daemon's auth file)",
                service=self.service,
            )
        self._logged_in = True
        self._daemon_ready = False

    def _ensure_daemon(self) -> None:
        connected = self._raw("web.connected", [], idempotent=True)
        if connected is True:
            self._daemon_ready = True
            return
        hosts = self._raw("web.get_hosts", [], idempotent=True)
        if not isinstance(hosts, list) or not hosts:
            raise ServiceUnreachableError(
                f"{self.service}: the Web UI has no daemon configured: add one in its Connection Manager",
                service=self.service,
            )
        tried = 0
        for host in hosts:
            if not isinstance(host, list | tuple) or not host:
                continue
            host_id = host[0]
            try:
                status = self._raw("web.get_host_status", [host_id], idempotent=True)
            except _RpcError:
                status = None
            state = str(status[1]).lower() if isinstance(status, list | tuple) and len(status) > 1 else ""
            if state and state not in ("online", "connected"):
                continue
            tried += 1
            self._raw("web.connect", [host_id], idempotent=True)
            if self._raw("web.connected", [], idempotent=True) is True:
                self._daemon_ready = True
                return
        raise ServiceUnreachableError(
            f"{self.service}: the Web UI is not connected to a daemon and none of {len(hosts)} host(s) "
            f"{'accepted the connection' if tried else 'is online'}: is deluged running? Connect it once in the "
            "Web UI's Connection Manager",
            service=self.service,
        )

    def _call(self, method: str, *params: Any, idempotent: bool = True) -> Any:
        """Authenticated call: lazily log in + connect; one re-login on "Not authenticated"."""
        self._check_config()
        for attempt in (1, 2):
            try:
                if not self._logged_in:
                    self._login()
                if not self._daemon_ready:
                    self._ensure_daemon()
                return self._raw(method, list(params), idempotent=idempotent)
            except _RpcError as exc:
                if exc.code == ERR_NOT_AUTHENTICATED and attempt == 1:
                    log.debug("%s: session expired, logging in again", self.service)
                    self._logged_in = False
                    continue
                if exc.code == ERR_NOT_AUTHENTICATED:
                    raise AuthenticationError(
                        f"{self.service}: not authenticated after re-login", service=self.service
                    ) from None
                if exc.code == ERR_UNKNOWN_METHOD and attempt == 1 and method.split(".")[0] != "web":
                    # daemon connection dropped (remote methods vanish) -> reconnect once
                    self._daemon_ready = False
                    continue
                if exc.code == ERR_UNKNOWN_METHOD:
                    raise ProtocolError(
                        f"{self.service}: method {method} not available "
                        "(Deluge 1.x, or the daemon/plugin is not loaded)",
                        service=self.service,
                    ) from None
                if _looks_not_found(exc.message):
                    raise TorrentNotFoundError(f"{self.service}: torrent not found", service=self.service) from None
                raise ProtocolError(
                    f"{self.service}: {method} failed ({_short(exc.message)})", service=self.service
                ) from None
        raise AuthenticationError(f"{self.service}: not authenticated", service=self.service)  # pragma: no cover

    # ------------------------------------------------------------------------------------------ public
    def version(self) -> str:
        try:
            v = self._call("daemon.get_version")
        except ProtocolError as exc:
            if "not available" in str(exc):
                raise ProtocolError(
                    f"{self.service}: Deluge 1.x is not supported (need 2.x)", service=self.service
                ) from None
            raise
        version = str(v or "").strip()
        major = to_int(version.split(".")[0]) if version else None
        if major is not None and major < 2:
            raise ProtocolError(f"{self.service}: Deluge {version} is not supported (need 2.x)", service=self.service)
        return version or "unknown"

    def connection_notes(self) -> list[str]:
        if "label" in self.plugins():
            return []
        return ["the Label plugin is not enabled, so label/tag actions will fail (Preferences > Plugins > Label)"]

    def plugins(self) -> set[str]:
        if self._plugins is None:
            result = self._call("core.get_enabled_plugins")
            self._plugins = {str(p).lower() for p in result} if isinstance(result, list) else set()
            self._caps = ClientCapabilities(
                categories="label" in self._plugins, tags=False, pause=True, seeding_time=True
            )
        return self._plugins

    def list_torrents(self) -> list[TorrentInfo]:
        """Every torrent in one RPC call; ``files``/``file_sizes`` stay None (see fetch_files)."""
        result = self._call("core.get_torrents_status", {}, LIST_KEYS)
        if not isinstance(result, dict):
            raise ProtocolError(f"{self.service}: unexpected torrent list", service=self.service)
        return [self._parse(str(h), st) for h, st in result.items() if isinstance(st, dict)]

    def fetch_files(self, hashes: Sequence[str]) -> dict[str, TorrentFiles]:
        """File lists for ``hashes``, ``file_chunk`` (<= 100) torrents per RPC call. Unknown hashes are omitted;
        any failed call fails the whole fetch."""
        wanted = [h for h in ensure_hashes(hashes) if HASH_RE.fullmatch(h)]
        out: dict[str, TorrentFiles] = {}
        for i in range(0, len(wanted), self.file_chunk):
            chunk = wanted[i : i + self.file_chunk]
            result = self._call("core.get_torrents_status", {"id": chunk}, ["files"])
            if not isinstance(result, dict):
                raise ProtocolError(f"{self.service}: unexpected file list response", service=self.service)
            for h, st in result.items():
                h = str(h).lower()
                if h not in chunk or not isinstance(st, dict):
                    continue
                files, sizes = _files(st)
                if files is None or sizes is None:
                    raise ProtocolError(f"{self.service}: torrent {h} has no file list", service=self.service)
                out[h] = TorrentFiles(files, sizes)
        return out

    def _parse(self, torrent_hash: str, st: dict[str, Any]) -> TorrentInfo:
        name = str(st.get("name") or torrent_hash)
        save_path = normalize_path(str(st.get("save_path") or "")) or ""
        state_raw = str(st.get("state") or "").lower()
        progress = (to_float(st.get("progress")) or 0.0) / 100.0  # Deluge reports percent
        progress = min(1.0, max(0.0, progress))
        finished = st.get("is_finished") is True
        size = to_int(st.get("total_wanted"))
        if size is None:
            size = to_int(st.get("total_size")) or 0
        ratio = to_float(st.get("ratio"))
        trackers = _trackers(st)
        label = st.get("label")
        return TorrentInfo(
            client_id=self.config.id,
            hash=torrent_hash.lower(),
            name=name,
            save_path=save_path,
            content_path=normalize_path(f"{save_path}/{name}") or name,
            size_bytes=size,
            state=STATES.get(state_raw, TorrentState.UNKNOWN),
            progress=progress,
            is_complete=finished and state_raw not in NOT_COMPLETE_STATES,
            added_at=epoch_to_dt(st.get("time_added")),
            completed_at=epoch_to_dt(st.get("completed_time")),
            seeding_time=seconds(st.get("seeding_time")) if "seeding_time" in st else None,
            ratio=ratio if ratio is not None and ratio >= 0 else None,
            uploaded_bytes=to_int(st.get("total_uploaded")),
            trackers=trackers,
            category=str(label) if isinstance(label, str) and label else None,
            tags=(),
            files=None,
            file_sizes=None,
        )

    def _require(self, h: str) -> None:
        st = self._call("core.get_torrent_status", h, ["hash"])
        if not isinstance(st, dict) or not st:
            raise TorrentNotFoundError(f"{self.service}: torrent {h} not found", service=self.service)

    def remove(self, torrent_hash: str, *, delete_data: bool) -> None:
        h = self._h(torrent_hash)
        self._require(h)
        ok = self._call("core.remove_torrent", h, bool(delete_data), idempotent=False)
        if ok is False:
            raise ProtocolError(f"{self.service}: Deluge refused to remove torrent {h}", service=self.service)

    def pause(self, torrent_hash: str) -> None:
        h = self._h(torrent_hash)
        self._require(h)
        self._call("core.pause_torrent", h, idempotent=False)

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        """Deluge has one label per torrent: label.set_torrent replaces it. Labels are [a-z0-9_-]."""
        h = self._h(torrent_hash)
        label = (tag or "").strip().lower()
        if not label or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in label):
            raise ProtocolError(f"{self.service}: invalid Deluge label (allowed: a-z 0-9 _ -)", service=self.service)
        if "label" not in self.plugins():
            raise ProtocolError(f"{self.service}: Label plugin is not enabled in Deluge", service=self.service)
        self._require(h)
        labels = self._call("label.get_labels")
        if not isinstance(labels, list) or label not in [str(x).lower() for x in labels]:
            try:
                self._call("label.add", label, idempotent=False)
            except ProtocolError as exc:
                if "exists" not in str(exc).lower():
                    raise
        self._call("label.set_torrent", h, label, idempotent=False)


def _trackers(st: dict[str, Any]) -> tuple[str, ...]:
    return unique(sanitize_tracker(t.get("url")) for t in st.get("trackers") or [] if isinstance(t, dict))


def _files(st: dict[str, Any]) -> tuple[tuple[str, ...] | None, tuple[int, ...] | None]:
    files_raw = st.get("files")
    if not isinstance(files_raw, list):
        return None, None
    entries = [f for f in files_raw if isinstance(f, dict)]
    return (
        tuple(normalize_path(str(f.get("path"))) or "" for f in entries),
        tuple(to_int(f.get("size")) or 0 for f in entries),
    )


def _short(message: str) -> str:
    """Remote error text, trimmed. Deluge messages never carry our password; cut anything URL-like anyway."""
    text = " ".join(str(message).split())
    if "://" in text:
        text = text.split("://")[0].rsplit(" ", 1)[0] + " <url removed>"
    return text[:160]


def _looks_not_found(message: str) -> bool:
    m = message.lower()
    return "invalidtorrenterror" in m or "not in session" in m
