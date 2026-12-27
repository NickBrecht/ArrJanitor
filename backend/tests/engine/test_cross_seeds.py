"""SPEC 5.6: superseded cross-seeds (X1-X11), cases D34-D50. D51 (setting off = rc.1) is in test_rc1_identity.py."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor.contracts.download_client import DownloadClientConfig
from arrjanitor.contracts.errors import IntegrationError
from arrjanitor.contracts.models import (
    ActionStatus,
    ClientKind,
    CrossSeedPolicy,
    DecisionStatus,
    Exclusion,
    ExclusionKind,
    MediaRef,
    MediaType,
    Mode,
    PersistedParent,
    ReasonCode,
    RuleAction,
)
from arrjanitor.contracts.testing import FakeDownloadClient
from arrjanitor.engine import detect, evaluate, execute, plan

from ._world import World, at, cleaning, h, policy, rule, with_cross_seeds

GB = 1 << 30
NOW = at(500)
A, B, X, Y = h("a"), h("b"), h("c1"), h("c2")
E1 = "Show.S01E01.720p.mkv"
OTHER = ("https://other.example.net",)


def base(x_kw: dict | None = None, *, x: bool = True) -> World:
    """A (grabbed, single file E1, 2 GB) superseded by B at at(11); X: not grabbed, same file in /links."""
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/e1.720p.mkv", size=2 * GB)
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), "/tv/e1.1080p.mkv", size=4 * GB)
    w.torrent(A, name=E1, files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    w.torrent(B, name="Show.S01E01.1080p.mkv", files=("Show.S01E01.1080p.mkv",), file_sizes=(4 * GB,),
              size_bytes=4 * GB)  # fmt: skip
    if x:
        kw = dict(name=E1, save_path="/links/t2", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB,
                  trackers=OTHER, category="cross-seed")  # fmt: skip
        kw.update(x_kw or {})
        w.torrent(X, **kw)
    return w


def run(w: World, *, complete: bool = True, absent: tuple = (), now=NOW):
    snap = with_cross_seeds(w.snapshot(), complete=complete, absent=absent)
    return {a.key[1]: a for a in detect(snap, now)}, snap


def decide(w: World, pol, *, absent: tuple = (), now=NOW):
    res, snap = run(w, absent=absent, now=now)
    return {d.assessment.key[1]: d for d in evaluate(list(res.values()), snap, pol, now)}


def codes(x) -> list[ReasonCode]:
    return [r.code for r in x.reasons]


def adapters_for(snap, fail_on=None):
    return {
        cs.client_id: FakeDownloadClient(
            DownloadClientConfig(cs.client_id, "c", ClientKind.DELUGE, "http://127.0.0.1:1"),
            torrents=cs.torrents,
            fail_on=fail_on or {},
        )
        for cs in snap.clients
    }


# ------------------------------------------------------------------------------------------- D34


def test_d34_single_file_cross_seed_is_a_candidate() -> None:
    res, _ = run(base())
    x = res[X]
    assert x.superseded and x.reasons[0].code is ReasonCode.SUPERSEDED_CROSS_SEED
    assert x.superseded_at == at(11) and x.instance_ids == (1,)
    assert [p.key for p in x.cross_seed_parents] == [(1, A)] and x.cross_seed_parents[0].present
    assert x.cross_seed_parents[0].files_matched == 1 and x.cross_seed_parents[0].superseded
    assert [m.media for m in x.media] == [MediaRef(1, MediaType.EPISODE, 1)]
    assert "'Show.S01E01.720p.mkv'" in x.reasons[0].message


def test_d34_hardlinks_declared_each_deletes_its_own_data_space_uncertain() -> None:
    ds = decide(base(), cleaning(policy(), hardlinks=True))
    for k in (A, X):
        d = ds[k]
        assert d.status is DecisionStatus.ELIGIBLE and d.delete_data and d.reclaimable_uncertain
        assert d.data_group == ()


def test_d34_without_declaration_removed_together_with_data() -> None:
    ds = decide(base(), cleaning(policy()))
    assert ds[A].data_group == ((1, X),) and ds[X].data_group == ((1, A),)
    for k in (A, X):
        assert ds[k].status is DecisionStatus.ELIGIBLE and ds[k].delete_data and not ds[k].reclaimable_uncertain
        assert ds[k].group_waiting_for == ()
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    assert [a.key[1] for a in p.actions] == [X, A]  # cross-seed first, arr-grabbed last
    assert all(a.delete_data for a in p.actions) and len({a.group for a in p.actions}) == 1
    assert p.actions[0].group is not None


def test_d34_x_waiting_on_its_tracker_parent_waits_for_the_group() -> None:
    """D45: parent eligible, cross-seed waiting -> parent GROUP_WAITING; both go once the cross-seed is eligible."""
    slow = rule(2, patterns=("other.example.net",), seed_hours=24 * 40)
    w = base({"seeding_time": timedelta(days=30)})
    ds = decide(w, cleaning(policy(slow)))
    assert ds[X].status is DecisionStatus.WAITING and ReasonCode.SEED_TIME_NOT_MET in codes(ds[X])
    assert ds[A].status is DecisionStatus.WAITING and codes(ds[A])[0] is ReasonCode.GROUP_WAITING
    assert ds[A].delete_data and ds[A].eligible_at == ds[X].eligible_at
    assert ds[A].group_waiting_for == ((1, X),) and ds[X].group_waiting_for == ()
    assert plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10).actions == ()
    w = base({"seeding_time": timedelta(days=41)})
    ds = decide(w, cleaning(policy(slow)))
    assert ds[A].status is ds[X].status is DecisionStatus.ELIGIBLE and ds[A].delete_data and ds[X].delete_data


# ------------------------------------------------------------------------------------------- D35


def test_d35_episode_matching_a_superseded_single_and_a_current_pack_is_kept() -> None:
    w = World()
    eps = [w.ep(i) for i in (1, 2, 3)]
    names = [f"Show.S01E0{i}.mkv" for i in (1, 2, 3)]
    sizes = [2 * GB + i for i in (1, 2, 3)]
    w.grab(A, eps[0], at(0))
    w.imp(A, eps[0], at(1), "/tv/e1.a.mkv", size=sizes[0])
    pack = h("pack")
    for i, m in enumerate(eps):
        w.grab(pack, m, at(10))
        w.imp(pack, m, at(11), f"/tv/e{i + 1}.pack.mkv", size=sizes[i])
    w.torrent(A, name=names[0], files=(names[0],), file_sizes=(sizes[0],), size_bytes=sizes[0])
    w.torrent(pack, name="Show.S01", files=tuple(f"Show.S01/{n}" for n in names), file_sizes=tuple(sizes),
              size_bytes=sum(sizes))  # fmt: skip
    w.torrent(X, name="Show.S01", save_path="/links/t2", files=tuple(f"Show.S01/{n}" for n in names),
              file_sizes=tuple(sizes), size_bytes=sum(sizes), trackers=OTHER)  # fmt: skip
    res, _ = run(w)
    assert res[A].superseded and not res[pack].superseded
    x = res[X]
    assert not x.superseded and x.reasons[0].code is ReasonCode.CROSS_SEED_PARENT_NOT_SUPERSEDED
    assert "'Show.S01' (still_current" in x.reasons[0].message  # names the still-current parent
    by_key = {p.key[1]: p for p in x.cross_seed_parents}
    assert set(by_key) == {A, pack} and not by_key[pack].superseded and by_key[pack].files_matched == 3
    assert by_key[pack].headline is ReasonCode.STILL_CURRENT


# ------------------------------------------------------------------------------------------- D36/D43/D50


def test_d36_pack_cross_seed_with_unmatched_episodes_is_kept() -> None:
    w = base(x=False)
    files = (f"P/{E1}", "P/Show.S01E02.mkv", "P/Show.S01E03.mkv")
    w.torrent(X, name="P", save_path="/links", files=files, file_sizes=(2 * GB, 3 * GB, 3 * GB), size_bytes=8 * GB)
    x = run(w)[0][X]
    assert not x.superseded and x.reasons[0].code is ReasonCode.CROSS_SEED_UNMATCHED
    assert "2 of 3 media files" in x.reasons[0].message and len(x.cross_seed_parents) == 1


@pytest.mark.parametrize(
    "x_kw",
    [
        {"file_sizes": None},  # file list without sizes (matched through name + total size)
        {"files": None, "file_sizes": None},  # no file list at all
    ],
)
def test_d43_unknown_sizes_are_never_proof(x_kw) -> None:
    x = run(base(x_kw))[0][X]
    assert not x.superseded and x.reasons[0].code is ReasonCode.CROSS_SEED_UNMATCHED
    assert "file sizes unknown" in x.reasons[0].message


def test_d43_no_media_file_means_no_parent_so_unchanged() -> None:
    """SPEC X1 vs D43: a torrent without a media file (>= 1 MiB) can have no parent, so it stays not_grabbed."""
    x = run(base({"files": ("tiny.nfo",), "file_sizes": (500,), "size_bytes": 500, "name": "tiny"}))[0][X]
    assert x.reasons[0].code is ReasonCode.NOT_GRABBED_BY_ARR and x.cross_seed_parents == ()


def test_small_files_are_ignored_on_both_sides() -> None:
    files = (f"P/{E1}", "P/Show.nfo", "P/Show.srt")
    x = run(base({"name": "P", "files": files, "file_sizes": (2 * GB, 900, 700_000), "size_bytes": 2 * GB + 700_900}))
    assert x[0][X].superseded


@pytest.mark.parametrize("x_kw", [{"file_sizes": (2 * GB + 1,), "size_bytes": 2 * GB + 1}, {"files": ("Other.mkv",)}])
def test_d50_no_parent_unchanged(x_kw) -> None:
    x = run(base(x_kw))[0][X]
    assert x.reasons == (run(base(x_kw))[0][X].reasons)
    assert x.reasons[0].code is ReasonCode.NOT_GRABBED_BY_ARR and x.cross_seed_parents == () and not x.superseded


def test_imported_without_grab_is_never_a_cross_seed() -> None:
    w = base()
    w.imp(X, w.ep(2), at(2), "/tv/e2.mkv", size=7)  # an arr imported straight from X (Q2): it may use the data
    assert run(w)[0][X].reasons[0].code is ReasonCode.NOT_GRABBED_BY_ARR


def test_queue_incomplete_and_arr_failure_keep() -> None:
    w = base({"is_complete": False, "progress": 0.5})
    assert codes(run(w)[0][X]) == [ReasonCode.NOT_COMPLETE]
    w = base()
    w.queue(X)
    assert codes(run(w)[0][X]) == [ReasonCode.IN_ARR_QUEUE]
    w = base()
    w.fail_instance(9)
    x = run(w)[0][X]
    assert not x.superseded and ReasonCode.INSTANCE_UNAVAILABLE in codes(x)


# ------------------------------------------------------------------------------------------- D37


def test_d37_two_cross_seeds_follow_their_own_rules() -> None:
    w = base({"seeding_time": timedelta(days=2)})
    w.torrent(Y, name=E1, save_path="/links/t3", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB,
              trackers=("https://third.example.com",), seeding_time=timedelta(days=20))  # fmt: skip
    r2 = rule(2, patterns=("other.example.net",), seed_hours=24 * 10)
    r3 = rule(3, patterns=("third.example.com",), seed_hours=24 * 10)
    ds = decide(w, cleaning(policy(r2, r3), hardlinks=True))
    assert ds[X].rule_id == 2 and ds[X].status is DecisionStatus.WAITING
    assert ds[Y].rule_id == 3 and ds[Y].status is DecisionStatus.ELIGIBLE and ds[Y].delete_data
    assert ds[X].eligible_at != ds[Y].eligible_at


# ------------------------------------------------------------------------------------------- D38-D41 (X6/X7)


def persisted(**kw) -> PersistedParent:
    d = dict(client_id=1, hash=A, name=E1, size_bytes=2 * GB, files=(E1,), file_sizes=(2 * GB,), instance_ids=(1,),
             media=(MediaRef(1, MediaType.EPISODE, 1),), superseded=True, superseded_at=at(11),
             children=((1, X),))  # fmt: skip
    d.update(kw)
    return PersistedParent(**d)


def without_a(x_kw: dict | None = None) -> World:
    w = base(x_kw)
    w.torrents[1] = [t for t in w.torrents[1] if t.hash != A]
    return w


def test_d38_absent_parent_keeps_proving_its_children() -> None:
    w = without_a({"seeding_time": timedelta(days=1)})
    slow = rule(2, patterns=("other.example.net",), seed_hours=24 * 3)
    res, _ = run(w, absent=(persisted(),))
    x = res[X]
    assert x.superseded and x.cross_seed_parents[0].present is False and x.superseded_at == at(11)
    assert decide(w, cleaning(policy(slow)), absent=(persisted(),))[X].status is DecisionStatus.WAITING
    w = without_a({"seeding_time": timedelta(days=4)})
    d = decide(w, cleaning(policy(slow)), absent=(persisted(),))[X]
    assert d.status is DecisionStatus.ELIGIBLE and d.delete_data and d.data_group == ()


def test_absent_parent_proves_only_its_own_children() -> None:
    w = without_a()
    w.torrent(Y, name=E1, save_path="/links/t9", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    res, _ = run(w, absent=(persisted(),))
    assert res[X].superseded and res[Y].reasons[0].code is ReasonCode.NOT_GRABBED_BY_ARR


def test_d39_parent_never_imported_or_still_current() -> None:
    w = base()
    w.grab(Y, w.ep(5), at(3))  # grabbed, never imported
    w.torrent(Y, name="Movie.mkv", files=("Movie.mkv",), file_sizes=(5 * GB,), size_bytes=5 * GB)
    w.torrent(h("c3"), name="Movie.mkv", save_path="/links", files=("Movie.mkv",), file_sizes=(5 * GB,),
              size_bytes=5 * GB)  # fmt: skip
    res, _ = run(w)
    c = res[h("c3")]
    assert c.reasons[0].code is ReasonCode.CROSS_SEED_PARENT_NOT_SUPERSEDED and "never_imported" in c.reasons[0].message
    w = base(x=False)
    w.torrent(X, name="B2", save_path="/links", files=("Show.S01E01.1080p.mkv",), file_sizes=(4 * GB,),
              size_bytes=4 * GB)  # fmt: skip
    x = run(w)[0][X]
    assert x.reasons[0].code is ReasonCode.CROSS_SEED_PARENT_NOT_SUPERSEDED and "still_current" in x.reasons[0].message


def test_d40_same_release_regrabbed_under_another_hash_keeps_the_child() -> None:
    w = without_a()
    m = w.ep(1)
    c = h("again")
    w.grab(c, m, at(20))
    w.imp(c, m, at(21), "/tv/e1.again.mkv", size=2 * GB)  # library file size == the cross-seed's file size
    x = run(w, absent=(persisted(),))[0][X]
    assert not x.superseded and x.reasons[0].code is ReasonCode.CROSS_SEED_PARENT_NOT_SUPERSEDED
    assert "still_current" in x.reasons[0].message and "same release is current again" in x.reasons[0].message
    assert x.cross_seed_parents[0].headline is ReasonCode.STILL_CURRENT and not x.cross_seed_parents[0].superseded


def test_x7b_applies_to_present_parents_too() -> None:
    """A is superseded per 5.2, but the replacing import has exactly the size of the cross-seed's file."""
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/e1.a.mkv", size=2 * GB)
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), "/tv/e1.b.mkv", size=2 * GB)
    w.torrent(A, name=E1, files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    w.torrent(B, name="renamed.mkv", files=("renamed.mkv",), file_sizes=(2 * GB + 5,), size_bytes=2 * GB + 5)
    w.torrent(X, name=E1, save_path="/links", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    res = run(w)[0]
    assert res[A].superseded
    x = res[X]
    assert not x.superseded and "same release is current again" in x.reasons[0].message


def test_d41_parent_removed_while_current_then_upgraded_is_reverified() -> None:
    w = without_a()
    stale = persisted(superseded=False, superseded_at=None)
    x = run(w, absent=(stale,))[0][X]
    assert x.superseded and x.superseded_at == at(11)  # history: A's import replaced by B


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("removed", ReasonCode.MEDIA_REMOVED),
        ("no_file", ReasonCode.MEDIA_FILE_MISSING),
        ("no_instance", ReasonCode.INSTANCE_UNAVAILABLE),
        ("not_superseded", ReasonCode.STILL_CURRENT),
    ],
)
def test_x7_absent_parent_without_history(change, code) -> None:
    w = without_a()
    for inst in w.instances.values():  # the arr history no longer has A's hash
        inst["events"] = [e for e in inst["events"] if e.download_id != A]
    kw = {}
    if change == "removed":
        w.remove_item(w.ep(1))
    elif change == "no_file":
        w.set_file(w.ep(1), None, None)
    elif change == "no_instance":
        kw = {"instance_ids": (7,), "media": (MediaRef(7, MediaType.EPISODE, 1),)}
    elif change == "not_superseded":
        kw = {"superseded": False, "superseded_at": None}
    x = run(w, absent=(persisted(**kw),))[0][X]
    assert not x.superseded and x.cross_seed_parents[0].headline is code


