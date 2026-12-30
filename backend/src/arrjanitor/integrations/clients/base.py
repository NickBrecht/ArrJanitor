"""Shared pieces of the download-client adapters."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

import httpx

from arrjanitor.contracts.errors import IntegrationError, ProtocolError
from arrjanitor.contracts.models import (
    ClientKind,
    ConnectionTestResult,
    DownloadClientConfig,
    TorrentFiles,
    normalize_path,
)

from ..common import to_int
from ..diagnose import explain
from ..http import BaseUrl, HttpSession, RetryPolicy, parse_base_url

HASH_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
log = logging.getLogger(__name__)


def list_hash(value: Any, *, service: str, row: int) -> str:
    """The info-hash of listing row ``row`` (1-based). A row that cannot be read fails the WHOLE listing: a torrent
    silently left out would stop protecting the data it shares."""
    h = value.strip().lower() if isinstance(value, str) else ""
    if not HASH_RE.fullmatch(h):
        raise bad_row(service, row, "has no valid info-hash")
    return h


def require_fields(row_data: dict[str, Any], text: tuple[str, ...], number: tuple[str, ...], *, service: str, h: str):  # noqa: ANN201
    """Fields the safety rules depend on and that every client fills for every torrent (checked in the sources of Deluge
    2.1.1, qBittorrent 4.6/5.2 and Transmission 4.0), also while it fetches metadata, checks, moves or is in error: a
    row without them is part of a partial reply, so the whole listing fails.

    A magnet without metadata is a normal row: its name is the magnet's display name or the info-hash, its size is
    0 (qBittorrent's total_size -1). The value of a number is therefore not judged here, only that there is one."""
    for key in text:
        if not isinstance(row_data.get(key), str) or not row_data[key]:
            raise ProtocolError(f"{service}: torrent {h} came without '{key}': torrent list unusable", service=service)
    for key in number:
        v = row_data.get(key)
        if isinstance(v, bool) or not isinstance(v, int | float):
            raise ProtocolError(f"{service}: torrent {h} came without '{key}': torrent list unusable", service=service)


def known_size(*values: Any) -> int:
    """The first positive byte count, else 0. ``TorrentInfo.size_bytes == 0`` means unknown: no metadata yet, or every
    file deselected. No torrent with data is 0 bytes long, so a size of 0 must never count as "a different size"."""
    for v in values:
        n = to_int(v)
        if n is not None and n > 0:
            return n
    return 0


def swarm_seeders(value: Any, *, seeding: bool) -> int | None:
    """Seeders of the whole swarm as the tracker counts them, ourselves included. None = unknown: a negative number
    (never announced, or the tracker does not say), or 0 while we are seeding ourselves."""
    n = to_int(value)
    if n is None or n < 0 or (n == 0 and seeding):
        return None
    return n


def bad_row(service: str, row: int, what: str) -> ProtocolError:
    return ProtocolError(f"{service}: entry {row} of the torrent list {what}: torrent list unusable", service=service)


def file_list(raw: Any, name_key: str, size_key: str, *, service: str, h: str) -> TorrentFiles:
    """A torrent's file list as the client reports it: paths relative to the save path (top folder included for
    multi-file torrents, just the file name for single-file ones; separators unified to "/"), and each file's exact
    size in bytes. Names are passed on unchanged otherwise (no Unicode normalisation: matching does that).

    Never raises for bad data, and never reads a bad size as 0 (that would make a large file look like ignorable
    boilerplate). Problems stay on this torrent (SPEC 4.4):
      * a file whose size is missing, negative or not a whole number keeps its name with size ``None`` (unknown);
      * a file without a usable name, or no list at all, makes the whole list unusable: ``TorrentFiles((), (),
        problem=...)``; a file that cannot be placed on disk makes every path check for it unknowable.
      * an empty list is what every client sends while a magnet still fetches its metadata: also a ``problem``
        (the files are unknown, not absent), but a normal one, so it is not logged as a warning.
    One warning per torrent and call names the hash and the file index, never a file name."""
    if not isinstance(raw, list):
        log.warning("%s: torrent %s: no file list in the answer; its file list is unusable", service, h)
        return TorrentFiles((), (), problem=f"{service} reported no file list")
    if not raw:
        log.debug("%s: torrent %s: no files listed (metadata not fetched yet?)", service, h)
        return TorrentFiles((), (), problem=f"{service} lists no files yet (metadata still missing?)")
    names: list[str] = []
    sizes: list[int | None] = []
    unsized: list[int] = []
    for i, entry in enumerate(raw):
        name = entry.get(name_key) if isinstance(entry, dict) else None
        path = normalize_path(name) if isinstance(name, str) else None
        if not path or path == ".":
            log.warning("%s: torrent %s: file %d has no usable name; its file list is unusable", service, h, i + 1)
            return TorrentFiles((), (), problem=f"{service} reported file {i + 1} without a name")
        size = _exact_size(entry.get(size_key))
        if size is None:
            unsized.append(i + 1)
        names.append(path)
        sizes.append(size)
    if unsized:
        log.warning(
            "%s: torrent %s: %d file(s) without a usable size (first: file %d); those sizes are unknown",
            service,
            h,
            len(unsized),
            unsized[0],
        )
    return TorrentFiles(tuple(names), tuple(sizes))


def _exact_size(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


class AdapterBase:
    KIND: ClientKind
    APP_NAME: str
    URL_SUFFIXES: tuple[str, ...] = ()

    def __init__(
        self,
        config: DownloadClientConfig,
        *,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self.service = f"{self.APP_NAME} '{config.name}'"
        self._config_error: IntegrationError | None = None
        try:
            base = parse_base_url(config.url, strip_suffixes=self.URL_SUFFIXES)
        except ProtocolError as exc:
            self._config_error = ProtocolError(f"{self.service}: {exc}", service=self.service)
            base = BaseUrl("http://invalid.invalid", None, None)
        self.base = base
        kwargs: dict[str, Any] = {"sleep": sleep} if sleep is not None else {}
        self._http = HttpSession(
            service=self.service,
            base=base,
            timeout_s=config.timeout_s,
            verify_tls=config.verify_tls,
            headers=self._headers(),
            auth=self._auth(base),
            retry=retry,
            transport=transport,
            **kwargs,
        )

    def _headers(self) -> dict[str, str]:
        return {}

    def _auth(self, base: BaseUrl) -> httpx.Auth | tuple[str, str] | None:
        return None

    @property
    def kind(self) -> ClientKind:
        return self.KIND

    def _check_config(self) -> None:
        if self._config_error is not None:
            raise self._config_error

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> AdapterBase:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def test_connection(self) -> ConnectionTestResult:
        try:
            version = self.version()
            notes = self.connection_notes()
        except IntegrationError as exc:
            msg = explain(self.APP_NAME, exc, base_url=self.base.base, timeout_s=self.config.timeout_s)
            return ConnectionTestResult(ok=False, message=msg)
        msg = f"Connected to {self.APP_NAME} {version}" + "".join(f"; {n}" for n in notes)
        return ConnectionTestResult(ok=True, message=msg, version=version)

    def connection_notes(self) -> list[str]:
        """Non-fatal findings shown after a successful test (e.g. a missing plugin)."""
        return []

    def version(self) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    @staticmethod
    def _h(torrent_hash: str) -> str:
        """The one hash a write may act on: lowercase hex info-hash (40 = v1, 64 = v2), nothing else.

        Guards the client-side wildcards: qBittorrent treats ``hashes=all`` as every torrent and ``a|b`` as two,
        Transmission's ``ids`` accepts "recently-active", and an empty value means "all" in several APIs."""
        h = (torrent_hash or "").strip().lower()
        if not HASH_RE.fullmatch(h):
            raise ProtocolError("refusing to act on an invalid torrent hash (need 40 or 64 hex characters)")
        return h
