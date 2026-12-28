"""SPEC 5.7 U4-U10: unregistered torrents from detection to planned action. All tracker names are invented."""

from __future__ import annotations

import dataclasses
import inspect
import time
from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.engine import UNREGISTERED_CHECK, EngineProtocol
from arrjanitor.contracts.models import (
    ActionStatus,
    CandidateKind,
    CrossSeedPolicy,
    DataChoice,
    DecisionStatus,
    Exclusion,
    ExclusionKind,
    Mode,
    ReasonCode,
    RuleAction,
    TrackerState,
    UnreadClient,
)
from arrjanitor.engine import CAPABILITIES, detect, evaluate, execute, plan

from ._unreg import GONE, HOST, NOW, edit, status, turned_on, unregister, vanish, watch
from ._world import World, at, cleaning, h, hardlinks, policy, rule, with_cross_seeds
from .test_cross_seeds import adapters_for

GB = 1 << 30
A, B, X = h("a"), h("b"), h("c1")
KA, KX = (1, A), (1, X)
E1, E2 = "Show.S01E01.720p.mkv", "Show.S01E01.1080p.mkv"
STRICT = policy(rule(1, patterns=("example.org",), seed_hours=10**6))  # the superseded path never gets eligible
SKIP = dataclasses.replace(STRICT, cross_seed_policy=CrossSeedPolicy.SKIP)


def one_file(name: str = E1, size: int = 2 * GB, **kw) -> dict:
    return dict(name=name, files=(name,), file_sizes=(size,), size_bytes=size) | kw


def upgraded(**kw) -> World:
    """A was imported and then replaced by B's file; only A is in the client."""
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/e1.720p.mkv", size=2 * GB)
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), "/tv/e1.1080p.mkv", size=4 * GB)
    w.torrent(A, **one_file(**kw))
    return w


def current(**kw) -> World:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/e1.720p.mkv", size=2 * GB)
    w.torrent(A, **one_file(**kw))
    return w


def decide(snap, pol=STRICT, now=NOW, key=KA):
    return {d.assessment.key: d for d in evaluate(detect(snap, now), snap, pol, now)}.get(key)


def actions(snap, pol=STRICT, *, mode=Mode.AUTO, approved=(), now=NOW, cap=100):
    return plan(evaluate(detect(snap, now), snap, pol, now), mode=mode, approved=approved, max_actions=cap)


def codes(d) -> list[ReasonCode]:
    return [r.code for r in d.reasons]


def test_capability_and_signatures() -> None:
    assert UNREGISTERED_CHECK in CAPABILITIES
    for name in ("classify_message", "classify_trackers", "tracker_holds"):
        expected = list(inspect.signature(getattr(EngineProtocol, name)).parameters)[1:]
        assert list(inspect.signature(getattr(engine, name)).parameters) == expected, name


def test_replaced_everywhere_deletes_data_after_approval() -> None:
    snap = unregister(upgraded().snapshot(), [KA])
    d = decide(snap)
    assert (d.status, d.kind, d.data_choice) == (
        DecisionStatus.ELIGIBLE, CandidateKind.UNREGISTERED, DataChoice.DELETE,
    )  # fmt: skip
    assert d.requires_approval and d.delete_data and d.action is RuleAction.REMOVE_WITH_DATA
    assert (d.rule_id, d.rule_name, d.tracker_host, d.reclaimable_bytes) == (None, None, HOST, 2 * GB)
    assert codes(d) == [ReasonCode.ELIGIBLE, ReasonCode.UNREGISTERED]
    assert "no media server is configured" in d.reasons[0].message and GONE in d.reasons[1].message
    ua = d.assessment.unregistered
    assert (ua.host, ua.message, ua.scans, ua.all_trackers) == (HOST, GONE, 50, True)