def test_x7_absent_parent_without_history_persisted_verdict_stands() -> None:
    w = without_a()
    for inst in w.instances.values():
        inst["events"] = [e for e in inst["events"] if e.download_id != A]
    assert run(w, absent=(persisted(),))[0][X].superseded


# ------------------------------------------------------------------------------------------- D42/D44


def test_d42_file_lists_incomplete() -> None:
    x = run(base(), complete=False)[0][X]
    assert not x.superseded and x.reasons[0].code is ReasonCode.FILE_LISTS_INCOMPLETE and x.cross_seed_parents


def test_d44_media_server_lists_the_cross_seeds_own_file() -> None:
    w = base({"name": "P", "files": (f"P/{E1}", "P/Show.srt"), "file_sizes": (2 * GB, 40_000),
              "size_bytes": 2 * GB + 40_000})  # fmt: skip
    w.server()
    w.plex_file("/media/tv/e1.1080p.mkv", size=4 * GB)  # the replacement (rescanned)
    w.plex_file("/media/tv/Show.srt", size=40_000, title="Show")  # a file only the cross-seed has
    res, _ = run(w)
    assert res[A].superseded
    x = res[X]
    assert not x.superseded and x.reasons[0].code is ReasonCode.STILL_IN_MEDIA_SERVER and x.media_server_checks


