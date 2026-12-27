"""2.0.0-rc.2 unknown parts of a file list (SPEC 4.4 step 8, 5.6 X2a, 6.4 "Unknown parts").

A: a file size may be None (never coerced): it counts as equal in every 6.4 sharing comparison, is never ignored
as small, is never a cross-seed media match, and keeps a torrent listed by a media server by base name.
B: a torrent with ``file_list_problem`` (files == file_sizes == ()) never has its own data deleted, is never a
proven cross-seed or a parent, and as another torrent is compared by content_path and name + total size."""

from __future__ import annotations

import dataclasses

import pytest

from arrjanitor.contracts.models import (
    CrossSeedPolicy,
    DecisionStatus,
    Mode,
    PersistedParent,
    ReasonCode,
    RuleAction,
)
from arrjanitor.engine import detect, evaluate, execute, plan

from ._world import at, cleaning, h, policy, rule
from .test_cross_seeds import E1, GB, NOW, A, X, Y, adapters_for, base, codes, decide, run
from .test_evaluate import decide as decide_rc1
from .test_evaluate import world

PROBLEM = "file 2 has no name"
Z = h("d00d")


def bad(**kw) -> dict:
    return dict(files=(), file_sizes=(), file_list_problem=PROBLEM, **kw)


def pack(sizes, *, name="Show.S01", **kw) -> dict:
    files = tuple(f"{name}/e{i}.mkv" for i in range(len(sizes)))
    known = [s for s in sizes if s is not None]
    return dict(name=name, files=files, file_sizes=tuple(sizes), size_bytes=sum(known) or 1, **kw)


# --------------------------------------------------------------------------------- A: unknown sizes


def test_a_none_sizes_are_not_coerced() -> None:
    w = world(**pack([2 * GB, None, None]))
    snap = w.snapshot()
    (d,) = [d for d in evaluate(detect(snap, NOW), snap, policy(), NOW) if d.assessment.key[1] == A]
    assert d.status is DecisionStatus.ELIGIBLE and d.delete_data and d.reclaimable_bytes == 2 * GB


@pytest.mark.parametrize(
    "sizes",
    [
        (2 * GB, None),  # mine unknown, theirs known and different
        (2 * GB, 3 * GB),  # theirs unknown (below)
    ],
)
def test_a_unknown_size_counts_as_equal_across_clients(sizes) -> None:
    w = world(**pack([2 * GB, sizes[1]]))
    theirs = (2 * GB + 7, None) if sizes[1] is not None else (2 * GB + 7, 5 * GB)
    w.torrent(X, client=2, save_path="/mnt/x", **pack(list(theirs), name="Renamed"))
    d = decide_rc1(w, policy())[A]
    assert d.action is RuleAction.REMOVE_KEEP_DATA and not d.delete_data
    assert d.shares_data_with_other_clients == ((2, X),)
    assert ReasonCode.CROSS_SEED_DATA_KEPT in codes(d)


def test_a_known_different_sizes_do_not_share() -> None:
    w = world(**pack([2 * GB, 3 * GB]))
    w.torrent(X, client=2, save_path="/mnt/x", **pack([2 * GB + 7, 5 * GB], name="Renamed"))
    d = decide_rc1(w, policy())[A]
    assert d.delete_data and d.shares_data_with_other_clients == ()


def test_a_unknown_size_is_never_ignored_as_small() -> None:
    """A known 500-byte "e1.mkv" is ignored as boilerplate; with its size unknown it may be the real file."""
    other = dict(client=2, save_path="/mnt/x", name="Other", files=("Other/e1.mkv",), file_sizes=(None,),
                 size_bytes=1)  # fmt: skip
    w = world(**pack([2 * GB, 500]))
    w.torrent(X, **other)
    assert decide_rc1(w, policy())[A].delete_data
    w = world(**pack([2 * GB, None]))
    w.torrent(X, **other)
    d = decide_rc1(w, policy())[A]
    assert not d.delete_data and d.shares_data_with_other_clients == ((2, X),)


def test_a_unknown_size_of_a_typical_extra_stays_ignored() -> None:
    w = world(name="P", files=("P/movie.mkv", "P/RARBG.txt"), file_sizes=(2 * GB, None), size_bytes=2 * GB)
    w.torrent(X, client=2, save_path="/mnt/x", name="Q", files=("Q/rarbg.txt",), file_sizes=(31,), size_bytes=31)
    assert decide_rc1(w, policy())[A].delete_data


def test_a_unknown_size_counts_for_same_client_linked_copies() -> None:
    w = world(**pack([2 * GB, 3 * GB]))
    w.torrent(X, save_path="/links/t1", **pack([None, 9 * GB], name="Linked"))
    d = decide_rc1(w, policy())[A]
    assert d.possible_linked_copies == (X,) and not d.delete_data
    assert ReasonCode.POSSIBLE_LINKED_COPY in codes(d)


