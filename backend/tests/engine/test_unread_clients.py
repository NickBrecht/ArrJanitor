"""SPEC 6.4b: clients not read in this run (disabled, or removed within RETIRED_TORRENT_DAYS).

Their last-seen torrents are never assessed, decided or planned; for every decision that would delete data the
cross-client F3 rule of 6.4 is applied against them (content_path, name + total size, file base name + size). A match
keeps the data (remove_with_data -> remove_keep_data, skip -> KEEP), reason UNREAD_CLIENT_DATA_KEPT, keys in
CandidateDecision.shares_data_with_unread. A data group with such a member is never deleted as a whole."""

from __future__ import annotations

import dataclasses

import pytest

from arrjanitor.contracts.models import (
    CrossSeedPolicy,
    DecisionStatus,
    Mode,
    ReasonCode,
    RuleAction,
    TorrentInfo,
    UnreadClient,
)
from arrjanitor.engine import detect, evaluate, execute, plan

from ._world import World, at, cleaning, h, policy, rule, with_cross_seeds
from .test_cross_seeds import E1, GB, NOW, A, B, X, Y, adapters_for, base, codes

Z = h("d00d")
LAST = at(400)
DAY = LAST.strftime("%Y-%m-%d")


def pair(**x_kw) -> tuple[World, TorrentInfo]:
    """A (client 1, single file E1, 2 GB) superseded by B; X: the cross-seed as last seen in another client."""
    w = base(x=False)
    kw = dict(client_id=2, hash=X, name=E1, save_path="/data/torrents", content_path=f"/data/torrents/{E1}",
              files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB, trackers=())  # fmt: skip
    kw.update(x_kw)
    a = next(t for t in w.torrents[1] if t.hash == A)
    return w, dataclasses.replace(a, **kw)


def snap_with(w: World, *unread: UnreadClient, cross: bool = False):
    snap = w.snapshot()
    if cross:
        snap = with_cross_seeds(snap)
    return dataclasses.replace(snap, unread_clients=tuple(sorted(unread, key=lambda u: u.client_id)))


def unread(t: TorrentInfo, cid: int = 2, reason: str = "disabled", name: str = "qbit", *more) -> UnreadClient:
    ts = tuple(dataclasses.replace(x, client_id=cid) for x in (t, *more))
    return UnreadClient(cid, name, reason, LAST, ts)


def decisions(snap, pol, now=NOW):
    return {d.assessment.key[1]: d for d in evaluate(detect(snap, now), snap, pol, now)}


def _kept(d, keys) -> None:
    assert d.status is DecisionStatus.ELIGIBLE and d.action is RuleAction.REMOVE_KEEP_DATA
    assert not d.delete_data and d.reclaimable_bytes == 0 and not d.reclaimable_uncertain
    assert d.shares_data_with_unread == keys
    assert ReasonCode.UNREAD_CLIENT_DATA_KEPT in codes(d)


# ------------------------------------------------------------------------------- QA e2e, engine level


@pytest.mark.parametrize("cross", [False, True])
def test_client_disabled_between_runs_keeps_the_originals_data(cross) -> None:
    """QA's test_client_disabled_between_runs: the copy's client is disabled before run 2."""
    w, x = pair()
    pol = cleaning(policy()) if cross else policy()
    live = decisions(snap_with(w, cross=cross), pol)[A]
    assert live.delete_data  # control: nobody else is known to use the data
    snap = snap_with(w, unread(x), cross=cross)
    d = decisions(snap, pol)[A]
    _kept(d, ((2, X),))
    r = next(r for r in d.reasons if r.code is ReasonCode.UNREAD_CLIENT_DATA_KEPT)
    assert r.message == f"data may be used by 1 torrent(s) in qbit (disabled, last seen {DAY}); removed without data"
    p = plan([d], mode=Mode.AUTO, approved=(), max_actions=10)
    ad = adapters_for(snap)
    execute(p, ad, dry_run=False, clock=lambda: NOW)
    assert ad[1].calls == [("remove", A, {"delete_data": False})]