def test_d44_media_server_lists_the_parents_import_path() -> None:
    w = base()
    w.server()
    w.plex_file("/tv/e1.720p.mkv", size=2 * GB)
    res, _ = run(w)
    assert not res[A].superseded
    x = res[X]
    assert not x.superseded and "still_in_media_server" in x.reasons[0].message


def test_x8_absent_parent_import_path_listed() -> None:
    w = without_a()
    w.server()
    w.plex_file("/tv/e1.720p.mkv", size=2 * GB)
    w.plex_file("/tv/e1.1080p.mkv", size=4 * GB)
    assert not run(w, absent=(persisted(),))[0][X].superseded


def test_x8_server_unavailable_keeps() -> None:
    w = base()
    w.server()
    w.plex_file("/tv/e1.1080p.mkv", size=4 * GB)
    w.fail_server(2)
    assert not run(w)[0][X].superseded


# ------------------------------------------------------------------------------------------- D45-D49 groups


def test_d46_manual_mode_only_parent_approved_nothing_runs() -> None:
    ds = decide(base(), cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.MANUAL, approved={(1, A)}, max_actions=10)
    assert p.actions == ()
    reasons = {d.key[1]: d.reason.code for d in p.deferred}
    assert reasons == {X: ReasonCode.NOT_APPROVED, A: ReasonCode.GROUP_INCOMPLETE}
    p = plan(list(ds.values()), mode=Mode.MANUAL, approved={(1, A), (1, X)}, max_actions=10)
    assert [a.key[1] for a in p.actions] == [X, A]