@pytest.mark.parametrize("mode", list(Mode))
def test_every_removal_needs_its_own_approval(mode) -> None:
    snap = unregister(upgraded().snapshot(), [KA])
    p = actions(snap, mode=mode)
    assert p.actions == ()
    assert [x.reason.code for x in p.deferred] == [
        ReasonCode.REPORT_MODE if mode is Mode.REPORT else ReasonCode.NOT_APPROVED
    ]
    assert actions(snap, mode=mode, approved=[(1, B), (2, A)]).actions == ()
    p = actions(snap, mode=mode, approved=[KA])
    if mode is Mode.REPORT:
        assert p.actions == ()
        return
    (act,) = p.actions
    assert act.delete_data and act.rule_id is None and act.group is None
    assert act.superseded_at == NOW - timedelta(days=10)  # the start of the streak is the ordering time
    assert actions(snap, mode=mode, approved=[KA], cap=0).deferred[0].reason.code is ReasonCode.CAP_REACHED


def test_plan_asks_for_approval_even_if_the_flag_is_lost() -> None:
    d = dataclasses.replace(decide(unregister(upgraded().snapshot(), [KA])), requires_approval=False)
    assert plan([d], mode=Mode.AUTO, approved=(), max_actions=9).actions == ()


@pytest.mark.parametrize("dry", [True, False])
@pytest.mark.parametrize("delete", [True, False])
def test_execute_dry_and_real(dry, delete) -> None:
    snap = unregister(upgraded().snapshot(), [KA], choices={KA: delete})
    p = actions(snap, approved=[KA])
    adapters = adapters_for(snap)
    (res,) = execute(p, adapters, dry_run=dry, clock=lambda: NOW)
    if dry:
        assert res.status is ActionStatus.DRY_RUN and adapters[1].calls == []
    else:
        assert res.status is ActionStatus.OK and adapters[1].calls == [("remove", A, {"delete_data": delete})]


# ------------------------------------------------------------------------------ U4, U5, U6: waiting


@pytest.mark.parametrize(
    ("w", "ok"),
    [
        (watch(2, 3), True),
        (watch(1.99, 300), False),
        (watch(300, 2), False),
        (watch(-1, 50), False),  # clock skew
    ],
)
def test_persistence(w, ok) -> None:
    d = decide(unregister(upgraded().snapshot(), [KA], w))
    assert (d.status is DecisionStatus.ELIGIBLE) is ok
    assert ok or ReasonCode.UNREGISTERED_NOT_PERSISTENT in codes(d)


def test_time_left_is_shown_and_missing_scans_are_not_guessed() -> None:
    snap = current().snapshot()
    d = decide(unregister(snap, [KA], watch(1, 5)))
    assert d.kind is CandidateKind.UNREGISTERED and d.eligible_at == NOW + timedelta(days=1)
    assert decide(unregister(snap, [KA], watch(5, 1))).eligible_at is None


def test_without_a_stored_streak_it_waits() -> None:
    snap = turned_on(unregister(current().snapshot(), [KA]))
    d = decide(snap)
    assert d.status is DecisionStatus.WAITING and ReasonCode.UNREGISTERED_NOT_PERSISTENT in codes(d)


@pytest.mark.parametrize("statuses", [None, (status("", state=TrackerState.UPDATING),)])
def test_a_streak_not_confirmed_in_this_scan_waits(statuses) -> None:
    snap = unregister(current().snapshot(), [KA])
    snap = edit(snap, lambda t: dataclasses.replace(t, tracker_status=statuses))
    d = decide(snap)
    assert d.status is DecisionStatus.WAITING and codes(d)[0] is ReasonCode.UNREGISTERED_NOT_CONFIRMED
    assert d.eligible_at is None and actions(snap, approved=[KA]).actions == ()
    # without a streak there is nothing to wait for
    assert decide(turned_on(snap)) is None


@pytest.mark.parametrize("message", ["timed out", "Unregistered torrent pass", "something else", ""])
def test_any_other_answer_is_no_candidate(message) -> None:
    snap = unregister(current().snapshot(), [KA])
    snap = edit(snap, lambda t: dataclasses.replace(t, tracker_status=(status(message),)))
    assert decide(snap) is None  # even though the caller still holds a streak
    assert detect(snap, NOW)[0].unregistered is None