def test_removed_client_variant() -> None:
    w, x = pair()
    d = decisions(snap_with(w, unread(x, cid=-2, reason="removed", name="old-qbit")), policy())[A]
    _kept(d, ((-2, X),))
    assert f"in old-qbit (removed, last seen {DAY})" in d.reasons[-1].message


@pytest.mark.parametrize(
    "x_kw",
    [
        {},  # same name + size + file
        {"files": None, "file_sizes": None},  # no cached file list: name + total size
        {"files": None, "file_sizes": None, "content_path": "/data/torrents/folder"},  # torrent name + size only
        {"files": None, "file_sizes": None, "name": "Other", "content_path": f"/downloads/{E1}", "size_bytes": 9},
        {"name": "Renamed", "content_path": "/x/Renamed", "files": (f"Renamed/{E1}",), "size_bytes": 3 * GB},
        {
            "name": "Renamed",
            "content_path": "/x/Renamed",
            "files": (f"Renamed/{E1}",),
            "file_sizes": (None,),
            "size_bytes": 1,
        },  # unknown size counts as equal
        {"name": "  SHOW.s01e01.720P.MKV ", "files": None, "file_sizes": None},  # NFC case-folded name
    ],
)
def test_unread_torrent_matches_by_f3_rules(x_kw) -> None:
    w, x = pair(**x_kw)
    _kept(decisions(snap_with(w, unread(x)), policy())[A], ((2, X),))


@pytest.mark.parametrize(
    "x_kw",
    [
        {"name": "Other", "content_path": "/x/Other", "files": ("Other/other.mkv",), "file_sizes": (2 * GB,)},
        {"size_bytes": 2 * GB + 1, "file_sizes": (2 * GB + 1,)},  # same name, other size
        {"name": "Other", "content_path": "/downloads", "files": None, "file_sizes": None, "size_bytes": 1},
        # tiny boilerplate files never make torrents "shared"
        {"name": "Other", "content_path": "/x/Other", "files": ("Other/RARBG.txt",), "file_sizes": (30,)},
    ],
)
def test_unrelated_unread_torrent_changes_nothing(x_kw) -> None:
    w, x = pair(**x_kw)
    d = decisions(snap_with(w, unread(x)), policy())[A]
    assert d.delete_data and d.shares_data_with_unread == ()
    assert d == decisions(snap_with(w), policy())[A]


def test_one_live_client_plus_disabled_client() -> None:
    w, x = pair()
    snap = snap_with(w, unread(x))
    assert len(snap.clients) == 1  # F3 applies even though only one client is read
    _kept(decisions(snap, policy())[A], ((2, X),))


def test_unread_client_with_a_live_client_id_is_never_the_same_client() -> None:
    """Paths are only compared for equality (other client): a directory prefix is not a match."""
    w, x = pair(client_id=1, name="Folder", content_path="/downloads", files=None, file_sizes=None, size_bytes=1)
    d = decisions(snap_with(w, unread(x, cid=7)), policy())[A]
    assert d.delete_data and d.shares_data_with_unread == ()


def test_several_unread_clients_and_torrents() -> None:
    w, x = pair()
    x2 = dataclasses.replace(x, hash=Z, files=None, file_sizes=None)
    snap = snap_with(w, unread(x, 3, "disabled", "spare", x2), unread(x, -9, "removed", "gone"))
    d = decisions(snap, policy())[A]
    _kept(d, ((-9, X), (3, X), (3, Z)))
    assert d.reasons[-1].message == (
        f"data may be used by 1 torrent(s) in gone (removed, last seen {DAY}) and 2 torrent(s) in spare "
        f"(disabled, last seen {DAY}); removed without data"
    )


def test_last_seen_unknown() -> None:
    w, x = pair()
    u = dataclasses.replace(unread(x), last_seen_at=None)
    assert "(disabled, last seen unknown)" in decisions(snap_with(w, u), policy())[A].reasons[-1].message


