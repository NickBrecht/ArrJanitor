from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.arr import ArrClient
from arrjanitor.contracts.download_client import DownloadClientAdapter, ensure_hashes
from arrjanitor.contracts.engine import EngineProtocol
from arrjanitor.contracts.errors import TorrentNotFoundError
from arrjanitor.contracts.models import (
    ArrInstanceConfig,
    ArrKind,
    ClientKind,
    DownloadClientConfig,
    TorrentInfo,
    TorrentState,
    normalize_hash,
    normalize_path,
)
from arrjanitor.contracts.testing import FakeArrClient, FakeDownloadClient


def _torrent(h: str) -> TorrentInfo:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return TorrentInfo(
        client_id=1,
        hash=h,
        name="x",
        save_path="/d",
        content_path="/d/x",
        size_bytes=10,
        state=TorrentState.SEEDING,
        progress=1.0,
        is_complete=True,
        added_at=now,
        completed_at=now,
        seeding_time=timedelta(hours=1),
        ratio=1.0,
        uploaded_bytes=10,
        trackers=(),
        category=None,
    )


def test_fakes_satisfy_protocols() -> None:
    arr = FakeArrClient(ArrInstanceConfig(1, "tv", ArrKind.SONARR, "http://127.0.0.1:1", "k"))
    dc = FakeDownloadClient(DownloadClientConfig(1, "d", ClientKind.DELUGE, "http://127.0.0.1:2"))
    assert isinstance(arr, ArrClient)
    assert isinstance(dc, DownloadClientAdapter)


def test_fake_client_records_and_applies() -> None:
    dc = FakeDownloadClient(
        DownloadClientConfig(1, "d", ClientKind.DELUGE, "http://127.0.0.1:2"), torrents=[_torrent("ab")]
    )
    dc.remove("ab", delete_data=True)
    assert dc.calls == [("remove", "ab", {"delete_data": True})]
    assert dc.list_torrents() == []
    with pytest.raises(TorrentNotFoundError):
        dc.pause("ab")


def test_secrets_not_in_repr() -> None:
    c = ArrInstanceConfig(1, "tv", ArrKind.SONARR, "http://127.0.0.1:1", "topsecret")
    d = DownloadClientConfig(1, "d", ClientKind.DELUGE, "http://127.0.0.1:2", password="pw-secret")
    assert "topsecret" not in repr(c) and "pw-secret" not in repr(d)


def test_normalizers() -> None:
    assert normalize_hash(" ABCdef ") == "abcdef"
    assert normalize_hash("") is None
    assert normalize_path("/data//tv/Show/") == "/data/tv/Show"
    assert normalize_path("C:\\x\\y") == "C:/x/y"
    assert ensure_hashes(["A", "a", "b"]) == ["a", "b"]


def test_engine_module_matches_protocol() -> None:
    for name in ("detect", "evaluate", "plan", "execute"):
        expected = list(inspect.signature(getattr(EngineProtocol, name)).parameters)[1:]  # drop self
        actual = list(inspect.signature(getattr(engine, name)).parameters)
        assert actual == expected, name
