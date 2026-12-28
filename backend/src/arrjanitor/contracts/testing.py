"""In-memory fakes of the contracts for unit tests. Change them together with the contracts they fake.

client = FakeDownloadClient(config, torrents=[...])
client.remove("abc", delete_data=True)
assert client.calls == [("remove", "abc", {"delete_data": True})]
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from .errors import IntegrationError, TorrentNotFoundError
from .models import (
    ArrHistoryEvent,
    ArrInstanceConfig,
    ArrKind,
    ArrSnapshot,
    ClientCapabilities,
    ClientKind,
    ConnectionTestResult,
    DownloadClientConfig,
    LibraryItem,
    MediaRef,
    MediaServerConfig,
    MediaServerFile,
    MediaServerKind,
    TorrentFiles,
    TorrentInfo,
    TrackerReport,
)


class FakeArrClient:
    def __init__(
        self,
        config: ArrInstanceConfig,
        *,
        events: Iterable[ArrHistoryEvent] = (),
        library: Mapping[MediaRef, LibraryItem] | None = None,
        queue: Iterable[str] = (),
        fail_with: IntegrationError | None = None,
    ) -> None:
        self.config = config
        self.events = list(events)
        self.library = dict(library or {})
        self.queue = frozenset(h.lower() for h in queue)
        self.fail_with = fail_with

    @property
    def kind(self) -> ArrKind:
        return self.config.kind

    def _check(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    def test_connection(self) -> ConnectionTestResult:
        if self.fail_with is not None:
            return ConnectionTestResult(ok=False, message=str(self.fail_with))
        return ConnectionTestResult(ok=True, message="ok", version="fake")

    def fetch_history(self) -> list[ArrHistoryEvent]:
        self._check()
        return list(self.events)

    def fetch_library(self) -> Mapping[MediaRef, LibraryItem]:
        self._check()
        return dict(self.library)

    def fetch_queue_download_ids(self) -> frozenset[str]:
        self._check()
        return self.queue

    def close(self) -> None:
        self.closed = True

    def snapshot(self) -> ArrSnapshot:
        return ArrSnapshot(
            instance_id=self.config.id,
            kind=self.config.kind,
            name=self.config.name,
            fetched_at=datetime.now(UTC),
            events=tuple(self.fetch_history()),
            library=self.fetch_library(),
            queue_download_ids=self.fetch_queue_download_ids(),
        )


class FakeDownloadClient:
    """Mutating calls are recorded in ``calls`` and applied to ``torrents``."""

    def __init__(
        self,
        config: DownloadClientConfig,
        *,
        torrents: Iterable[TorrentInfo] = (),
        capabilities: ClientCapabilities | None = None,
        fail_with: IntegrationError | None = None,
        fail_on: Mapping[str, IntegrationError] | None = None,
        lazy_files: bool = False,
    ) -> None:
        """``lazy_files=True`` behaves like the real adapters: ``list_torrents`` returns files=None and
        ``fetch_files`` returns the lists (calls recorded in ``fetch_calls``, not in ``calls``)."""
        self.config = config
        self.lazy_files = lazy_files
        self.fetch_calls: list[tuple[str, ...]] = []
        self.tracker_calls: list[tuple[str, ...]] = []
        self.ignore_remove: set[str] = set()  # hashes whose removal is accepted but not done (SPEC 7 step 6)
        self.fetch_fail_with: IntegrationError | None = None
        self.fetch_omit: set[str] = set()  # hashes fetch_files silently leaves out (SPEC 4.4 hole 2 tests)
        self.torrents: dict[str, TorrentInfo] = {t.hash: t for t in torrents}
        self._caps = capabilities or ClientCapabilities(categories=True, tags=True)
        self.fail_with = fail_with  # raised by every call
        self.fail_on = dict(fail_on or {})  # hash -> error raised by mutating calls on that hash
        self.calls: list[tuple[str, str, dict[str, object]]] = []

    @property
    def kind(self) -> ClientKind:
        return self.config.kind

    @property
    def capabilities(self) -> ClientCapabilities:
        return self._caps

    def _check(self, torrent_hash: str | None = None) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        if torrent_hash is not None:
            if torrent_hash in self.fail_on:
                raise self.fail_on[torrent_hash]
            if torrent_hash not in self.torrents:
                raise TorrentNotFoundError(f"torrent {torrent_hash} not found", service=self.config.name)

    def test_connection(self) -> ConnectionTestResult:
        if self.fail_with is not None:
            return ConnectionTestResult(ok=False, message=str(self.fail_with))
        return ConnectionTestResult(ok=True, message="ok", version="fake")

    def list_torrents(self) -> list[TorrentInfo]:
        self._check()
        if self.lazy_files:
            return [replace(t, files=None, file_sizes=None, file_list_problem=None) for t in self.torrents.values()]
        return list(self.torrents.values())

    def fetch_files(self, hashes: Sequence[str]) -> dict[str, TorrentFiles]:
        self._check()
        self.fetch_calls.append(tuple(hashes))
        if self.fetch_fail_with is not None:
            raise self.fetch_fail_with
        out: dict[str, TorrentFiles] = {}
        for h in hashes:
            t = self.torrents.get(h)
            if t is None or h in self.fetch_omit:
                continue
            if t.file_list_problem:  # the fake's torrent carries the problem the real client would cause
                out[h] = TorrentFiles((), (), t.file_list_problem)
            elif t.files is not None and t.file_sizes is not None:
                out[h] = TorrentFiles(tuple(t.files), tuple(t.file_sizes))
            else:  # a torrent built without files: the client reports an empty list
                out[h] = TorrentFiles((), ())
        return out

    def fetch_trackers(self, hashes: Sequence[str]) -> dict[str, TrackerReport]:
        self._check()
        self.tracker_calls.append(tuple(hashes))
        return {
            h: TrackerReport(t.tracker_status or (), t.tracker_count)
            for h in hashes
            if (t := self.torrents.get(h)) is not None
        }

    def remove(self, torrent_hash: str, *, delete_data: bool) -> None:
        self.calls.append(("remove", torrent_hash, {"delete_data": delete_data}))
        self._check(torrent_hash)
        if torrent_hash not in self.ignore_remove:
            del self.torrents[torrent_hash]

    def pause(self, torrent_hash: str) -> None:
        self.calls.append(("pause", torrent_hash, {}))
        self._check(torrent_hash)

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        self.calls.append(("add_tag", torrent_hash, {"tag": tag}))
        self._check(torrent_hash)

    def close(self) -> None:
        pass


class FakeMediaServerClient:
    def __init__(
        self,
        config: MediaServerConfig,
        *,
        files: Iterable[MediaServerFile] = (),
        fail_with: IntegrationError | None = None,
    ) -> None:
        self.config = config
        self.files = list(files)
        self.fail_with = fail_with
        self.closed = False

    @property
    def kind(self) -> MediaServerKind:
        return self.config.kind

    def test_connection(self) -> ConnectionTestResult:
        if self.fail_with is not None:
            return ConnectionTestResult(ok=False, message=str(self.fail_with))
        return ConnectionTestResult(ok=True, message="ok", version="fake")

    def list_files(self) -> list[MediaServerFile]:
        if self.fail_with is not None:
            raise self.fail_with
        return list(self.files)

    def close(self) -> None:
        self.closed = True
