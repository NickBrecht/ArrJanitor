"""Transmission RPC adapter against the Transmission mock."""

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


def test_handshake_and_version(mocks) -> None:
    t = make_client(mocks, "transmission")
    r = t.test_connection()
    assert r.ok and r.version == "4.0.6 (38c164933e) (RPC 17)"
    first = [x for x in mocks.requests("transmission") if x["path"] == "/transmission/rpc"]
    assert len(first) == 2  # 409 handshake, then the real call


def test_session_id_rotation(mocks) -> None:
    t = make_client(mocks, "transmission")
    t.list_torrents()
    assert mocks.control("transmission", "POST", "/rotate_session_id").status_code == 200
    assert len(t.list_torrents()) == 2


def test_wrong_password(mocks) -> None:
    r = make_client(mocks, "transmission", password="bad-secret").test_connection()
    assert not r.ok and "401" in r.message and "bad-secret" not in r.message
    with pytest.raises(AuthenticationError):
        make_client(mocks, "transmission", username=None, password=None).list_torrents()


@pytest.mark.parametrize("suffix", ["", "/", "/transmission", "/transmission/rpc", "/transmission/rpc/"])
def test_url_variants(mocks, suffix: str) -> None:
    assert make_client(mocks, "transmission", url=mocks.url("transmission") + suffix).test_connection().ok


def test_credentials_in_url(mocks) -> None:
    url = mocks.url("transmission").replace("http://", "http://mock:mock-transmission@")
    assert make_client(mocks, "transmission", url=url, username=None, password=None).test_connection().ok


def test_list_torrents_fields(mocks) -> None:
    tr = make_client(mocks, "transmission")
    ts = {t.name: t for t in tr.list_torrents()}
    a = ts["Open.Movie.2008.1080p.mkv"]
    w = mocks.world.clients["transmission"].torrents[0]
    assert a.hash == w.hash and a.content_path == "/downloads/complete/Open.Movie.2008.1080p.mkv"
    assert a.tags == ("open",) and a.category is None and a.ratio is None
    assert a.seeding_time == timedelta(hours=5) and a.is_complete and a.state is TorrentState.SEEDING
    assert a.files is None and a.trackers == ("https://tracker.example.org",)
    b = ts["Half.Done.2021"]
    assert not b.is_complete and b.progress == 0.5 and b.completed_at is None
    files = tr.fetch_files([a.hash, b.hash, "f" * 40])
    assert set(files) == {a.hash, b.hash}
    assert files[a.hash].files == ("Open.Movie.2008.1080p.mkv",) and files[a.hash].sizes == (w.size,)
    assert files[b.hash].files == ("Half.Done.2021/Half.Done.2021.mkv",)
    assert files[b.hash].sizes == (2_000_000_000,)


@pytest.mark.parametrize("delete_data", [True, False])
def test_remove(mocks, delete_data: bool) -> None:
    t = make_client(mocks, "transmission")
    h = mocks.world.clients["transmission"].torrents[0].hash
    t.remove(h, delete_data=delete_data)
    assert mocks.calls("transmission") == [
        {"method": "torrent-remove", "params": {"ids": [h], "delete-local-data": delete_data}}
    ]
    with pytest.raises(TorrentNotFoundError):
        t.remove(h, delete_data=delete_data)
    assert len(mocks.calls("transmission")) == 1


def test_pause(mocks) -> None:
    t = make_client(mocks, "transmission")
    h = mocks.world.clients["transmission"].torrents[0].hash
    t.pause(h)
    assert mocks.calls("transmission") == [{"method": "torrent-stop", "params": {"ids": [h]}}]
    assert {x.hash: x.state for x in t.list_torrents()}[h] is TorrentState.PAUSED


def test_add_tag_appends(mocks) -> None:
    t = make_client(mocks, "transmission")
    h = mocks.world.clients["transmission"].torrents[0].hash
    t.add_tag(h, "superseded")
    t.add_tag(h, "superseded")  # idempotent
    assert mocks.calls("transmission") == [
        {"method": "torrent-set", "params": {"ids": [h], "labels": ["open", "superseded"]}}
    ]
    with pytest.raises(ProtocolError):
        t.add_tag(h, "a,b")


def test_labels_need_rpc_16(world: MockWorld) -> None:
    world.clients["transmission"].rpc_version = 15
    with start_mocks(world, kinds=("transmission",)) as m:
        t = make_client(m, "transmission")
        assert all(x.tags == () for x in t.list_torrents())
        with pytest.raises(ProtocolError) as e:
            t.add_tag(m.world.clients["transmission"].torrents[0].hash, "x")
        assert "3.0" in str(e.value) and not t.capabilities.tags
        assert m.calls("transmission") == []


def test_rpc_error_result(mocks) -> None:
    t = make_client(mocks, "transmission")
    with pytest.raises(ProtocolError) as e:
        t._rpc_call("no-such-method")
    assert "not recognized" in str(e.value)


@pytest.mark.parametrize(
    ("mode", "exc"), [("http500", ProtocolError), ("bad_json", ProtocolError), ("timeout", ServiceUnreachableError)]
)
def test_transport_faults(mocks, mode: str, exc: type[Exception]) -> None:
    mocks.set_fault("transmission", mode, ["torrent-get"], delay_s=1.0)
    with pytest.raises(exc):
        make_client(mocks, "transmission", timeout_s=0.2).list_torrents()


def test_infinite_ratio_is_unknown(world: MockWorld) -> None:
    world.clients["transmission"].torrents[0].ratio = None
    with start_mocks(world, kinds=("transmission",)) as m:
        t = make_client(m, "transmission")
        parsed = t._parse(
            {"hashString": "AB", "name": "x", "uploadRatio": -2, "percentDone": 1, "leftUntilDone": 0, "status": 6}
        )
    assert parsed.ratio is None and parsed.hash == "ab"
