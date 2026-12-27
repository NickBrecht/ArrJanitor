"""No secret (API key, password, passkey) in exceptions, results or logs; factory wiring."""

from __future__ import annotations

import logging

import pytest

from arrjanitor.contracts.arr import ArrClient
from arrjanitor.contracts.download_client import DownloadClientAdapter
from arrjanitor.contracts.errors import IntegrationError
from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind, ClientKind, DownloadClientConfig
from arrjanitor.integrations import factory
from arrjanitor.integrations.arr import RadarrClient, SonarrClient
from arrjanitor.integrations.clients import DelugeAdapter, QBittorrentAdapter, TransmissionAdapter
from arrjanitor.integrations.http import NO_RETRY
from arrjanitor_mocks import fake_passkey_fragments

from .conftest import client_config, make_arr, make_client

SECRETS = ["mock-sonarr-key", "mock-radarr-key", "mock-deluge", "mock-qbit", "mock-transmission", "WRONG-SECRET-123"]


def test_factory_kinds() -> None:
    for kind, cls in ((ArrKind.SONARR, SonarrClient), (ArrKind.RADARR, RadarrClient)):
        c = factory.make_arr_client(ArrInstanceConfig(1, "x", kind, "http://127.0.0.1:1", "k"))
        assert isinstance(c, cls) and isinstance(c, ArrClient)
        c.close()
    for kind, cls in (
        (ClientKind.DELUGE, DelugeAdapter),
        (ClientKind.QBITTORRENT, QBittorrentAdapter),
        (ClientKind.TRANSMISSION, TransmissionAdapter),
    ):
        d = factory.make_download_client(DownloadClientConfig(1, "x", kind, "http://127.0.0.1:1", "u", "p"))
        assert isinstance(d, cls) and isinstance(d, DownloadClientAdapter)
        d.close()


def test_factory_default_client_against_mock(mocks) -> None:
    c = factory.make_download_client(client_config(mocks, "deluge"))
    assert c.test_connection().ok
    assert {t.hash for t in c.list_torrents()} == {t.hash for t in mocks.world.clients["deluge"].torrents}


def test_passkeys_never_leave_adapters(mocks, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    frags = fake_passkey_fragments(mocks.world)
    assert frags
    dumped = []
    for name in ("deluge", "qbittorrent", "transmission"):
        for t in make_client(mocks, name).list_torrents():
            dumped.append(repr(t))
            assert all(tr.count("/") == 2 for tr in t.trackers), t.trackers  # scheme://host[:port] only
    text = "\n".join(dumped) + caplog.text
    assert not [f for f in frags if f in text]


@pytest.mark.parametrize("mode", ["auth", "http500", "bad_json", "timeout"])
def test_no_secrets_in_errors_or_logs(mocks, caplog: pytest.LogCaptureFixture, mode: str) -> None:
    caplog.set_level(logging.DEBUG)
    messages: list[str] = []
    for name in mocks.names:
        mocks.set_fault(name, mode, delay_s=0.3)
    for name in ("sonarr", "radarr"):
        for key in (mocks.credentials(name)["api_key"], "WRONG-SECRET-123"):
            c = make_arr(mocks, name, api_key=key, timeout_s=0.2, retry=NO_RETRY)
            messages.append(c.test_connection().message)
            try:
                c.snapshot()
            except IntegrationError as exc:
                messages.append(str(exc))
    for name in ("deluge", "qbittorrent", "transmission"):
        for pw in (mocks.credentials(name)["password"], "WRONG-SECRET-123"):
            d = make_client(mocks, name, password=pw, timeout_s=0.2, retry=NO_RETRY)
            messages.append(d.test_connection().message)
            for call in (d.list_torrents, lambda d=d: d.remove("a" * 40, delete_data=True)):
                try:
                    call()
                except IntegrationError as exc:
                    messages.append(str(exc))
    text = "\n".join(messages) + "\n" + caplog.text
    assert messages
    leaked = [s for s in SECRETS if s in text]
    assert not leaked, leaked


def test_config_repr_hides_secrets(mocks) -> None:
    c = make_arr(mocks, "sonarr")
    assert "mock-sonarr-key" not in repr(c.config)
    d = make_client(mocks, "qbittorrent")
    assert "mock-qbit" not in repr(d.config)
