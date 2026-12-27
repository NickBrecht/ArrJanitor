"""SPEC 6.1, 6.2, 6.4: rule selection, exclusions, grace, seeding, shared data."""

from __future__ import annotations

from datetime import timedelta, timezone

import pytest

from arrjanitor.contracts.models import (
    CrossSeedPolicy,
    DecisionStatus,
    Exclusion,
    ExclusionKind,
    ReasonCode,
    RuleAction,
    SeedRequirement,
)
from arrjanitor.engine import detect, evaluate
from arrjanitor.engine.evaluate import host_of, pattern_matches

from ._world import World, at, h, hardlinks, policy, rule

A, B, X = h("a"), h("b"), h("cafe")
SUPERSEDED_AT = at(11)


def world(**torrent_kw) -> World:
    """A (client 1) superseded by B at at(11)."""
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/a.mkv")
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), "/tv/b.mkv")
    w.torrent(A, **torrent_kw)
    w.torrent(B, name="b-release")
    return w


NOW = at(500)


def decide(w: World, pol, now=NOW):
    snap = w.snapshot()
    ds = evaluate(detect(snap, now), snap, pol, now)
    return {d.assessment.key[1]: d for d in ds}


def one(w: World, pol, now=NOW):
    ds = decide(w, pol, now)
    assert list(ds) == [A]  # only superseded torrents are evaluated
    return ds[A]


def codes(d):
    return [r.code for r in d.reasons]


# ------------------------------------------------------------------------------------- 6.1 rules


@pytest.mark.parametrize(
    ("pattern", "host", "ok"),
    [
        ("example.org", "example.org", True),
        ("example.org", "tracker.example.org", True),
        ("example.org", "badexample.org", False),
        ("*.example.org", "example.org", False),
        ("*.example.org", "a.b.example.org", True),
        ("Example.ORG", "example.org", True),
        ("", "example.org", False),
    ],
)
def test_pattern_matching(pattern, host, ok) -> None:
    assert pattern_matches(pattern, host) is ok


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://Tracker.Example.org:443/a/PASSKEY/announce", "tracker.example.org"),
        ("udp://open.tracker.net:1337/announce", "open.tracker.net"),
        ("http://[::1", None),  # malformed IPv6 -> skipped, never raises
        ("", None),
        ("not a url", None),
        ("http://example.org./announce", "example.org"),
    ],
)
def test_host_of(url, host) -> None:
    assert host_of(url) == host


def test_first_rule_by_priority_wins_and_reports_matched_host() -> None:
    w = world(trackers=("udp://open.example.net/ann", "https://t.private.org/KEY/announce"))
    r_low = rule(5, patterns=("private.org",), priority=50)
    r_high = rule(6, patterns=("example.net",), priority=10)
    d = one(w, policy(r_low, r_high))
    assert (d.rule_id, d.tracker_host) == (6, "open.example.net")
    d = one(w, policy(r_low, rule(6, patterns=("example.net",), priority=50)))  # tie -> lower id
    assert d.rule_id == 5 and d.tracker_host == "t.private.org"


def test_disabled_rule_skipped_default_used() -> None:
    w = world(trackers=("https://t.private.org/KEY/announce",))
    d = one(w, policy(rule(5, patterns=("private.org",), enabled=False)))
    assert d.rule_id == 9999 and d.tracker_host == "t.private.org"
    assert "KEY" not in repr(d)  # passkey never leaves


def test_no_trackers_default_rule_no_host() -> None:
    d = one(world(trackers=()), policy())
    assert d.rule_id == 9999 and d.tracker_host is None


@pytest.mark.parametrize("bad", ["no-default", "two-defaults", "tag-without-tag"])
def test_invalid_policy_raises(bad) -> None:
    from arrjanitor.contracts.models import Policy

    if bad == "no-default":
        pol = Policy(rules=(rule(1),), exclusions=())
    elif bad == "two-defaults":
        pol = Policy(rules=(rule(1, default=True), rule(2, default=True)), exclusions=())
    else:
        pol = policy(default=rule(9999, default=True, action=RuleAction.TAG, tag=" "))
    with pytest.raises(ValueError):
        one(world(), pol)


def test_naive_now_rejected() -> None:
    w = world()
    snap = w.snapshot()
    with pytest.raises(ValueError):
        evaluate([], snap, policy(), at(500).replace(tzinfo=None))


# ---------------------------------------------------------------------------------- 6.2 checks


