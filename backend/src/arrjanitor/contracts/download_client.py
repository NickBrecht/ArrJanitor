"""DownloadClientAdapter protocol: Deluge 2.x, qBittorrent (WebUI API v2), Transmission (RPC).

Implemented by Integrations in ``arrjanitor.integrations.clients``. Factory:
``arrjanitor.integrations.factory.make_download_client(config: DownloadClientConfig) -> DownloadClientAdapter``.

Rules for every adapter:
- synchronous; raise only ``contracts.errors`` exceptions (never httpx/json errors);
- lazily log in, re-login once on session expiry, then fail with AuthenticationError;
- every mutating call takes a list of hashes and is idempotent; a hash that is not present raises
  TorrentNotFoundError (single hash) — batch callers pass one hash at a time;
- never log tracker URLs, cookies or passwords.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from .models import (
    ClientCapabilities,
    ClientKind,
    ConnectionTestResult,
    DownloadClientConfig,
    TorrentFiles,
    TorrentInfo,
    TrackerReport,
)

FILE_FETCH_MAX_HASHES = 100  # runner never passes more hashes to one fetch_files call


@runtime_checkable
class DownloadClientAdapter(Protocol):
    config: DownloadClientConfig

    @property
    def kind(self) -> ClientKind: ...

    @property
    def capabilities(self) -> ClientCapabilities: ...

    def test_connection(self) -> ConnectionTestResult:
        """Log in and read the version. Never raises."""
        ...

    def list_torrents(self) -> list[TorrentInfo]:
        """All torrents, cheap: ONE listing request (qBit/Transmission/Deluge), every field filled EXCEPT
        ``files``/``file_sizes``, which must stay None. Never request per-torrent file lists here: a real Deluge
        with ~3,600 torrents chokes on ``files`` for all of them (SPEC 4.4).

        A torrent the client returned but the adapter cannot read raises ``ProtocolError``: a list is complete or
        it is an error, never shortened (SPEC 4.6).

        ``tracker_status``/``tracker_count`` (SPEC 5.7 U1) are filled when the listing request carries them (Deluge,
        Transmission). Where it does not (qBittorrent): () when it says that no tracker reports an error, else None,
        which makes the runner ask ``TrackerStatusReader.fetch_trackers``. qBittorrent's ``tracker`` field is the last
        tracker that ever worked and proves nothing."""
        ...

    def fetch_files(self, hashes: Sequence[str]) -> dict[str, TorrentFiles]:
        """File lists for the given hashes only (SPEC 4.4, phase 2). The runner warms a persistent cache for
        every torrent in sequential calls of at most ``FILE_FETCH_MAX_HASHES`` hashes (setting
        ``file_fetch_batch_size``, default 100) with a pause between calls and a per-run budget, and refetches
        planned torrents and their sharers right before acting. Every requested hash the client still has must
        be in the answer (a missing one fails the run). Adapters batch internally: Deluge
        ``core.get_torrents_status({"id": batch}, ["files"])`` and Transmission
        ``torrent-get ids=batch fields=[hashString, files]`` with <= 100 hashes per request; qBittorrent one
        ``/api/v2/torrents/files?hash=`` per hash. Paths normalised and relative to
        save_path, exactly as ``TorrentInfo.files`` was. Hashes the client does not have are omitted (no error).
        Any request failure raises a ``contracts.errors`` exception for the whole call: no partial result."""
        ...

    def remove(self, torrent_hash: str, *, delete_data: bool) -> None:
        """Deluge core.remove_torrent(hash, delete_data); qBit /api/v2/torrents/delete deleteFiles;
        Transmission torrent-remove delete-local-data."""
        ...

    def pause(self, torrent_hash: str) -> None:
        """Deluge core.pause_torrent; qBit /api/v2/torrents/stop (v5) or /pause (v4); Transmission torrent-stop."""
        ...

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        """Mark a torrent. Deluge: label.set_torrent (create label first if missing; replaces the single
        label); qBit: /api/v2/torrents/addTags; Transmission: torrent-set labels (append)."""
        ...

    def close(self) -> None:
        """Release the HTTP session."""
        ...


@runtime_checkable
class TrackerStatusReader(Protocol):
    """Optional: adapters whose listing leaves ``tracker_status`` None for some torrents (qBittorrent). SPEC 5.7 U1."""

    def fetch_trackers(self, hashes: Sequence[str]) -> dict[str, TrackerReport]:
        """Tracker states of the given torrents, messages sanitised with
        ``contracts.tracker_messages.sanitize_tracker_message``. Called only while ``clean_unregistered`` is on, for
        torrents whose ``tracker_status`` is None and again right before acting; at most ``FILE_FETCH_MAX_HASHES``
        hashes per call. Unknown hashes are omitted; any request failure raises for the whole call."""
        ...


@runtime_checkable
class DaemonIdentifier(Protocol):
    """Optional: adapters behind which the daemon can change (Deluge Web UI). SPEC 4.6."""

    def daemon_identity(self) -> str | None:
        """Stable name of the daemon answering now, None when the client cannot tell (never a guess)."""
        ...


def ensure_hashes(hashes: Sequence[str]) -> list[str]:
    """Helper for adapters: lowercase + strip + de-duplicate, preserving order."""
    seen: dict[str, None] = {}
    for h in hashes:
        seen.setdefault(h.strip().lower(), None)
    return list(seen)