def test_other_trackers_not_shown_waits() -> None:
    snap = unregister(current().snapshot(), [KA])
    two = edit(snap, lambda t: dataclasses.replace(t, tracker_status=(status(host=None),), tracker_count=2))
    d = decide(two)
    assert d.status is DecisionStatus.WAITING and codes(d)[0] is ReasonCode.UNREGISTERED_OTHER_TRACKERS
    assert actions(two, approved=[KA]).actions == ()


def test_outage_guard_holds_and_release_lets_go() -> None:
    w = current()
    keys = [KA, *((1, w.torrent(h(i), **one_file(f"m{i}.mkv", GB + i)).hash) for i in range(1, 6))]
    snap = unregister(w.snapshot(), keys, watch(5))
    d = decide(snap)
    assert d.status is DecisionStatus.WAITING and codes(d)[0] is ReasonCode.UNREGISTERED_TRACKER_HOLD
    assert actions(snap, approved=keys).actions == ()
    free = unregister(w.snapshot(), keys, watch(5, guard_released=True))
    assert {x.key for x in actions(free, approved=keys).actions} == set(keys)


def test_a_failed_source_stops_it_and_keeps_the_data() -> None:
    for fail in (lambda w: w.fail_instance(2), lambda w: w.fail_server(1)):
        w = upgraded()
        fail(w)
        snap = unregister(w.snapshot(), [KA], choices={KA: True})
        d = decide(snap)
        assert d.status is DecisionStatus.WAITING and d.data_choice is DataChoice.KEEP_REQUIRED and not d.delete_data


def test_came_back_in_this_scan_needs_one_more() -> None:
    snap = unregister(current().snapshot(), [KA])
    back = dataclasses.replace(snap, reappeared={KA: NOW})
    d = decide(back)
    assert d.status is DecisionStatus.WAITING and codes(d)[0] is ReasonCode.GRACE_NOT_ELAPSED
    assert decide(back, now=NOW + timedelta(seconds=1)).status is DecisionStatus.ELIGIBLE


# -------------------------------------------------------------------------------------- U7: the data


def kept(d, choice, text: str) -> None:
    assert d.data_choice is choice, d
    assert not d.delete_data and d.action is RuleAction.REMOVE_KEEP_DATA and d.reclaimable_bytes == 0
    (why,) = [r.message for r in d.reasons if r.code is ReasonCode.UNREGISTERED_DATA_KEPT]
    assert text in why, why


def required(w_or_snap, text: str, pol=STRICT) -> None:
    """The data stays, and the owner's choice to delete it changes nothing."""
    snap = w_or_snap.snapshot() if isinstance(w_or_snap, World) else w_or_snap
    for choices in ({}, {KA: True}):
        on = unregister(snap, [KA], choices=choices)
        kept(decide(on, pol), DataChoice.KEEP_REQUIRED, text)
        assert not any(x.delete_data for x in actions(on, pol, approved=[KA]).actions)


def test_library_still_uses_it() -> None:
    required(current(), "1 episode use it")


def test_library_file_of_unknown_origin() -> None:
    w = current()
    w.set_file(w.ep(1), "/tv/other.mkv", at(5000), size=7)
    required(w, "may use it")


def test_in_arr_queue() -> None:
    w = upgraded()
    w.queue(A.upper())
    required(w, "queue")


def test_media_server_lists_it_by_path_or_name_and_size() -> None:
    for path, size in (("/tv/e1.720p.mkv", 5), (f"/elsewhere/{E1}", 2 * GB)):
        w = upgraded()
        w.server()
        w.plex_file(path, size)
        required(w, "home lists a file")
    w = World()  # no arr ever saw it: name and size only
    w.torrent(A, **one_file())
    w.server()
    w.plex_file(f"/films/{E1}", 2 * GB)
    required(w, "home lists a file")


