"""Deluge 2.x adapter against the Deluge mock."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor.contracts.download_client import DownloadClientAdapter
from arrjanitor.contracts.errors import (
    AuthenticationError,
    ProtocolError,
    ServiceUnreachableError,
    TorrentNotFoundError,
)
from arrjanitor.contracts.models import TorrentState
from arrjanitor_mocks import MockWorld, start_mocks

from .conftest import make_client


def test_connect_flow_and_version(mocks) -> None:
    assert mocks.world.clients["deluge"].daemon_connected is False
    d = make_client(mocks, "deluge")
    assert isinstance(d, DownloadClientAdapter)
    r = d.test_connection()
    assert r.ok and r.version == "2.1.1"
    rpc = [x["rpc"] for x in mocks.requests("deluge") if x["path"] == "/json"]
    assert rpc[:2] == ["auth.login", "web.connected"]
    assert "web.connect" in rpc and rpc[-2:] == ["daemon.get_version", "core.get_enabled_plugins"]
    assert mocks.world.clients["deluge"].daemon_connected is True


def test_wrong_password(mocks) -> None:
    d = make_client(mocks, "deluge", password="not-the-password")
    r = d.test_connection()
    assert not r.ok and "password rejected" in r.message and "not-the-password" not in r.message
    with pytest.raises(AuthenticationError):
        d.list_torrents()


def test_missing_password(mocks) -> None:
    with pytest.raises(AuthenticationError):
        make_client(mocks, "deluge", password=None).list_torrents()


def test_list_torrents_fields(mocks) -> None:
    ts = {t.name: t for t in make_client(mocks, "deluge").list_torrents()}
    a = ts["Paper.Lanterns.2019.720p.WEB-DL-SYNTH"]
    w = mocks.world.clients["deluge"].torrents[0]
    assert a.hash == w.hash and a.client_id == 7
    assert a.save_path == "/downloads/complete"
    assert a.content_path == "/downloads/complete/Paper.Lanterns.2019.720p.WEB-DL-SYNTH"
    assert a.files is None and a.file_sizes is None  # two-phase: fetch_files
    assert a.state is TorrentState.SEEDING and a.progress == 1.0 and a.is_complete
    assert a.ratio == 1.25 and a.category == "radarr" and a.tags == ()
    assert a.seeding_time == timedelta(seconds=w.seeding_time_s) and a.completed_at == w.completed_at
    assert a.added_at == w.added_at and a.size_bytes == w.size and a.uploaded_bytes == w.uploaded
    assert a.trackers == ("https://tracker.example.org",)
    b = ts["Paper.Lanterns.2019.1080p.BluRay-SYNTH.mkv"]
    assert b.progress == 0.5 and not b.is_complete and b.state is TorrentState.DOWNLOADING
    assert b.ratio is None and b.completed_at is None  # -1 / 0 sentinels
    assert b.content_path == "/downloads/complete/Paper.Lanterns.2019.1080p.BluRay-SYNTH.mkv"


def test_label_plugin_disabled(world: MockWorld) -> None:
    world.clients["deluge"].plugins = []
    with start_mocks(world, kinds=("deluge",)) as m:
        d = make_client(m, "deluge")
        assert all(t.category is None for t in d.list_torrents())
        h = m.world.clients["deluge"].torrents[0].hash
        with pytest.raises(ProtocolError) as e:
            d.add_tag(h, "superseded")
        assert "Label plugin" in str(e.value)
        assert not d.capabilities.categories
        assert m.calls("deluge") == []


@pytest.mark.parametrize("delete_data", [True, False])
def test_remove(mocks, delete_data: bool) -> None:
    d = make_client(mocks, "deluge")
    h = mocks.world.clients["deluge"].torrents[0].hash
    d.remove(h.upper(), delete_data=delete_data)
    assert mocks.calls("deluge") == [{"method": "core.remove_torrent", "params": [h, delete_data]}]
    assert h not in {t.hash for t in d.list_torrents()}
    with pytest.raises(TorrentNotFoundError):
        d.remove(h, delete_data=delete_data)
    assert len(mocks.calls("deluge")) == 1  # existence checked first, no second remove sent


def test_pause_and_not_found(mocks) -> None:
    d = make_client(mocks, "deluge")
    h = mocks.world.clients["deluge"].torrents[0].hash
    d.pause(h)
    assert mocks.calls("deluge") == [{"method": "core.pause_torrent", "params": [h]}]
    assert {t.hash: t.state for t in d.list_torrents()}[h] is TorrentState.PAUSED
    with pytest.raises(TorrentNotFoundError):
        d.pause("0" * 40)


def test_add_tag_creates_label_then_sets(mocks) -> None:
    d = make_client(mocks, "deluge")
    h = mocks.world.clients["deluge"].torrents[0].hash
    d.add_tag(h, "Superseded")
    assert mocks.calls("deluge") == [
        {"method": "label.add", "params": ["superseded"]},
        {"method": "label.set_torrent", "params": [h, "superseded"]},
    ]
    d.add_tag(h, "superseded")  # label exists now: no second label.add
    assert [c["method"] for c in mocks.calls("deluge")][-1] == "label.set_torrent"
    assert len(mocks.calls("deluge")) == 3
    assert {t.hash: t.category for t in d.list_torrents()}[h] == "superseded"


@pytest.mark.parametrize("bad", ["has space", "ünï", "", "a/b"])
def test_add_tag_invalid_label(mocks, bad: str) -> None:
    d = make_client(mocks, "deluge")
    with pytest.raises(ProtocolError):
        d.add_tag(mocks.world.clients["deluge"].torrents[0].hash, bad)
    assert mocks.calls("deluge") == []


def test_session_expiry_relogin(mocks) -> None:
    d = make_client(mocks, "deluge")
    d.list_torrents()
    mocks.expire_sessions("deluge")
    assert len(d.list_torrents()) == 2
    logins = [x for x in mocks.requests("deluge") if x["rpc"] == "auth.login"]
    assert len(logins) == 2


def test_daemon_disconnect_reconnects(mocks) -> None:
    d = make_client(mocks, "deluge")
    d.list_torrents()
    mocks.world.clients["deluge"].daemon_connected = False
    assert len(d.list_torrents()) == 2


def test_daemon_offline(world: MockWorld) -> None:
    with start_mocks(world, kinds=("deluge",)) as m:
        from arrjanitor_mocks import deluge_app

        orig = deluge_app.dispatch

        def offline(hub, name, c, method, params, sid, cookies, *, auth_fault):  # noqa: ANN001, ANN202
            if method == "web.get_host_status":
                return [deluge_app.HOST_ID, "Offline", ""]
            return orig(hub, name, c, method, params, sid, cookies, auth_fault=auth_fault)

        deluge_app.dispatch = offline
        try:
            r = make_client(m, "deluge").test_connection()
        finally:
            deluge_app.dispatch = orig
    assert not r.ok and "not connected to a daemon" in r.message


def test_auth_fault_after_login(mocks) -> None:
    d = make_client(mocks, "deluge")
    d.list_torrents()
    mocks.set_fault("deluge", "auth", ["core.get_torrents_status"])
    with pytest.raises(AuthenticationError):
        d.list_torrents()


def test_deluge_1x_rejected(world: MockWorld) -> None:
    with start_mocks(world, kinds=("deluge",)) as m:
        from arrjanitor_mocks import deluge_app

        orig = deluge_app.dispatch

        def old(hub, name, c, method, params, sid, cookies, *, auth_fault):  # noqa: ANN001, ANN202
            if method == "daemon.get_version":
                raise deluge_app.RpcError(2, "Unknown method")
            return orig(hub, name, c, method, params, sid, cookies, auth_fault=auth_fault)

        deluge_app.dispatch = old
        try:
            r = make_client(m, "deluge").test_connection()
        finally:
            deluge_app.dispatch = orig
    assert not r.ok and "1.x" in r.message


@pytest.mark.parametrize(
    ("mode", "exc", "text"),
    [
        ("http500", ProtocolError, "HTTP 500"),
        ("bad_json", ProtocolError, "invalid JSON"),
        ("timeout", ServiceUnreachableError, "timed out"),
    ],
)
def test_transport_faults(mocks, mode: str, exc: type[Exception], text: str) -> None:
    d = make_client(mocks, "deluge", timeout_s=0.2)
    d.test_connection()
    mocks.set_fault("deluge", mode, ["core.get_torrents_status"], delay_s=1.0)
    with pytest.raises(exc) as e:
        d.list_torrents()
    assert text in str(e.value)


def test_mutation_not_retried_on_timeout(mocks) -> None:
    d = make_client(mocks, "deluge", timeout_s=0.3)
    h = mocks.world.clients["deluge"].torrents[0].hash
    d.list_torrents()
    mocks.set_fault("deluge", "timeout", ["core.remove_torrent"], delay_s=1.0)
    with pytest.raises(ServiceUnreachableError):
        d.remove(h, delete_data=True)
    sent = [r for r in mocks.requests("deluge") if r["rpc"] == "core.remove_torrent"]
    assert len(sent) == 1  # sent once, never blindly resent after a read timeout


def test_url_with_json_suffix_and_base(world: MockWorld) -> None:
    with start_mocks(world, kinds=("deluge",), url_bases={"deluge": "/deluge"}) as m:
        assert make_client(m, "deluge", url=m.url("deluge") + "/json").test_connection().ok
        assert make_client(m, "deluge").test_connection().ok