def test_eligible_default() -> None:
    d = one(world(), policy())
    assert d.status is DecisionStatus.ELIGIBLE
    assert codes(d) == [ReasonCode.ELIGIBLE]
    assert d.action is RuleAction.REMOVE_WITH_DATA and d.delete_data and d.reclaimable_bytes == 1_000


@pytest.mark.parametrize(
    ("exclusion", "kw", "code"),
    [
        (Exclusion(ExclusionKind.LABEL, "keep"), {"category": " KEEP "}, ReasonCode.EXCLUDED_LABEL),
        (Exclusion(ExclusionKind.LABEL, "Keep "), {"category": None, "tags": ("x", "keep")}, ReasonCode.EXCLUDED_LABEL),
        (Exclusion(ExclusionKind.HASH, A.upper()), {}, ReasonCode.EXCLUDED_HASH),
    ],
)
def test_exclusions_keep(exclusion, kw, code) -> None:
    d = one(world(**kw), policy(exclusions=(exclusion,)))
    assert d.status is DecisionStatus.KEEP and code in codes(d)
    assert d.action is None and not d.delete_data and d.reclaimable_bytes == 0


def test_label_exclusion_is_exact_not_substring() -> None:
    d = one(world(category="keeper"), policy(exclusions=(Exclusion(ExclusionKind.LABEL, "keep"),)))
    assert d.status is DecisionStatus.ELIGIBLE


def test_grace_boundary_counted_from_superseded_at() -> None:
    pol = policy(default=rule(9999, default=True, grace_hours=96))
    end = SUPERSEDED_AT + timedelta(hours=96)
    d = one(world(), pol, now=end - timedelta(microseconds=1))
    assert d.status is DecisionStatus.WAITING and codes(d) == [ReasonCode.GRACE_NOT_ELAPSED]
    assert d.eligible_at == end
    assert one(world(), pol, now=end).status is DecisionStatus.ELIGIBLE


def test_grace_ignores_old_grab_date() -> None:
    # legacy bug: grace from grab date. A was grabbed 60 days earlier; replaced only 1 h ago -> still waiting
    pol = policy(default=rule(9999, default=True, grace_hours=24))
    assert one(world(), pol, now=SUPERSEDED_AT + timedelta(hours=1)).status is DecisionStatus.WAITING


def test_timezone_offsets_are_the_same_instant() -> None:
    pol = policy(default=rule(9999, default=True, grace_hours=96))
    end = SUPERSEDED_AT + timedelta(hours=96)
    tz = timezone(timedelta(hours=-10))
    assert one(world(), pol, now=end.astimezone(tz)).status is DecisionStatus.ELIGIBLE
    assert one(world(), pol, now=(end - timedelta(seconds=1)).astimezone(tz)).status is DecisionStatus.WAITING


def test_future_superseded_at_clock_skew_waits() -> None:
    pol = policy(default=rule(9999, default=True, grace_hours=1))
    d = one(world(), pol, now=SUPERSEDED_AT - timedelta(hours=5))  # arr clock ahead of ours
    assert d.status is DecisionStatus.WAITING


SEED = dict(seed_hours=100, ratio=1.0)


@pytest.mark.parametrize(
    ("req", "seed_h", "ratio", "status", "expect"),
    [
        (SeedRequirement.ANY, 150, 0.5, DecisionStatus.ELIGIBLE, []),
        (SeedRequirement.ANY, 50, 2.0, DecisionStatus.ELIGIBLE, []),
        (
            SeedRequirement.ANY,
            50,
            0.5,
            DecisionStatus.WAITING,
            [ReasonCode.SEED_TIME_NOT_MET, ReasonCode.RATIO_NOT_MET],
        ),
        (SeedRequirement.ALL, 150, 2.0, DecisionStatus.ELIGIBLE, []),
        (SeedRequirement.ALL, 150, 0.5, DecisionStatus.WAITING, [ReasonCode.RATIO_NOT_MET]),
        (SeedRequirement.ALL, 50, 2.0, DecisionStatus.WAITING, [ReasonCode.SEED_TIME_NOT_MET]),
        (SeedRequirement.ALL, 100, 1.0, DecisionStatus.ELIGIBLE, []),  # thresholds are inclusive
        (SeedRequirement.ANY, None, None, DecisionStatus.WAITING, [ReasonCode.SEED_DATA_UNKNOWN] * 2),
        (SeedRequirement.ANY, None, 2.0, DecisionStatus.ELIGIBLE, []),
        (SeedRequirement.ALL, None, 2.0, DecisionStatus.WAITING, [ReasonCode.SEED_DATA_UNKNOWN]),
        (SeedRequirement.ALL, 150, float("nan"), DecisionStatus.WAITING, [ReasonCode.SEED_DATA_UNKNOWN]),
        (SeedRequirement.ALL, 150, -1.0, DecisionStatus.WAITING, [ReasonCode.SEED_DATA_UNKNOWN]),
    ],
)
def test_seed_requirements(req, seed_h, ratio, status, expect) -> None:
    kw = {"ratio": ratio, "seeding_time": None if seed_h is None else timedelta(hours=seed_h)}
    if seed_h is None:
        kw["completed_at"] = None
    d = one(world(**kw), policy(default=rule(9999, default=True, req=req, **SEED)))
    assert d.status is status
    assert [c for c in codes(d) if c is not ReasonCode.ELIGIBLE] == expect