def test_media_server_file_of_unknown_size_or_inside_the_data() -> None:
    w = upgraded()
    w.server()
    w.plex_file(f"/films/{E1}", None)
    required(w, "home lists a file")
    w = upgraded(name="Pack", files=("Pack/other.mkv",))
    w.server(mappings=(("/data", "/downloads"),))
    w.plex_file("/data/Pack/renamed by hand.mkv", 77)
    required(w, "home lists a file")


def test_media_server_that_lists_something_else_allows_the_delete() -> None:
    w = upgraded()
    w.server()
    w.plex_file("/tv/e1.1080p.mkv", 4 * GB)
    d = decide(unregister(w.snapshot(), [KA]))
    assert d.data_choice is DataChoice.DELETE and "no media server" not in d.reasons[0].message
    assert len(d.assessment.media_server_checks) == 1


def test_library_that_points_into_the_download_folder() -> None:
    w = World()  # never grabbed, added to the library by hand where it lies
    w.torrent(A, **one_file())
    w.set_file(w.ep(3), f"/downloads/{E1}", at(3), size=5)
    required(w, "uses a file in this torrent's data")


def test_same_release_current_through_another_download() -> None:
    w = upgraded()
    w.imp(h("d"), w.ep(1), at(50), "/tv/e1.again.mkv", size=2 * GB)
    required(w, "same size")


@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize(
    "other",
    [
        {},  # same folder
        {"save_path": "/links"},  # another folder: maybe a link
        {"client": 2, "save_path": "/data"},  # another client
    ],
)
def test_u10_cross_seed_registered_elsewhere_keeps_the_data(other, declared) -> None:
    w = upgraded()
    w.torrent(X, **one_file(trackers=("https://b.example/a",)), **other)
    snap = w.snapshot()
    required(snap, "other torrent(s) use the same data", hardlinks(STRICT, declared))
    both = {d.assessment.key for d in evaluate(detect(snap, NOW), snap, STRICT, NOW)}
    assert (other.get("client", 1), X) not in both  # the cross-seed itself is no candidate


def test_client_that_was_not_read() -> None:
    w = upgraded()
    t = dataclasses.replace(w.torrents[1][0], client_id=9, hash=X)
    snap = dataclasses.replace(w.snapshot(), unread_clients=(UnreadClient(9, "spare", "disabled", at(9), (t,)),))
    required(snap, "spare")


@pytest.mark.parametrize(
    ("kw", "text"),
    [
        ({"files": None, "file_sizes": None}, "file list of this torrent is not known"),
        ({"files": (), "file_sizes": (), "file_list_problem": "file 3 has no name"}, "no usable file list"),
        ({"file_sizes": (None,)}, "how large"),
        ({"content_path": ""}, "where the data is"),
    ],
)
def test_unknown_files_or_path(kw, text) -> None:
    required(upgraded(**kw), text)


def last_copy(w: World) -> None:
    w.set_file(w.ep(1), None, None)


@pytest.mark.parametrize(
    ("change", "text"),
    [
        (last_copy, "last copy"),
        (lambda w: w.remove_item(w.ep(1)), "last copy"),
        (lambda w: w.grab(A, w.ep(2, 2), at(2)), "never imported"),  # a second instance never imported it
    ],
)
def test_kept_unless_the_owner_decides_otherwise(change, text) -> None:
    w = upgraded()
    w.instance(2)
    change(w)
    snap = w.snapshot()
    kept(decide(unregister(snap, [KA])), DataChoice.KEEP, text)
    chosen = decide(unregister(snap, [KA], choices={KA: True}))
    assert chosen.delete_data and chosen.data_choice is DataChoice.KEEP and chosen.requires_approval
    kept(decide(unregister(snap, [KA], choices={KA: False})), DataChoice.KEEP, text)
    kept(decide(unregister(snap, [KA], choices={KA: 1})), DataChoice.KEEP, text)  # only a real True deletes


