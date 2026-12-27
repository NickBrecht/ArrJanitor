"""Fixtures for Integrations tests: mocks on 127.0.0.1 and client factories with fast retries."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind, ClientKind, DownloadClientConfig
from arrjanitor.integrations.arr import HistoryCache, RadarrClient, SonarrClient
from arrjanitor.integrations.clients import DelugeAdapter, QBittorrentAdapter, TransmissionAdapter
from arrjanitor.integrations.http import RetryPolicy
from arrjanitor_mocks import MockWorld, start_mocks
from arrjanitor_mocks.server import RunningMocks

FAST = RetryPolicy(attempts=3, base_delay_s=0.0, jitter=0.0)
SLEEPS: list[float] = []


def no_sleep(s: float) -> None:
    SLEEPS.append(s)


def basic_world() -> MockWorld:
    """Small world used by most adapter tests."""
    w = MockWorld()
    m = w.add_movie("Paper Lanterns", 2019)
    a = w.add_torrent("deluge", "Paper.Lanterns.2019.720p.WEB-DL-SYNTH", label="radarr", ratio=1.25)
    b = w.add_torrent(
        "deluge", "Paper.Lanterns.2019.1080p.BluRay-SYNTH.mkv", ratio=None, state="downloading", progress=0.5
    )
    w.grab("radarr", a, m)
    w.import_("radarr", a, m)
    w.grab("radarr", b, m)
    s = w.add_series("Harbor Lights", year=2024)
    eps = w.add_episodes(s, 1, 3)
    p = w.add_torrent(
        "qbittorrent",
        "Harbor.Lights.S01.720p-SYNTH",
        files=[(f"Harbor.Lights.S01E0{n}.mkv", 100) for n in (1, 2, 3)],
        label="tv-sonarr",
        tags=["one", "two"],
    )
    w.grab("sonarr", p, eps)
    for e in eps:
        w.import_("sonarr", p, e)
    w.add_torrent("qbittorrent", "Single.File.2020.mkv", state="paused")
    w.add_torrent(
        "transmission", "Open.Movie.2008.1080p.mkv", tags=["open"], ratio=None, seeding_time=timedelta(hours=5)
    )
    w.add_torrent("transmission", "Half.Done.2021", progress=0.5, state="downloading")
    return w


@pytest.fixture
def world() -> MockWorld:
    return basic_world()


@pytest.fixture(scope="module")
def _running() -> Iterator[RunningMocks]:
    with start_mocks(basic_world()) as m:
        yield m


@pytest.fixture
def mocks(_running: RunningMocks, world: MockWorld) -> RunningMocks:
    """All five mocks (module-scoped servers) loaded with a fresh copy of ``world`` for each test."""
    _running.load(world)
    return _running


def arr_config(mocks: RunningMocks, name: str = "sonarr", **over: Any) -> ArrInstanceConfig:
    kind = ArrKind(mocks.world.instances[name].kind)
    kw: dict[str, Any] = {
        "id": 1,
        "name": name,
        "kind": kind,
        "url": mocks.url(name),
        "api_key": mocks.credentials(name)["api_key"],
        "timeout_s": 2.0,
    }
    kw.update(over)
    return ArrInstanceConfig(**kw)


def make_arr(
    mocks: RunningMocks,
    name: str = "sonarr",
    *,
    cache: HistoryCache | None = None,
    page_size: int = 1000,
    retry: RetryPolicy = FAST,
    **over: Any,
) -> SonarrClient | RadarrClient:
    cfg = arr_config(mocks, name, **over)
    cls = SonarrClient if cfg.kind is ArrKind.SONARR else RadarrClient
    return cls(
        cfg,
        history_cache=cache or HistoryCache(enabled=False),
        retry=retry,
        sleep=no_sleep,
        history_page_size=page_size,
    )


def client_config(mocks: RunningMocks, name: str, **over: Any) -> DownloadClientConfig:
    kind = ClientKind(mocks.world.clients[name].kind)
    cr = mocks.credentials(name)
    kw: dict[str, Any] = {
        "id": 7,
        "name": name,
        "kind": kind,
        "url": mocks.url(name),
        "username": cr.get("username"),
        "password": cr["password"],
        "timeout_s": 2.0,
    }
    kw.update(over)
    return DownloadClientConfig(**kw)


ADAPTERS = {
    ClientKind.DELUGE: DelugeAdapter,
    ClientKind.QBITTORRENT: QBittorrentAdapter,
    ClientKind.TRANSMISSION: TransmissionAdapter,
}


def make_client(mocks: RunningMocks, name: str, *, retry: RetryPolicy = FAST, **over: Any) -> Any:
    cfg = client_config(mocks, name, **over)
    return ADAPTERS[cfg.kind](cfg, retry=retry, sleep=no_sleep)