def group_of_three() -> World:
    w = base()
    w.torrent(Y, name=E1, save_path="/links/t3", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    return w


def test_d47_group_larger_than_cap_is_deferred_with_a_message() -> None:
    ds = decide(group_of_three(), cleaning(policy()))
    assert len(ds[A].data_group) == 2
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=2)
    assert p.actions == () and {d.reason.code for d in p.deferred} == {ReasonCode.CAP_REACHED}
    assert "group of 3" in p.deferred[0].reason.message and "raise the limit" in p.deferred[0].reason.message
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=3)
    assert [a.key[1] for a in p.actions] == sorted([X, Y]) + [A]


def test_group_that_does_not_fit_remaining_cap_is_deferred_whole() -> None:
    w = group_of_three()
    m = w.ep(9)
    s1, s2 = h("s1"), h("s2")
    w.grab(s1, m, at(-5))  # superseded earlier than the group: planned first
    w.imp(s1, m, at(-4), "/tv/9a.mkv")
    w.grab(s2, m, at(5))
    w.imp(s2, m, at(6), "/tv/9b.mkv")
    w.torrent(s1, name="single", size_bytes=3 * GB)
    w.torrent(s2, name="single2", size_bytes=3 * GB)
    ds = decide(w, cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=3)
    assert [a.key[1] for a in p.actions] == [s1]
    assert {d.key[1] for d in p.deferred} == {A, X, Y}
    assert "runs next time" in p.deferred[0].reason.message