def test_files_never_imported_are_kept_by_default() -> None:
    w = upgraded(name="Pack", files=(E1, "Show.S01E02.mkv"), file_sizes=(2 * GB, 2 * GB))
    w.whole_imports = False
    snap = unregister(w.snapshot(), [KA])
    kept(decide(snap), DataChoice.KEEP, "1 video file(s)")
    assert ReasonCode.UNACCOUNTED_FILES in codes(decide(snap))
    assert decide(unregister(snap, [KA], choices={KA: True})).delete_data


def test_never_grabbed_or_incomplete_is_kept_by_default() -> None:
    w = World()
    w.torrent(A, **one_file())
    kept(decide(unregister(w.snapshot(), [KA])), DataChoice.KEEP, "no Sonarr/Radarr instance grabbed")
    snap = unregister(upgraded(is_complete=False, progress=0.5).snapshot(), [KA])
    kept(decide(snap), DataChoice.KEEP, "not complete")


def test_an_import_without_a_grab_counts_as_a_user() -> None:
    w = World()
    w.imp(A, w.ep(1), at(1), "/tv/e1.mkv", size=2 * GB)
    w.torrent(A, **one_file())
    required(w, "1 episode use it")
    a = detect(w.snapshot(), NOW)[0]
    assert a.media == ()  # as before while the setting is off


def test_owner_can_keep_what_would_be_deleted() -> None:
    d = decide(unregister(upgraded().snapshot(), [KA], choices={KA: False}))
    kept(d, DataChoice.DELETE, "you chose")
    assert d.status is DecisionStatus.ELIGIBLE


# ------------------------------------------------------------------------- 6.4c, permanent regressions


def pair() -> World:
    w = upgraded()
    w.torrent(X, **one_file(trackers=("https://b.example/a",)))  # cross-seed in the same folder
    return w


LAX = policy()


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("on", [False, True])
def test_cross_seed_listed_keeps_data_and_missing_never_deletes_it(on, cross) -> None:
    """Permanent regression. The same scan with the cross-seed missing from the list must not delete its data."""
    snap, pol = pair().snapshot(), LAX
    if cross:
        snap, pol = with_cross_seeds(snap), cleaning(pol)
        snap = edit(snap, lambda t: dataclasses.replace(t, is_complete=False) if t.hash == X else t)
    for p in (pol, dataclasses.replace(STRICT, clean_cross_seeds=cross)):
        listed = unregister(snap, [KA], choices={KA: True}) if on else snap
        approved = [KA]
        for x in actions(listed, p, approved=approved).actions:
            assert x.action is RuleAction.REMOVE_KEEP_DATA and not x.delete_data
        missing = vanish(listed, KX)
        assert actions(missing, p, approved=approved).actions == ()
        d = decide(missing, p)
        assert d.status is DecisionStatus.WAITING and d.shares_data_with_vanished == (KX,)
        assert ReasonCode.VANISHED_SHARER in codes(d)
    assert actions(listed if on else snap, pol, approved=[KA]).actions  # not vacuous


@pytest.mark.parametrize(
    "other", [{}, {"save_path": "/links"}, {"client": 2, "save_path": "/data"}, {"content_path": "/downloads"}]
)
def test_vanished_sharer_waits_until_its_hold_ends(other) -> None:
    w = upgraded()
    key = (other.get("client", 1), X)
    w.torrent(X, **{**one_file("Other name.mkv" if "content_path" in other else E1), **other})
    if key[0] == 2:
        w.torrent(h(77), client=2, name="unrelated")
    snap = vanish(w.snapshot(), key, hours_left=5)
    for pol in (LAX, hardlinks(LAX)):
        d = decide(snap, pol)
        assert d.status is DecisionStatus.WAITING and codes(d) == [ReasonCode.VANISHED_SHARER]
        assert d.shares_data_with_vanished == (key,) and d.eligible_at == NOW + timedelta(hours=5)
        assert f"client{key[0]}" in d.reasons[0].message
        assert decide(snap, pol, now=NOW + timedelta(hours=5)).status is DecisionStatus.ELIGIBLE
    keeps = policy(default=rule(9, default=True, action=RuleAction.REMOVE_KEEP_DATA))
    d = decide(snap, keeps)  # nothing is deleted, nothing to wait for
    assert d.status is DecisionStatus.ELIGIBLE and d.shares_data_with_vanished == ()


