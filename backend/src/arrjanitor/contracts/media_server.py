"""MediaServerClient protocol (Plex first; Jellyfin/Emby later). Implemented by Integrations in
``arrjanitor.integrations.media`` with factory
``arrjanitor.integrations.factory.make_media_server_client(config: MediaServerConfig) -> MediaServerClient``.

Synchronous, raises only ``contracts.errors`` exceptions, never logs or embeds the token (header only), and never
follows redirects. Read-only: ArrJanitor never changes anything on a media server.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .models import ConnectionTestResult, MediaServerConfig, MediaServerFile, MediaServerKind


@runtime_checkable
class MediaServerClient(Protocol):
    config: MediaServerConfig

    @property
    def kind(self) -> MediaServerKind: ...

    def test_connection(self) -> ConnectionTestResult:
        """Must exercise the token: GET /library/sections (not only /identity). Never raises.
        Message on success names the server version and the number of movie/show libraries."""
        ...

    def list_files(self) -> list[MediaServerFile]:
        """Every file of every movie and episode in every movie/show library.

        Plex: GET /library/sections -> Directory[type in (movie, show)]; per section
        GET /library/sections/{key}/all?type=1 (movie sections) or ?type=4 (show sections: episodes), paged with
        X-Plex-Container-Start / X-Plex-Container-Size (page 1000) until offset+size >= totalSize, header
        Accept: application/json. One MediaServerFile per Metadata[].Media[].Part[] (multiple versions = multiple
        files): path = normalize_path(Part.file), size_bytes = Part.size. Must stay fast for 50k+ items (no
        per-item requests). A section that fails mid-listing fails the whole call (no partial listings).
        """
        ...

    def close(self) -> None: ...