def test_d48_failing_cross_seed_aborts_the_parent() -> None:
    w = base()
    ds = decide(w, cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    snap = w.snapshot()
    ad = adapters_for(snap, fail_on={X: IntegrationError("boom")})
    results = execute(p, ad, dry_run=False, clock=lambda: NOW)
    assert [(r.planned.key[1], r.status) for r in results] == [(X, ActionStatus.FAILED), (A, ActionStatus.ABORTED)]
    assert all(call[1] != A for call in ad[1].calls)
    assert execute(p, adapters_for(snap), dry_run=True, clock=lambda: NOW)[0].status is ActionStatus.DRY_RUN


def test_group_abort_does_not_leak_into_other_groups() -> None:
    w = base()
    m = w.ep(9)
    s1, s2 = h("s1"), h("s2")
    w.grab(s1, m, at(50))
    w.imp(s1, m, at(51), "/tv/9a.mkv")
    w.grab(s2, m, at(60))
    w.imp(s2, m, at(61), "/tv/9b.mkv")
    w.torrent(s1, name="single", size_bytes=3 * GB)
    w.torrent(s2, name="single2", size_bytes=3 * GB)
    ds = decide(w, cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    results = execute(p, adapters_for(w.snapshot(), fail_on={X: IntegrationError("boom")}), dry_run=False,
                      clock=lambda: NOW)  # fmt: skip
    assert {r.planned.key[1]: r.status for r in results}[s1] is ActionStatus.OK


def test_d49_sharing_with_a_non_candidate_keeps_data() -> None:
    w = base()
    w.torrent(Y, name=E1, save_path="/links/t3", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB,
              category="keep")  # fmt: skip
    pol = cleaning(policy(exclusions=(Exclusion(ExclusionKind.LABEL, "keep"),)))
    ds = decide(w, pol)
    assert ds[Y].status is DecisionStatus.KEEP
    for k in (A, X):
        assert ds[k].status is DecisionStatus.ELIGIBLE and not ds[k].delete_data
        assert ReasonCode.POSSIBLE_LINKED_COPY in codes(ds[k])
    ds = decide(w, cleaning(policy(exclusions=(Exclusion(ExclusionKind.LABEL, "keep"),), cross=CrossSeedPolicy.SKIP)))
    assert ds[A].status is ds[X].status is DecisionStatus.KEEP


def test_d49_same_path_with_an_unproven_torrent() -> None:
    w = base(x=False)
    files = (f"P/{E1}", "P/Show.S01E02.mkv")
    w.torrent(X, name="P", files=files, file_sizes=(2 * GB, 3 * GB), size_bytes=5 * GB)  # unproven (E02 unmatched)
    w.torrent(Y, name=E1, save_path="/downloads/P", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    res, _ = run(w)
    assert not res[X].superseded and res[Y].superseded  # Y lies inside X's data
    d = decide(w, cleaning(policy()))[Y]
    assert d.status is DecisionStatus.ELIGIBLE and not d.delete_data and (1, X) in d.data_group


def test_skip_policy_never_blocks_a_whole_group() -> None:
    ds = decide(base(), cleaning(policy(cross=CrossSeedPolicy.SKIP)))
    assert ds[A].status is ds[X].status is DecisionStatus.ELIGIBLE and ds[A].delete_data and ds[X].delete_data


def test_member_whose_rule_keeps_data_blocks_the_group() -> None:
    keep_data = rule(2, patterns=("other.example.net",), action=RuleAction.REMOVE_KEEP_DATA)
    ds = decide(base(), cleaning(policy(keep_data)))
    assert ds[X].action is RuleAction.REMOVE_KEEP_DATA and not ds[A].delete_data


def test_same_path_cross_seed_group_deletes_data_once_last() -> None:
    """A cross-seed at the same path (same files): the earlier member is removed without data, the last deletes."""
    w = base({"save_path": "/downloads"})
    ds = decide(w, cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    assert [(a.key[1], a.delete_data, a.action) for a in p.actions] == [
        (X, False, RuleAction.REMOVE_KEEP_DATA),
        (A, True, RuleAction.REMOVE_WITH_DATA),
    ]


def test_cross_client_group_earlier_member_keeps_data() -> None:
    w = base({"save_path": "/data"}, x=True)
    w.torrents[1] = [t for t in w.torrents[1] if t.hash != X]
    w.torrent(X, client=2, name=E1, save_path="/data/links", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    ds = decide(w, cleaning(policy()))
    assert ds[A].data_group == ((2, X),)
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    assert [(a.key, a.delete_data) for a in p.actions] == [((2, X), False), ((1, A), True)]


def test_setting_off_in_policy_keeps_rc1_sharing_even_with_cross_seed_input() -> None:
    ds = decide(base(), policy())
    assert ds[X].data_group == () and not ds[X].delete_data and not ds[A].delete_data


def test_superseded_at_is_the_latest_parent() -> None:
    """X5: a pack cross-seed proven by two superseded singles takes the later supersession time."""
    w = base(x=False)
    m2 = w.ep(2)
    a2, b2 = h("a2"), h("b2")
    w.grab(a2, m2, at(2))
    w.imp(a2, m2, at(3), "/tv/e2.a.mkv", size=3 * GB)
    w.grab(b2, m2, at(40))
    w.imp(b2, m2, at(41), "/tv/e2.b.mkv", size=5 * GB)
    w.torrent(a2, name="Show.S01E02.mkv", files=("Show.S01E02.mkv",), file_sizes=(3 * GB,), size_bytes=3 * GB)
    w.torrent(b2, name="b2.mkv", files=("b2.mkv",), file_sizes=(5 * GB,), size_bytes=5 * GB)
    files = (f"P/{E1}", "P/Show.S01E02.mkv")
    w.torrent(X, name="P", save_path="/links", files=files, file_sizes=(2 * GB, 3 * GB), size_bytes=5 * GB)
    x = run(w)[0][X]
    assert x.superseded and x.superseded_at == at(41) and len(x.cross_seed_parents) == 2
    assert {m.media.media_id for m in x.media} == {1, 2}


def test_member_aborted_by_its_client_aborts_the_rest_of_the_group() -> None:
    """X11: ABORTED counts like FAILED: the cross-seed's client failed earlier, so the grabbed parent in another
    client is not attempted either."""
    from arrjanitor.contracts.errors import ServiceUnreachableError

    w = base(x=False)
    w.torrents[1] = [t for t in w.torrents[1] if t.hash != A]
    w.torrent(A, client=2, name=E1, save_path="/data", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    w.torrent(X, name=E1, save_path="/links", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB)
    m = w.ep(9)
    s1, s2 = h("s1"), h("s2")
    w.grab(s1, m, at(-5))  # superseded before the group: runs first, on client 1
    w.imp(s1, m, at(-4), "/tv/9a.mkv")
    w.grab(s2, m, at(5))
    w.imp(s2, m, at(6), "/tv/9b.mkv")
    w.torrent(s1, name="single", size_bytes=3 * GB)
    w.torrent(s2, client=2, name="single2", size_bytes=3 * GB)
    ds = decide(w, cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.AUTO, approved=(), max_actions=10)
    assert [a.key for a in p.actions] == [(1, s1), (1, X), (2, A)]
    results = execute(p, adapters_for(w.snapshot(), fail_on={s1: ServiceUnreachableError("down")}), dry_run=False,
                      clock=lambda: NOW)  # fmt: skip
    assert [r.status for r in results] == [ActionStatus.FAILED, ActionStatus.ABORTED, ActionStatus.ABORTED]
    assert "same data" in (results[2].error or "")


def test_manual_mode_only_cross_seed_approved_nothing_runs() -> None:
    ds = decide(base(), cleaning(policy()))
    p = plan(list(ds.values()), mode=Mode.MANUAL, approved={(1, X)}, max_actions=10)
    assert p.actions == ()
    assert {d.key[1]: d.reason.code for d in p.deferred} == {A: ReasonCode.NOT_APPROVED, X: ReasonCode.GROUP_INCOMPLETE}


def test_group_with_a_member_missing_from_the_plan_input_is_held_whole() -> None:
    """The runner may hold a member back (file lists still indexing): the rest of its group must not run."""
    ds = decide(group_of_three(), cleaning(policy()))
    held = [d for k, d in ds.items() if k != Y]
    p = plan(held, mode=Mode.AUTO, approved=(), max_actions=10)
    assert p.actions == () and {d.reason.code for d in p.deferred} == {ReasonCode.GROUP_INCOMPLETE}
    assert {d.key[1] for d in p.deferred} == {A, X}


def test_fallback_group_lists_only_blocking_sharers() -> None:
    """Not removable as a whole: data_group = direct sharers; declared hardlink copies do not block."""
    w = base()
    w.torrent(Y, name=E1, save_path="/links/t3", files=(E1,), file_sizes=(2 * GB,), size_bytes=2 * GB,
              category="keep")  # fmt: skip
    excl = (Exclusion(ExclusionKind.LABEL, "keep"),)
    ds = decide(w, cleaning(policy(exclusions=excl)))
    assert ds[A].data_group == ((1, X), (1, Y)) and ds[A].group_waiting_for == ()
    ds = decide(w, cleaning(policy(exclusions=excl), hardlinks=True))
    assert ds[A].data_group == () and ds[A].delete_data and ds[A].reclaimable_uncertain