def test_unrelated_or_returned_torrents_do_not_hold() -> None:
    w = upgraded()
    w.torrent(X, **one_file("Something else.mkv", GB), content_path="/other/Something else.mkv", save_path="/other")
    assert decide(vanish(w.snapshot(), KX), LAX).status is DecisionStatus.ELIGIBLE
    snap = pair().snapshot()
    both = dataclasses.replace(snap, vanished=vanish(snap, KX).vanished)  # listed again: judged as listed
    d = decide(both, LAX)
    assert d.status is DecisionStatus.ELIGIBLE and not d.delete_data and d.shares_data_with_vanished == ()


def test_vanished_sharer_makes_its_data_group_wait() -> None:
    """A and its cross-seed X would be removed together; a third torrent with the same data vanished."""
    w = pair()
    w.torrent(h("c9"), **one_file(), save_path="/links")
    snap, pol = with_cross_seeds(w.snapshot()), cleaning(LAX)
    assert len(actions(snap, pol).actions) == 3
    gone = vanish(snap, (1, h("c9")))
    assert actions(gone, pol).actions == ()
    for key in (KA, KX):
        d = decide(gone, pol, key=key)
        assert d.status is DecisionStatus.WAITING and ReasonCode.VANISHED_SHARER in codes(d)
        assert d.group_waiting_for and d.eligible_at == NOW + timedelta(hours=20)


def test_vanished_holds_only_the_member_it_touches_and_so_the_group() -> None:
    w = pair()
    w.torrent(h("d1"), **one_file("Extra.mkv", GB))
    # X also holds Extra.mkv; the vanished torrent shares only that file with X
    w.torrents[1][1] = dataclasses.replace(
        w.torrents[1][1], files=(E1, "Extra.mkv"), file_sizes=(2 * GB, GB), size_bytes=3 * GB
    )
    m = w.ep(2)
    w.grab(h("e1"), m, at(0))
    w.imp(h("e1"), m, at(1), "/tv/x.mkv", size=GB)
    w.imp(h("e2"), m, at(2), "/tv/y.mkv", size=9 * GB)
    w.torrent(h("e1"), **one_file("Extra.mkv", GB), save_path="/third")
    snap, pol = with_cross_seeds(vanish(w.snapshot(), (1, h("d1")))), cleaning(LAX)
    assert actions(snap, pol).actions == ()


# ------------------------------------------------------------------------------- 6.1, 6.2, 6.6


def test_no_tracker_host_waits() -> None:
    snap = upgraded(trackers=()).snapshot()
    d = decide(snap, LAX)
    assert d.status is DecisionStatus.WAITING and codes(d) == [ReasonCode.NO_TRACKER_HOST]
    assert (d.rule_id, d.rule_name, d.tracker_host, d.eligible_at) == (9999, "default", None, None)
    assert "never removed automatically" in d.reasons[0].message
    assert actions(snap, LAX, approved=[KA]).actions == ()
    slow = policy(default=rule(9, default=True, seed_hours=10**6, grace_hours=10**6))
    assert codes(decide(snap, slow)) == [
        ReasonCode.NO_TRACKER_HOST, ReasonCode.GRACE_NOT_ELAPSED, ReasonCode.SEED_TIME_NOT_MET,
    ]  # fmt: skip


def test_grace_starts_again_when_it_came_back() -> None:
    back = NOW - timedelta(hours=10)
    snap = dataclasses.replace(upgraded().snapshot(), reappeared={KA: back})
    day = policy(default=rule(9, default=True, grace_hours=24))
    d = decide(snap, day)
    assert codes(d) == [ReasonCode.GRACE_NOT_ELAPSED] and d.eligible_at == back + timedelta(hours=24)
    assert decide(snap, day, now=back + timedelta(hours=24)).status is DecisionStatus.ELIGIBLE
    old = dataclasses.replace(snap, reappeared={KA: at(5)})  # before it was superseded: no effect
    assert decide(old, day, now=at(35)).status is DecisionStatus.ELIGIBLE
    assert decide(old, day, now=at(34)).status is DecisionStatus.WAITING