def test_a_cross_seed_child_with_an_unknown_size_is_not_proven() -> None:
    files = (f"P/{E1}", "P/Show.S01E01.extra.mkv")
    res, _ = run(base({"name": "P", "files": files, "file_sizes": (2 * GB, None), "size_bytes": 2 * GB}))
    x = res[X]
    assert not x.superseded
    r = next(r for r in x.reasons if r.code is ReasonCode.CROSS_SEED_UNMATCHED)
    assert "file sizes unknown" in r.message
    assert [p.key for p in x.cross_seed_parents] == [(1, A)]  # the parent is still shown


@pytest.mark.parametrize("a_sizes", [(None,), None, (None, 3 * GB)])
def test_a_parent_proves_nothing_through_an_unknown_size(a_sizes) -> None:
    """A's E1 has size None (single-file parent; a list without sizes; a pack): X (E1, 2 GB) cannot be proven
    through it, not even by A's torrent name + total size: no field independently confirms that the total is the
    file's size for every client, so the default is not proving."""
    w = base()
    files = (E1, "Show.S01E01.sample.mkv") if a_sizes is not None and len(a_sizes) == 2 else (E1,)
    w.torrents[1] = [
        dataclasses.replace(t, files=files, file_sizes=a_sizes) if t.hash == A else t for t in w.torrents[1]
    ]
    res, _ = run(w)
    assert not res[X].superseded and res[X].cross_seed_parents == ()
    ds = decide(w, cleaning(policy()))
    assert X not in ds and ds[A].delete_data is False  # X still protects A's data as a linked copy


def test_a_absent_parent_with_unknown_size_proves_nothing() -> None:
    w = base()
    w.torrents[1] = [t for t in w.torrents[1] if t.hash != A]
    pp = PersistedParent(client_id=1, hash=A, name=E1, size_bytes=2 * GB, files=(E1,), file_sizes=(None,),
                         instance_ids=(1,), media=(w.ep(1),), superseded=True, superseded_at=at(11),
                         children=((1, X),))  # fmt: skip
    res, _ = run(w, absent=(pp,))
    assert not res[X].superseded and res[X].cross_seed_parents == ()
    known = dataclasses.replace(pp, file_sizes=(2 * GB,))
    assert run(w, absent=(known,))[0][X].superseded  # control: the known size proves it


def test_a_media_server_lists_a_file_of_unknown_size_by_name() -> None:
    def w_with(sizes):
        w = world(**pack(sizes))
        w.server()
        w.plex_file("/plex/elsewhere/e1.mkv", size=3 * GB + 1)  # same base name, another size
        return w

    snap = w_with([2 * GB, 3 * GB]).snapshot()
    assert {a.key[1]: a for a in detect(snap, NOW)}[A].superseded  # known sizes differ: not listed
    snap = w_with([2 * GB, None]).snapshot()
    a = {a.key[1]: a for a in detect(snap, NOW)}[A]
    assert not a.superseded and a.reasons[0].code is ReasonCode.STILL_IN_MEDIA_SERVER
    assert [m.match for m in a.media_server_checks[0].matches] == ["name_size"]


def test_a_file_list_without_any_sizes_keeps_the_rc1_media_server_check() -> None:
    w = world(**dict(pack([2 * GB, 3 * GB]), file_sizes=None))
    w.server()
    w.plex_file("/plex/elsewhere/e1.mkv", size=3 * GB + 1)
    assert {a.key[1]: a for a in detect(w.snapshot(), NOW)}[A].superseded


# ----------------------------------------------------------------------------- B: unusable file lists


@pytest.mark.parametrize("cross", [False, True])
def test_b_candidate_with_unusable_list_is_removed_without_data(cross) -> None:
    w = world(**bad(name="rel"))
    pol = cleaning(policy()) if cross else policy()
    d = decide_rc1(w, pol)[A]
    assert d.status is DecisionStatus.ELIGIBLE and d.action is RuleAction.REMOVE_KEEP_DATA
    assert not d.delete_data and d.reclaimable_bytes == 0 and not d.reclaimable_uncertain
    r = next(r for r in d.reasons if r.code is ReasonCode.FILE_LIST_UNUSABLE)
    assert r.message == f"the client gave no usable file list: {PROBLEM}"
    (action,) = plan([d], mode=Mode.AUTO, approved=(), max_actions=10).actions
    assert action.action is RuleAction.REMOVE_KEEP_DATA and not action.delete_data
    snap = w.snapshot()
    adapters = adapters_for(snap)
    execute(plan([d], mode=Mode.AUTO, approved=(), max_actions=10), adapters, dry_run=False, clock=lambda: NOW)
    assert adapters[1].calls == [("remove", A, {"delete_data": False})]