def test_seed_time_falls_back_to_completed_at() -> None:
    now = at(500)
    pol = policy(default=rule(9999, default=True, seed_hours=100))
    ok = one(world(seeding_time=None, completed_at=now - timedelta(hours=100)), pol, now=now)
    assert ok.status is DecisionStatus.ELIGIBLE
    w = one(world(seeding_time=None, completed_at=now - timedelta(hours=99)), pol, now=now)
    assert w.status is DecisionStatus.WAITING and w.eligible_at == now + timedelta(hours=1)


def test_completed_in_future_does_not_count_as_seeded() -> None:
    now = at(500)
    pol = policy(default=rule(9999, default=True, seed_hours=1))
    d = one(world(seeding_time=None, completed_at=now + timedelta(days=3)), pol, now=now)
    assert d.status is DecisionStatus.WAITING and codes(d) == [ReasonCode.SEED_TIME_NOT_MET]


def test_negative_seeding_time_is_unknown() -> None:
    pol = policy(default=rule(9999, default=True, seed_hours=1))
    d = one(world(seeding_time=timedelta(hours=-5)), pol)
    assert codes(d) == [ReasonCode.SEED_DATA_UNKNOWN]


def test_eligible_at_estimates() -> None:
    now = at(500)
    # ALL, ratio missing -> unknown
    d = one(world(ratio=0.1), policy(default=rule(9999, default=True, req=SeedRequirement.ALL, **SEED)), now=now)
    assert d.eligible_at is None
    # seed time missing, grace later -> grace end wins
    pol = policy(default=rule(9999, default=True, seed_hours=10, grace_hours=1000))
    d = one(world(seeding_time=timedelta(hours=5)), pol, now=now)
    assert d.eligible_at == SUPERSEDED_AT + timedelta(hours=1000)
    # seed time later than grace -> now + remaining
    pol = policy(default=rule(9999, default=True, seed_hours=100))
    d = one(world(seeding_time=timedelta(hours=40)), pol, now=now)
    assert d.eligible_at == now + timedelta(hours=60)


def test_all_failures_reported_together() -> None:
    pol = policy(
        exclusions=(Exclusion(ExclusionKind.HASH, A),),
        default=rule(9999, default=True, seed_hours=10_000, grace_hours=1000),
    )
    d = one(world(), pol)
    assert d.status is DecisionStatus.KEEP
    assert codes(d) == [ReasonCode.EXCLUDED_HASH, ReasonCode.GRACE_NOT_ELAPSED, ReasonCode.SEED_TIME_NOT_MET]
    assert all(r.message for r in d.reasons)


@pytest.mark.parametrize(
    ("action", "delete", "reclaim"),
    [
        (RuleAction.REMOVE_WITH_DATA, True, 1_000),
        (RuleAction.REMOVE_KEEP_DATA, False, 0),
        (RuleAction.PAUSE, False, 0),
        (RuleAction.TAG, False, 0),
    ],
)
def test_actions_table(action, delete, reclaim) -> None:
    d = one(world(), policy(default=rule(9999, default=True, action=action, tag="old")))
    assert (d.action, d.delete_data, d.reclaimable_bytes) == (action, delete, reclaim)


# -------------------------------------------------------------------------------- 6.4 shared data


def cross_seeded(**x_kw) -> World:
    w = world(name="Show.S01", files=("Show.S01/e1.mkv", "Show.S01/e2.mkv"))
    w.torrent(X, category="cross-seed", **x_kw)
    return w


