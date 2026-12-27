"""qBittorrent WebUI API v2 adapter against the qBittorrent mock."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor.contracts.errors import (
    AuthenticationError,
    ProtocolError,
    ServiceUnreachableError,
    TorrentNotFoundError,
)
from arrjanitor.contracts.models import TorrentState
from arrjanitor_mocks import MockWorld, start_mocks

from .conftest import make_client


def test_connection(mocks) -> None:
    r = make_client(mocks, "qbittorrent").test_connection()
    assert r.ok and r.version == "v5.0.2 (Web API 2.11.2)"


def test_wrong_password(mocks) -> None:
    r = make_client(mocks, "qbittorrent", password="nope-secret").test_connection()
    assert not r.ok and "username or password rejected" in r.message and "nope-secret" not in r.message


def test_ip_ban(mocks) -> None:
    for _ in range(5):
        make_client(mocks, "qbittorrent", password="bad").test_connection()
    r = make_client(mocks, "qbittorrent").test_connection()
    assert not r.ok and "banned" in r.message


def test_list_torrents_fields(mocks) -> None:
    q = make_client(mocks, "qbittorrent")
    ts = {t.name: t for t in q.list_torrents()}
    assert [r["path"] for r in mocks.requests("qbittorrent") if r["path"].startswith("/api/v2/torrents")] == []
    pack = ts["Harbor.Lights.S01.720p-SYNTH"]
    w = mocks.world.clients["qbittorrent"].torrents[0]
    assert pack.hash == w.hash
    assert pack.content_path == "/downloads/complete/Harbor.Lights.S01.720p-SYNTH"
    assert pack.save_path == "/downloads/complete"  # trailing slash from qBittorrent normalised
    assert pack.files is None and pack.file_sizes is None
    files = q.fetch_files([pack.hash.upper(), "0" * 40])
    assert set(files) == {pack.hash}  # unknown hash omitted
    assert files[pack.hash].files == tuple(
        f"Harbor.Lights.S01.720p-SYNTH/Harbor.Lights.S01E0{n}.mkv" for n in (1, 2, 3)
    )
    assert files[pack.hash].sizes == (100, 100, 100)
    assert pack.category == "tv-sonarr" and pack.tags == ("one", "two")
    assert pack.trackers == ("https://tracker.example.org",)  # DHT/PeX/LSD pseudo entries dropped
    assert pack.is_complete and pack.state is TorrentState.SEEDING
    assert pack.seeding_time == timedelta(seconds=w.seeding_time_s) and pack.completed_at == w.completed_at
    single = ts["Single.File.2020.mkv"]
    assert single.content_path == "/downloads/complete/Single.File.2020.mkv"
    assert single.state is TorrentState.PAUSED and single.category is None and single.tags == ()


def test_incomplete_has_no_completion_date(world: MockWorld) -> None:
    world.add_torrent("qbittorrent", "Partial.2024", progress=0.3, state="downloading")
    with start_mocks(world, kinds=("qbittorrent",)) as m:
        t = {t.name: t for t in make_client(m, "qbittorrent").list_torrents()}["Partial.2024"]
    assert not t.is_complete and t.completed_at is None and t.state is TorrentState.DOWNLOADING


@pytest.mark.parametrize("delete_data", [True, False])
def test_remove(mocks, delete_data: bool) -> None:
    q = make_client(mocks, "qbittorrent")
    h = mocks.world.clients["qbittorrent"].torrents[0].hash
    q.remove(h, delete_data=delete_data)
    assert mocks.calls("qbittorrent") == [
        {"method": "torrents/delete", "params": {"hashes": h, "deleteFiles": delete_data}}
    ]
    with pytest.raises(TorrentNotFoundError):
        q.remove(h, delete_data=delete_data)
    assert len(mocks.calls("qbittorrent")) == 1


def test_pause_v5_uses_stop(mocks) -> None:
    q = make_client(mocks, "qbittorrent")
    h = mocks.world.clients["qbittorrent"].torrents[0].hash
    q.pause(h)
    assert mocks.calls("qbittorrent") == [{"method": "torrents/stop", "params": {"hashes": h}}]


def test_pause_v4_falls_back_to_pause(world: MockWorld) -> None:
    c = world.clients["qbittorrent"]
    c.version, c.webapi_version = "v4.6.7", "2.9.3"
    with start_mocks(world, kinds=("qbittorrent",)) as m:
        q = make_client(m, "qbittorrent")
        hs = [t.hash for t in m.world.clients["qbittorrent"].torrents]
        q.pause(hs[0])
        q.pause(hs[1])  # remembered: no second /stop attempt
        reqs = [r["path"] for r in m.requests("qbittorrent") if r["path"].endswith(("/stop", "/pause"))]
        assert reqs == ["/api/v2/torrents/stop", "/api/v2/torrents/pause", "/api/v2/torrents/pause"]
        assert [x["method"] for x in m.calls("qbittorrent")] == ["torrents/pause", "torrents/pause"]
        assert {t.hash: t.state for t in q.list_torrents()}[hs[0]] is TorrentState.PAUSED


def test_add_tag(mocks) -> None:
    q = make_client(mocks, "qbittorrent")
    h = mocks.world.clients["qbittorrent"].torrents[1].hash
    q.add_tag(h, "superseded")
    assert mocks.calls("qbittorrent") == [{"method": "torrents/addTags", "params": {"hashes": h, "tags": "superseded"}}]
    assert {t.hash: t.tags for t in q.list_torrents()}[h] == ("superseded",)
    with pytest.raises(ProtocolError):
        q.add_tag(h, "a,b")
    with pytest.raises(TorrentNotFoundError):
        q.add_tag("f" * 40, "x")


def test_session_expiry_relogin(mocks) -> None:
    q = make_client(mocks, "qbittorrent")
    q.list_torrents()
    mocks.expire_sessions("qbittorrent")
    assert len(q.list_torrents()) == 2
    assert len([r for r in mocks.requests("qbittorrent") if r["path"] == "/api/v2/auth/login"]) == 2


def test_persistent_403_is_auth_error(mocks) -> None:
    q = make_client(mocks, "qbittorrent")
    q.list_torrents()
    mocks.set_fault("qbittorrent", "auth", ["/api/v2/sync/maindata"])
    with pytest.raises(AuthenticationError):
        q.list_torrents()


@pytest.mark.parametrize(
    ("mode", "exc"), [("http500", ProtocolError), ("bad_json", ProtocolError), ("timeout", ServiceUnreachableError)]
)
def test_transport_faults(mocks, mode: str, exc: type[Exception]) -> None:
    mocks.set_fault("qbittorrent", mode, ["/api/v2/sync/maindata"], delay_s=1.0)
    with pytest.raises(exc):
        make_client(mocks, "qbittorrent", timeout_s=0.2).list_torrents()


def test_not_qbittorrent(mocks) -> None:
    r = make_client(mocks, "qbittorrent", url=mocks.url("sonarr")).test_connection()
    assert not r.ok