def test_b_skip_policy_keeps_a_torrent_with_unusable_list() -> None:
    d = decide_rc1(world(**bad()), policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP and not d.delete_data
    assert codes(d)[0] is ReasonCode.FILE_LIST_UNUSABLE


@pytest.mark.parametrize("action", [RuleAction.REMOVE_KEEP_DATA, RuleAction.PAUSE, RuleAction.TAG])
def test_b_other_actions_unchanged(action) -> None:
    pol = policy(default=rule(9999, default=True, action=action, tag="old"))
    for cross in (CrossSeedPolicy.REMOVE_TORRENT_ONLY, CrossSeedPolicy.SKIP):
        d = decide_rc1(world(**bad()), dataclasses.replace(pol, cross_seed_policy=cross))[A]
        assert d.status is DecisionStatus.ELIGIBLE and d.action is action
        assert ReasonCode.FILE_LIST_UNUSABLE not in codes(d)


def test_b_unusable_list_is_indexed_and_blocks_nothing_else() -> None:
    w = world()  # A deletes data
    w.torrent(Z, client=2, save_path="/elsewhere", **bad(name="unrelated", size_bytes=77))
    d = decide_rc1(w, policy())[A]
    assert d.delete_data and d.shares_data_with_other_clients == ()


@pytest.mark.parametrize(
    "kw",
    [
        dict(client=2, save_path="/mnt/other"),  # other client: same torrent name + total size
        dict(client=2, save_path="/mnt/other", name="REL-A "),  # NFC case-folded name
        dict(client=1, save_path="/downloads"),  # same client, same content_path
    ],
)
def test_b_unusable_sharer_is_compared_by_path_and_name_size(kw) -> None:
    w = world(name="rel-a", size_bytes=5 * GB)
    kw = {"name": "rel-a", **kw}
    w.torrent(Z, **bad(size_bytes=5 * GB, **kw))
    d = decide_rc1(w, policy())[A]
    assert not d.delete_data
    assert (2, Z) in d.shares_data_with_other_clients or Z in d.shares_data_with


def test_b_unusable_sharer_with_folder_inside_same_client_dir() -> None:
    w = world(name="Show", save_path="/downloads", **{k: v for k, v in pack([2 * GB]).items() if k != "name"})
    w.torrent(Z, name="Show", save_path="/downloads", content_path="/downloads/Show", **bad(size_bytes=1))
    d = decide_rc1(w, policy())[A]
    assert Z in d.shares_data_with and not d.delete_data


def test_b_unusable_list_is_never_a_proven_cross_seed() -> None:
    res, _ = run(base(bad()))
    x = res[X]
    assert not x.superseded
    r = next(r for r in x.reasons if r.code is ReasonCode.CROSS_SEED_UNMATCHED)
    assert r.message == f"Cross-seed cannot be proven: file list unusable: {PROBLEM}"
    ds = decide(base(bad()), cleaning(policy()))
    assert X not in ds and not ds[A].delete_data  # X (same name + size) still protects A's data


def test_b_unusable_list_is_never_a_parent() -> None:
    w = base()
    w.torrents[1] = [dataclasses.replace(t, **bad()) if t.hash == A else t for t in w.torrents[1]]
    res, _ = run(w)
    assert not res[X].superseded and res[X].cross_seed_parents == ()
    ds = decide(w, cleaning(policy()))
    assert X not in ds and not ds[A].delete_data and ds[A].data_group == ((1, X),)  # fallback: direct sharers
    assert ReasonCode.FILE_LIST_UNUSABLE in codes(ds[A])  # shown although the linked copy already keeps the data


def test_b_group_member_with_unusable_list_is_not_removed_as_a_whole() -> None:
    """A + X would be one data group; Y (unusable list, same name + size as A in client 1) blocks the whole delete."""
    w = base()
    w.torrent(Y, save_path="/links/t9", **bad(name=E1, size_bytes=2 * GB))
    ds = decide(w, cleaning(policy()))
    assert Y not in ds  # not grabbed, no file list: no parent
    for k in (A, X):
        assert not ds[k].delete_data and ds[k].group_waiting_for == ()
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    assert not any(a.delete_data for a in p.actions)


def test_b_candidate_with_unusable_list_never_joins_a_whole_group() -> None:
    """A and Z (grabbed for two episodes, both superseded) share one path in client 1; Z's list is unusable, so the
    pair is not removed with data as a whole: both fall back to 6.4 and keep the data."""
    w = world(name="rel", size_bytes=5 * GB)
    m = w.ep(2)
    w.grab(Z, m, at(0))
    w.imp(Z, m, at(1), "/tv/z.mkv")
    w.grab(h("c3"), m, at(10))
    w.imp(h("c3"), m, at(11), "/tv/z2.mkv")
    w.torrent(Z, **bad(name="rel", size_bytes=5 * GB))
    ds = decide(w, cleaning(policy()))
    assert ds[Z].assessment.superseded and ds[A].assessment.superseded
    for k, other in ((A, Z), (Z, A)):
        d = ds[k]
        assert d.status is DecisionStatus.ELIGIBLE and not d.delete_data and d.group_waiting_for == ()
        assert d.data_group == ((1, other),) and ReasonCode.CROSS_SEED_DATA_KEPT in codes(d)
    assert ReasonCode.FILE_LIST_UNUSABLE in codes(ds[Z])