def test_never_eligible_in_the_scan_that_finds_it_again() -> None:
    snap = dataclasses.replace(upgraded().snapshot(), reappeared={KA: NOW})
    d = decide(snap, LAX)
    assert d.status is DecisionStatus.WAITING and codes(d) == [ReasonCode.GRACE_NOT_ELAPSED]
    assert "one more scan" in d.reasons[0].message and actions(snap, LAX, approved=[KA]).actions == ()
    assert decide(snap, LAX, now=NOW + timedelta(seconds=1)).status is DecisionStatus.ELIGIBLE


# ------------------------------------------------------------------------ U8, U9: rules and both kinds


def test_exclusions_and_skip_keep_it() -> None:
    label = dataclasses.replace(STRICT, exclusions=(Exclusion(ExclusionKind.LABEL, "SONARR"),))
    by_hash = dataclasses.replace(STRICT, exclusions=(Exclusion(ExclusionKind.HASH, A.upper()),))
    for w in (upgraded(), current()):
        snap = unregister(w.snapshot(), [KA])
        for pol, code in ((label, ReasonCode.EXCLUDED_LABEL), (by_hash, ReasonCode.EXCLUDED_HASH)):
            d = decide(snap, pol)
            assert d.status is DecisionStatus.KEEP and d.action is None and codes(d)[0] is code
            assert actions(snap, pol, approved=[KA]).actions == ()
    w = current()
    w.torrent(X, **one_file())
    d = decide(unregister(w.snapshot(), [KA]), SKIP)
    assert d.status is DecisionStatus.KEEP and codes(d)[0] is ReasonCode.CROSS_SEED_SKIPPED
    assert d.shares_data_with == (X,)


def test_tracker_rules_do_not_apply() -> None:
    d = decide(unregister(current(seeding_time=timedelta(0), ratio=0.0).snapshot(), [KA]))
    assert d.status is DecisionStatus.ELIGIBLE and d.rule_id is None


def test_superseded_wins_when_eligible_by_its_own_rules() -> None:
    snap = upgraded().snapshot()
    d = decide(unregister(snap, [KA]), LAX)
    plain = decide(snap, LAX)
    assert d.kind is CandidateKind.SUPERSEDED and not d.requires_approval
    assert dataclasses.replace(d, assessment=plain.assessment) == plain
    assert len(actions(unregister(snap, [KA]), LAX).actions) == 1  # automatic mode still acts alone


def test_both_wait_stays_superseded_and_says_why() -> None:
    d = decide(unregister(upgraded().snapshot(), [KA], watch(1, 2)))
    assert d.kind is CandidateKind.SUPERSEDED and d.rule_id == 1 and not d.requires_approval
    assert codes(d) == [
        ReasonCode.SEED_TIME_NOT_MET, ReasonCode.UNREGISTERED_NOT_PERSISTENT, ReasonCode.UNREGISTERED,
    ]  # fmt: skip


@pytest.mark.parametrize("action", [RuleAction.PAUSE, RuleAction.TAG])
def test_pause_and_tag_rules_give_way(action) -> None:
    """They do not remove what the tracker has already deleted."""
    pol = policy(default=rule(9, default=True, action=action, tag="old"))
    snap = upgraded().snapshot()
    d = decide(unregister(snap, [KA]), pol)
    assert d.kind is CandidateKind.UNREGISTERED and d.status is DecisionStatus.ELIGIBLE and d.requires_approval
    assert actions(unregister(snap, [KA]), pol).actions == ()
    # while the unregistered path waits, the rule does its own thing
    d = decide(unregister(snap, [KA], watch(1, 2)), pol)
    assert d.kind is CandidateKind.SUPERSEDED and d.action is action