@pytest.mark.parametrize(
    "x_kw",
    [
        {"name": "Show.S01"},  # same content_path
        {"name": "Show.S01/e1.mkv"},  # single file inside A's directory
        {"name": "irrelevant", "save_path": "/", "content_path": "/downloads"},  # parent dir of A
        {"name": "Other", "save_path": "/downloads", "files": ("Show.S01/e2.mkv",)},  # common file
        {"name": "Other", "save_path": "/downloads/Show.S01", "content_path": "/downloads/Show.S01/e1.mkv"},
    ],
)
def test_cross_seed_downgrades_to_keep_data(x_kw) -> None:
    d = decide(cross_seeded(**x_kw), policy())[A]
    assert d.status is DecisionStatus.ELIGIBLE
    assert d.action is RuleAction.REMOVE_KEEP_DATA and not d.delete_data and d.reclaimable_bytes == 0
    assert d.shares_data_with == (X,)
    assert codes(d) == [ReasonCode.ELIGIBLE, ReasonCode.CROSS_SEED_DATA_KEPT]


def test_sibling_directory_with_common_prefix_is_not_shared() -> None:
    d = decide(cross_seeded(name="Show.S01.extra"), policy())[A]  # /downloads/Show.S01.extra
    assert d.delete_data and d.shares_data_with == ()


