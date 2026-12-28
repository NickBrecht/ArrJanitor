"""SPEC 6.4: a total size of 0 is unknown (a magnet still fetching its metadata). Unknown may only protect: it matches
every size when data may be shared, and it never proves a cross-seed."""

from __future__ import annotations

import dataclasses

import pytest

from arrjanitor.contracts.models import DataChoice, DecisionStatus, ReasonCode, UnreadClient
from arrjanitor.engine import detect, evaluate

from ._unreg import NOW, unregister, vanish
from ._world import cleaning, h, hardlinks, policy, with_cross_seeds
from .test_unregistered import E1, GB, KA, STRICT, A, X, actions, codes, decide, kept, one_file, upgraded

LAX = policy()
MAGNET = dict(name=E1, size_bytes=0, files=(), file_sizes=(), file_list_problem="no files yet", is_complete=False)
ELSEWHERE = {"client": 2, "save_path": "/data"}
KX2 = (2, X)


def with_magnet(**kw):
    w = upgraded()
    w.torrent(X, **{**MAGNET, **ELSEWHERE, **kw})
    return w.snapshot()


@pytest.mark.parametrize("name", [E1, E1.upper()])
@pytest.mark.parametrize("files", [(), None])
def test_magnet_in_another_client_keeps_the_data(name, files) -> None:
    d = decide(with_magnet(name=name, files=files, file_sizes=files), LAX)
    assert d.status is DecisionStatus.ELIGIBLE and not d.delete_data
    assert d.shares_data_with_other_clients == (KX2,)


def test_magnet_with_another_name_does_not() -> None:
    assert decide(with_magnet(name="Something else"), LAX).delete_data


def test_torrent_name_alone_matches_when_the_paths_differ() -> None:
    """The folder was renamed in the client, so only the torrent name is left to compare."""
    d = decide(with_magnet(content_path="/data/renamed"), LAX)
    assert d.shares_data_with_other_clients == (KX2,) and not d.delete_data


def test_candidate_of_unknown_size_matches_a_sized_torrent() -> None:
    """The other direction."""
    w = upgraded(files=None, file_sizes=None, size_bytes=0)
    w.torrent(X, **one_file("Other.mkv"), **ELSEWHERE)
    w.torrents[2][0] = dataclasses.replace(w.torrents[2][0], name=E1)
    d = decide(w.snapshot(), LAX)
    assert d.shares_data_with_other_clients == (KX2,) and not d.delete_data


def test_same_client_other_folder_is_a_possible_linked_copy() -> None:
    snap = with_magnet(client=1, save_path="/links")
    d = decide(snap, LAX)
    assert d.possible_linked_copies == (X,) and not d.delete_data
    d = decide(snap, hardlinks(LAX))
    assert d.delete_data and d.reclaimable_uncertain


def test_unread_client_and_vanished_magnet() -> None:
    snap = with_magnet()
    (magnet,) = snap.clients[1].torrents
    one = dataclasses.replace(snap, clients=snap.clients[:1])
    unread = UnreadClient(2, "spare", "disabled", None, (magnet,))
    d = decide(dataclasses.replace(one, unread_clients=(unread,)), LAX)
    assert d.shares_data_with_unread == (KX2,) and not d.delete_data
    d = decide(vanish(snap, KX2), LAX)
    assert d.status is DecisionStatus.WAITING and codes(d) == [ReasonCode.VANISHED_SHARER]


def test_unregistered_torrent_with_a_magnet_of_its_name() -> None:
    snap = unregister(with_magnet(), [KA], choices={KA: True})
    kept(decide(snap), DataChoice.KEEP_REQUIRED, "other torrent(s)")
    assert not any(a.delete_data for a in actions(snap, approved=[KA]).actions)


def test_media_server_file_matches_an_unknown_total_by_name() -> None:
    w = upgraded(files=None, file_sizes=None, size_bytes=0)
    w.server()
    w.plex_file(f"/films/{E1}", 7)
    assert detect(w.snapshot(), NOW)[0].reasons[0].code is ReasonCode.STILL_IN_MEDIA_SERVER


def test_an_empty_file_does_not_block_the_owner() -> None:
    """A listed 0-byte file is compared by name with other torrents, but it says nothing about the library."""
    kw = dict(name="Pack", files=(E1, "empty.dat"), file_sizes=(2 * GB, 0), size_bytes=2 * GB)
    d = decide(unregister(upgraded(**kw).snapshot(), [KA]))
    assert d.data_choice is DataChoice.DELETE and d.delete_data
    w = upgraded(**kw)
    w.torrent(X, **one_file("empty.dat", 5 * GB), **ELSEWHERE)
    assert decide(w.snapshot(), LAX).shares_data_with_other_clients == (KX2,)


@pytest.mark.parametrize("which", ["child", "parent"])
@pytest.mark.parametrize("files", [(), None])
def test_unknown_size_never_proves_a_cross_seed(which, files) -> None:
    unknown = dict(size_bytes=0, files=files, file_sizes=files)
    w = upgraded(**(unknown if which == "parent" else {}))
    w.torrent(X, **{**one_file(), **(unknown if which == "child" else {})}, save_path="/links")
    snap = with_cross_seeds(w.snapshot())
    found = {a.key[1]: a for a in detect(snap, NOW)}
    assert not found[X].superseded and found[X].cross_seed_parents == ()
    ds = evaluate(list(found.values()), snap, cleaning(LAX), NOW)
    assert [d.assessment.key for d in ds] == [KA] and not ds[0].delete_data  # and it still protects the data


def test_two_unknown_sizes_prove_nothing() -> None:
    w = upgraded(size_bytes=0, files=None, file_sizes=None)
    w.torrent(X, **MAGNET, save_path="/links")
    w.torrent(h("c5"), **{**MAGNET, "is_complete": True}, save_path="/links2")
    assert [a.key[1] for a in detect(with_cross_seeds(w.snapshot()), NOW) if a.superseded] == [A]


def test_strict_rule_still_waits() -> None:
    assert decide(with_magnet(), STRICT).status is DecisionStatus.WAITING
