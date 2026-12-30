"""Seeders of the swarm: the tracker's count with ourselves in it; unknown is None, never 0 (SPEC 6.9)."""

from __future__ import annotations

import pytest

from arrjanitor.integrations.clients.transmission import _seeders
from arrjanitor_mocks import MockWorld, start_mocks

from .conftest import make_client

CLIENTS = ("deluge", "qbittorrent", "transmission")


def read(client: str, seeders: int, *, known: int = 0, seeding: bool = True) -> int | None:
    w = MockWorld()
    h = w.add_torrent(client, "Title.2020-GRP.mkv", state="seeding" if seeding else "paused")
    w.torrent(client, h).seeders, w.torrent(client, h).known_seeders = seeders, known
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        (t,) = ad.list_torrents()
        # no request on top of the listing (Transmission: one more for the session id)
        rpc = [r["rpc"] for r in m.requests(client) if r.get("rpc") in ("core.get_torrents_status", "torrent-get")]
        assert len(rpc) == {"deluge": 1, "qbittorrent": 0, "transmission": 2}[client]
    return t.seeders


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize(("raw", "expected"), [(1, 1), (3, 3), (250, 250), (-1, None), (0, None)])
def test_while_we_are_seeding(client: str, raw: int, expected: int | None) -> None:
    """0 cannot be true: we are one of them."""
    assert read(client, raw) == expected


@pytest.mark.parametrize("client", CLIENTS)
def test_zero_is_possible_while_we_are_not(client: str) -> None:
    assert read(client, 0, seeding=False) == 0


def test_qbittorrent_fallback_cannot_be_told_from_a_count() -> None:
    """Known limit: without a number from the tracker it shows the seeders among its known peers, without us."""
    assert read("qbittorrent", -1, known=2) == 2


def test_transmission_takes_the_highest_tracker() -> None:
    stats = [{"seederCount": -1}, {"seederCount": 4}, {"seederCount": 2}, "junk", {}]
    assert _seeders({"trackerStats": stats}, seeding=True) == 4
    assert _seeders({"trackerStats": [{"seederCount": -1}]}, seeding=True) is None
    assert _seeders({}, seeding=True) is None
