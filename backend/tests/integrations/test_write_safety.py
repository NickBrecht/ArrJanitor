"""Write paths (remove with/without data, pause, tag) act on exactly one existing torrent, or on nothing."""

from __future__ import annotations

import pytest

from arrjanitor.contracts.errors import ProtocolError, TorrentNotFoundError

from .conftest import make_client

CLIENTS = ["deluge", "qbittorrent", "transmission"]
BAD = ["", "   ", "all", "ALL", "recently-active", "*", "abc", "a" * 39, "a" * 41, "g" * 40, "a" * 40 + "|" + "b" * 40]


def ops(c, h: str):  # noqa: ANN001, ANN201
    return [
        lambda: c.remove(h, delete_data=True),
        lambda: c.remove(h, delete_data=False),
        lambda: c.pause(h),
        lambda: c.add_tag(h, "superseded"),
    ]


@pytest.mark.parametrize("name", CLIENTS)
@pytest.mark.parametrize("bad", BAD)
def test_invalid_hash_is_refused_before_any_request(mocks, name: str, bad: str) -> None:
    c = make_client(mocks, name)
    before = len(mocks.requests(name))
    for op in ops(c, bad):
        with pytest.raises(ProtocolError, match="invalid torrent hash"):
            op()
    assert len(mocks.requests(name)) == before  # nothing sent at all
    assert mocks.calls(name) == []


@pytest.mark.parametrize("name", CLIENTS)
def test_unknown_hash_writes_nothing(mocks, name: str) -> None:
    c = make_client(mocks, name)
    for op in ops(c, "f" * 40):
        with pytest.raises(TorrentNotFoundError):
            op()
    assert mocks.calls(name) == []
    assert len(c.list_torrents()) == len(mocks.world.clients[name].torrents)


@pytest.mark.parametrize("name", CLIENTS)
@pytest.mark.parametrize("delete_data", [True, False])
def test_remove_touches_only_the_target(mocks, name: str, delete_data: bool) -> None:
    c = make_client(mocks, name)
    ts = c.list_torrents()
    target, others = ts[0], {t.hash for t in ts[1:]}
    c.remove(target.hash.upper() + " ", delete_data=delete_data)  # case/space-insensitive, same torrent
    left = {t.hash for t in c.list_torrents()}
    assert left == others
    calls = mocks.calls(name)
    assert len(calls) == 1
    assert target.hash in str(calls[0]) and all(o not in str(calls[0]) for o in others)
    assert str(delete_data).lower() in str(calls[0]).lower()


@pytest.mark.parametrize("name", CLIENTS)
def test_pause_and_tag_touch_only_the_target(mocks, name: str) -> None:
    c = make_client(mocks, name)
    ts = c.list_torrents()
    target, others = ts[0], [t.hash for t in ts[1:]]
    c.pause(target.hash)
    c.add_tag(target.hash, "superseded")
    for call in mocks.calls(name):
        assert all(o not in str(call) for o in others), call
    after = {t.hash: t for t in c.list_torrents()}
    for h in others:
        before = next(t for t in ts if t.hash == h)
        assert after[h].state == before.state and after[h].tags == before.tags and after[h].category == before.category


def test_v2_hash_accepted_by_validation(mocks) -> None:
    c = make_client(mocks, "transmission")
    with pytest.raises(TorrentNotFoundError):  # valid shape, just not present
        c.pause("a" * 64)