def test_cross_seed_skip_policy_keeps() -> None:
    d = decide(cross_seeded(name="Show.S01"), policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP and ReasonCode.CROSS_SEED_SKIPPED in codes(d)
    assert d.action is None and not d.delete_data


def test_cross_seed_leaves_pause_unchanged() -> None:
    d = decide(cross_seeded(name="Show.S01"), policy(default=rule(9999, default=True, action=RuleAction.PAUSE)))[A]
    assert d.action is RuleAction.PAUSE and d.shares_data_with == (X,)


def test_cross_seed_in_other_client_exact_path() -> None:
    w = world(name="Show.S01")
    w.torrent(X, client=2, name="Show.S01")
    d = decide(w, policy())[A]
    assert not d.delete_data and d.action is RuleAction.REMOVE_KEEP_DATA
    assert d.shares_data_with == ()  # field lists same-client hashes only; message names the other client
    assert "other clients" in d.reasons[-1].message
    d = decide(w, policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP


def test_unknown_content_path_never_deletes_data() -> None:
    d = one(world(content_path="", save_path=""), policy())
    assert not d.delete_data and d.action is RuleAction.REMOVE_KEEP_DATA


def test_not_superseded_are_not_evaluated() -> None:
    w = world()
    snap = w.snapshot()
    ds = evaluate(detect(snap, at(500)), snap, policy(), at(500))
    assert [d.assessment.key[1] for d in ds] == [A]  # B (current) absent


# ------------------------------------------------------------------- F3: other clients, other mounts


GB = 1 << 30


def two_clients(**x_kw) -> World:
    """A in client 1 under /downloads; X in client 2 (another container) under a different mount."""
    files = ("Show.S01/e1.mkv", "Show.S01/e2.mkv", "Show.S01/RARBG.txt")
    w = world(name="Show.S01", files=files, file_sizes=(2 * GB, 3 * GB, 30), size_bytes=5 * GB + 30)
    kw = dict(name="Show.S01", save_path="/data/torrents", files=files, file_sizes=(2 * GB, 3 * GB, 30),
              size_bytes=5 * GB + 30, category="xseed")  # fmt: skip
    kw.update(x_kw)
    w.torrent(X, client=2, **kw)
    return w


@pytest.mark.parametrize(
    "x_kw",
    [
        {},  # same name + total size, different mount
        {"files": None, "file_sizes": None},  # other client lists no files: name + total size
        {"name": "Renamed.Pack", "files": ("Renamed.Pack/e2.mkv",), "file_sizes": (3 * GB,), "size_bytes": 3 * GB},
        {"name": "e1.mkv", "files": None, "file_sizes": None, "size_bytes": 2 * GB},  # single-episode cross-seed
        {"name": "Other", "file_sizes": None, "size_bytes": 1},  # sizes unknown: same file name is enough
    ],
)
def test_f3_cross_client_name_size_keeps_data(x_kw) -> None:
    d = decide(two_clients(**x_kw), policy())[A]
    assert d.action is RuleAction.REMOVE_KEEP_DATA and not d.delete_data and d.reclaimable_bytes == 0
    assert d.shares_data_with_other_clients == ((2, X),) and d.shares_data_with == ()
    assert ReasonCode.CROSS_SEED_DATA_KEPT in codes(d)
    d = decide(two_clients(**x_kw), policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP and ReasonCode.CROSS_SEED_SKIPPED in codes(d)
    assert d.shares_data_with_other_clients == ((2, X),)


@pytest.mark.parametrize(
    "x_kw",
    [
        {"name": "Other", "file_sizes": (2 * GB + 1, 3 * GB + 1, 30), "size_bytes": 5 * GB + 32},  # sizes differ
        {"name": "Other", "files": ("Other/RARBG.txt",), "file_sizes": (30,), "size_bytes": 30},  # tiny file only
        {"name": "Other", "files": ("Other/RARBG.txt",), "file_sizes": None, "size_bytes": 30},  # extra, no size
    ],
)
def test_f3_unrelated_torrents_in_other_client_do_not_block(x_kw) -> None:
    d = decide(two_clients(**x_kw), policy())[A]
    assert d.delete_data and d.shares_data_with_other_clients == ()


def test_f3_same_client_name_size_is_not_cross_client() -> None:
    w = world(name="Show.S01", size_bytes=10 * GB)
    w.torrent(X, name="Show.S01", save_path="/elsewhere", size_bytes=10 * GB)  # same client, other dir
    w.torrent(h("unrelated"), client=2, name="Unrelated", size_bytes=3 * GB)  # makes it a multi-client setup
    d = decide(w, policy())[A]
    assert d.shares_data_with_other_clients == ()  # a same-client copy is not cross-client sharing ...
    assert not d.delete_data  # ... but a possible linked copy (6.4, round 5): data kept by default
    assert decide(w, hardlinks(policy()))[A].delete_data  # declared hardlinks/copies: separate data


def test_action_tag_filled_only_for_tag_rules() -> None:
    assert one(world(), policy(default=rule(9999, default=True, action=RuleAction.TAG, tag=" old "))).action_tag == (
        "old"
    )
    assert one(world(), policy(default=rule(9999, default=True, tag="old"))).action_tag is None


# ----------------------------------------------- SPEC 4.4: same-client sharing without any file lists


@pytest.mark.parametrize(
    ("a_kw", "x_kw"),
    [
        ({"name": "Show.S01"}, {"name": "Show.S01"}),  # identical content_path
        ({"name": "Show.S01"}, {"name": "Show.S01/e1.mkv"}),  # sharer is a file inside the candidate's dir
        ({"name": "Show.S01/e1.mkv"}, {"name": "Show.S01"}),  # candidate is a file inside the sharer's dir
        ({"name": "Show.S01"}, {"save_path": "/", "content_path": "/downloads"}),  # sharer is an ancestor dir
    ],
)
def test_same_client_sharing_from_content_path_alone(a_kw, x_kw) -> None:
    w = world(files=None, file_sizes=None, **a_kw)
    w.torrent(X, category="cross-seed", files=None, file_sizes=None, **x_kw)
    d = decide(w, policy())[A]
    assert d.shares_data_with == (X,) and not d.delete_data and d.action is RuleAction.REMOVE_KEEP_DATA


def test_two_phase_hole_sharer_outside_its_content_path_needs_its_files() -> None:
    """Regression scenario: a same-client sharer whose files live outside its reported
    content_path (Deluge content_path = save_path/name, but its folder was renamed onto the candidate's data)
    is only visible through ITS file list. If the runner fetches files only for superseded torrents, the
    engine cannot see it and deletes the shared data."""
    files = ("Show.S01/e1.mkv", "Show.S01/e2.mkv")
    unfetched = world(name="Show.S01", files=files, file_sizes=(5, 5))
    unfetched.torrent(X, name="Show.S01.REPACK", files=None, file_sizes=None, category="cross-seed")
    assert decide(unfetched, policy())[A].delete_data  # what the engine is given today -> data deleted
    fetched = world(name="Show.S01", files=files, file_sizes=(5, 5))
    fetched.torrent(X, name="Show.S01.REPACK", files=files, file_sizes=(5, 5), category="cross-seed")
    d = decide(fetched, policy())[A]
    assert not d.delete_data and d.shares_data_with == (X,)  # with the sharer's files -> protected