def test_skip_policy_keeps() -> None:
    w, x = pair()
    d = decisions(snap_with(w, unread(x)), policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP and not d.delete_data and d.shares_data_with_unread == ((2, X),)
    assert codes(d)[0] is ReasonCode.UNREAD_CLIENT_DATA_KEPT and "cross-seed policy is skip" in d.reasons[0].message


@pytest.mark.parametrize("action", [RuleAction.REMOVE_KEEP_DATA, RuleAction.PAUSE, RuleAction.TAG])
def test_decisions_that_keep_data_anyway_are_unchanged(action) -> None:
    w, x = pair()
    pol = policy(default=rule(9999, default=True, action=action, tag="old"))
    assert decisions(snap_with(w, unread(x)), pol) == decisions(snap_with(w), pol)


def test_waiting_decision_that_would_delete_data_is_already_marked() -> None:
    w, x = pair()
    pol = policy(default=rule(9999, default=True, grace_hours=10_000))
    d = decisions(snap_with(w, unread(x)), pol)[A]
    assert d.status is DecisionStatus.WAITING and not d.delete_data and d.shares_data_with_unread == ((2, X),)


def test_unread_torrents_are_never_assessed_or_decided() -> None:
    """Z is grabbed and superseded by the arr history, but only an unread client holds it."""
    w, x = pair()
    m = w.ep(2)
    w.grab(Z, m, at(0))
    w.imp(Z, m, at(1), "/tv/e2.mkv")
    w.grab(B, m, at(10))
    z = dataclasses.replace(x, hash=Z, name="z", content_path="/z", files=None, file_sizes=None, size_bytes=5)
    snap = snap_with(w, unread(z, 2, "disabled", "qbit", dataclasses.replace(x, hash=A)), cross=True)
    keys = {a.key for a in detect(snap, NOW)}
    assert keys == {(1, A), (1, B)}
    ds = evaluate(detect(snap, NOW), snap, cleaning(policy()), NOW)
    assert {d.assessment.key for d in ds} == {(1, A)}
    p = plan(ds, mode=Mode.AUTO, approved=(), max_actions=10)
    assert [a.key for a in p.actions] == [(1, A)] and not p.actions[0].delete_data


def test_data_group_with_a_member_matching_an_unread_torrent_keeps_all_data() -> None:
    """A + X (cross-seed in /links) form a data group; an unread torrent shares only X's content_path."""
    w = base()
    x = next(t for t in w.torrents[1] if t.hash == X)
    ghost = dataclasses.replace(x, hash=Z, name="ghost", files=None, file_sizes=None, size_bytes=7, trackers=())
    pol = cleaning(policy())
    whole = decisions(snap_with(w, cross=True), pol)
    assert whole[A].delete_data and whole[X].delete_data and whole[A].data_group == ((1, X),)  # control
    ds = decisions(snap_with(w, unread(ghost), cross=True), pol)
    assert ds[A].shares_data_with_unread == () and ds[X].shares_data_with_unread == ((2, Z),)
    for k in (A, X):
        assert not ds[k].delete_data and not ds[k].reclaimable_uncertain and ds[k].group_waiting_for == ()
        assert ds[k].status is DecisionStatus.ELIGIBLE and ds[k].action is RuleAction.REMOVE_KEEP_DATA
    assert ds[A].data_group == ((1, X),)  # fallback (6.4): the direct sharer that blocks the delete
    assert ReasonCode.UNREAD_CLIENT_DATA_KEPT in codes(ds[X])
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    assert len(p.actions) == 2 and not any(a.delete_data for a in p.actions)


def test_three_member_group_with_one_unread_match() -> None:
    w = base()
    w.torrent(Y, name=E1, save_path="/links/t3", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB,
              trackers=("https://third.example.com",), category="cross-seed")  # fmt: skip
    y = next(t for t in w.torrents[1] if t.hash == Y)
    ghost = dataclasses.replace(y, hash=Z, name="g", files=None, file_sizes=None, size_bytes=3, trackers=())
    ds = decisions(snap_with(w, unread(ghost, -4, "removed"), cross=True), cleaning(policy()))
    assert {k for k, d in ds.items() if d.delete_data} == set()
    assert ds[Y].shares_data_with_unread == ((-4, Z),)


def test_no_unread_clients_is_identical() -> None:
    w, _ = pair()
    for cross in (False, True):
        pol = cleaning(policy()) if cross else policy()
        snap = snap_with(w, cross=cross)
        assert decisions(snap, pol) == decisions(dataclasses.replace(snap, unread_clients=()), pol)