def test_change_of_kind_is_visible_and_each_kind_asks_for_itself() -> None:
    """The caller must drop an approval when ``kind`` changes (6.6); the engine shows the kind in every decision."""
    snap, wait, ready = upgraded().snapshot(), NOW - timedelta(days=30), NOW
    pol = policy(default=rule(9, default=True, seed_hours=24 * 61))
    slow = edit(snap, lambda t: dataclasses.replace(t, seeding_time=None, completed_at=wait - timedelta(days=31)))
    kinds = []
    for on, now in ((True, wait), (True, ready), (False, ready), (False, wait)):
        s = unregister(slow, [KA], watch(200)) if on else slow
        d = decide(s, pol, now)
        kinds.append((d.kind, d.status, d.requires_approval))
    un = (CandidateKind.UNREGISTERED, DecisionStatus.ELIGIBLE, True)
    sup = (CandidateKind.SUPERSEDED, DecisionStatus.ELIGIBLE, False)
    assert kinds == [un, sup, sup, (CandidateKind.SUPERSEDED, DecisionStatus.WAITING, False)]


def test_an_unregistered_member_never_acts_as_part_of_a_group() -> None:
    """A is unregistered and would wait for its seed time together with X: it can go now, the data stays for X."""
    w = pair()
    snap = with_cross_seeds(unregister(w.snapshot(), [KA]))
    pol = dataclasses.replace(STRICT, clean_cross_seeds=True)
    d = decide(snap, pol)
    assert d.kind is CandidateKind.UNREGISTERED and d.data_group == () and not d.delete_data
    p = actions(snap, pol, approved=[KA, KX])
    assert [(x.key, x.delete_data) for x in p.actions] == [(KA, False)]


def test_cross_seed_that_is_unregistered_itself_keeps_data_by_default() -> None:
    w = upgraded()
    w.torrent(X, **one_file(), save_path="/links")
    snap = with_cross_seeds(w.snapshot())
    snap = unregister(snap, [KX])
    d = decide(snap, dataclasses.replace(STRICT, clean_cross_seeds=True), key=KX)
    assert d.data_choice is DataChoice.KEEP_REQUIRED  # A is still there
    alone = edit(snap, lambda t: t if t.hash == X else None)
    kept(decide(alone, key=KX), DataChoice.KEEP, "no Sonarr/Radarr instance grabbed")


def test_message_is_sanitised_again() -> None:
    raw = "Unregistered torrent https://tracker.example.org/0123456789abcdef0123456789abcdef/announce"
    snap = edit(unregister(current().snapshot(), [KA]), lambda t: dataclasses.replace(t, tracker_status=(status(raw),)))
    d = decide(snap)
    assert d.assessment.unregistered is not None and "0123456789abcdef" not in repr(d.reasons)
    assert "0123456789abcdef" not in repr(d.assessment.unregistered)


def test_setting_off_ignores_a_leftover_assessment() -> None:
    snap = unregister(current().snapshot(), [KA])
    a = detect(snap, NOW)
    off = dataclasses.replace(snap, unregistered=None)
    assert evaluate(a, off, STRICT, NOW) == [] and all(x.unregistered is None for x in detect(off, NOW))


def test_scale_5000_torrents() -> None:
    """Every torrent of a large client is unregistered and approved (worst case for the per-torrent checks)."""
    w = World()
    for i in range(5000):
        m, dl = w.ep(i), h(f"f{i}")
        w.grab(dl, m, at(0))
        w.imp(dl, m, at(1), f"/tv/{i}.old.mkv", size=GB + i)
        w.imp(h(f"e{i}"), m, at(2), f"/tv/{i}.new.mkv", size=9 * GB + i)
        w.torrent(dl, **one_file(f"{i}.mkv", GB + i))
    snap = w.snapshot()
    snap = unregister(snap, [(1, t.hash) for t in snap.clients[0].torrents], watch(guard_released=True))
    start = time.perf_counter()
    ds = evaluate(detect(snap, NOW), snap, STRICT, NOW)
    took = time.perf_counter() - start
    assert sum(d.delete_data for d in ds) == 5000
    assert took < 10, took
