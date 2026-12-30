"""Factories used by the API layer. Owned by Integrations; signatures fixed by SPEC section 4."""

from __future__ import annotations

from typing import TYPE_CHECKING

from arrjanitor.contracts.arr import ArrClient
from arrjanitor.contracts.download_client import DownloadClientAdapter
from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.contracts.media_server import MediaServerClient
from arrjanitor.contracts.models import (
    ArrInstanceConfig,
    ArrKind,
    ClientKind,
    DownloadClientConfig,
    MediaServerConfig,
    MediaServerKind,
)

from .arr import RadarrClient, SonarrClient
from .clients import DelugeAdapter, QBittorrentAdapter, TransmissionAdapter
from .media import PlexClient

if TYPE_CHECKING:
    from arrjanitor.contracts.events import LogSink, LogTargetConfig
    from arrjanitor.contracts.history_store import HistoryStateStore
    from arrjanitor.contracts.prowlarr import ProwlarrClient, ProwlarrConfig


def make_arr_client(config: ArrInstanceConfig, *, history_store: HistoryStateStore | None = None) -> ArrClient:
    """``history_store`` (contracts.history_store) persists the incremental-history state across restarts;
    None = in-process cache only."""
    kind = ArrKind(config.kind)
    if kind is ArrKind.SONARR:
        return SonarrClient(config, history_store=history_store)
    if kind is ArrKind.RADARR:
        return RadarrClient(config, history_store=history_store)
    raise ProtocolError(f"unsupported arr kind {kind}")  # pragma: no cover


def make_download_client(config: DownloadClientConfig) -> DownloadClientAdapter:
    kind = ClientKind(config.kind)
    if kind is ClientKind.DELUGE:
        return DelugeAdapter(config)
    if kind is ClientKind.QBITTORRENT:
        return QBittorrentAdapter(config)
    if kind is ClientKind.TRANSMISSION:
        return TransmissionAdapter(config)
    raise ProtocolError(f"unsupported download client kind {kind}")  # pragma: no cover


def make_media_server_client(config: MediaServerConfig) -> MediaServerClient:
    try:
        kind = MediaServerKind(config.kind)
    except ValueError:
        raise ProtocolError(f"unsupported media server kind {config.kind!r}") from None
    if kind is MediaServerKind.PLEX:
        return PlexClient(config)
    raise ProtocolError(f"unsupported media server kind {kind}")  # pragma: no cover


def make_prowlarr_client(config: ProwlarrConfig) -> ProwlarrClient:
    raise NotImplementedError("SPEC 5.9")


def make_log_sink(config: LogTargetConfig) -> LogSink:
    raise NotImplementedError("SPEC 11.1")
