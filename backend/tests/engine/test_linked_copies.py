"""SPEC 6.4 extension (round 5): possible link-based copies in the SAME client.

A cross-seed tool may link the original's files into another directory with symlinks (deleting the original's data
breaks the cross-seed) or hardlinks/copies (harmless). The engine cannot see link types, so by default a same-client
torrent with the same files by name + size in a different directory protects the data, unless the owner declares
"my cross-seeds use hardlinks or copies" (Policy.cross_seeds_use_hardlinks).
"""

from __future__ import annotations

import pytest

from arrjanitor.contracts.models import (
    CrossSeedPolicy,
    DecisionStatus,
    Exclusion,
    ExclusionKind,
    Mode,
    ReasonCode,
    RuleAction,
)
from arrjanitor.engine import detect, evaluate, plan

from ._world import at, h, hardlinks, policy, rule
from .test_evaluate import GB, NOW, A, X, codes, decide, world

MiB = 1 << 20
FILES = ("Show.S01/e1.mkv", "Show.S01/e2.mkv", "Show.S01/RARBG.txt")
SIZES = (2 * GB, 3 * GB, 30)


def linked(**x_kw):
    """A in client 1 under /downloads; X in client 1 under /links (cross-seed tool's link dir), same files."""
    w = world(name="Show.S01", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30)
    kw = dict(name="Show.S01", save_path="/links/tracker2", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30,
              category="cross-seed")  # fmt: skip
    kw.update(x_kw)
    w.torrent(X, **kw)
    return w


MATCHING = [
    {},  # same name + total size (+ files)
    {"files": None, "file_sizes": None},  # link torrent lists no files: torrent name + total size
    {"name": "Renamed.Pack", "files": ("Renamed.Pack/e2.mkv",), "file_sizes": (3 * GB,), "size_bytes": 3 * GB},
    {"name": "e1.mkv", "files": None, "file_sizes": None, "size_bytes": 2 * GB},  # single-file link (fallback sig)
    {"name": "Other", "file_sizes": None, "size_bytes": 1},  # link sizes unknown: same file names are enough
]


@pytest.mark.parametrize("x_kw", MATCHING)
def test_symlink_style_copy_in_same_client_keeps_data_by_default(x_kw) -> None:
    d = decide(linked(**x_kw), policy())[A]
    assert d.status is DecisionStatus.ELIGIBLE and d.action is RuleAction.REMOVE_KEEP_DATA
    assert not d.delete_data and d.reclaimable_bytes == 0
    assert d.shares_data_with == () and d.shares_data_with_other_clients == ()  # no path overlap, one client
    r = next(r for r in d.reasons if r.code is ReasonCode.POSSIBLE_LINKED_COPY)
    assert "symlinks" in r.message and "1 other torrent(s)" in r.message and "data kept" in r.message
    assert d.possible_linked_copies == (X,) and d.reclaimable_uncertain is False
    (action,) = plan([d], mode=Mode.AUTO, approved=frozenset(), max_actions=10).actions
    assert not action.delete_data


@pytest.mark.parametrize("x_kw", MATCHING)
def test_skip_policy_keeps_torrent_with_possible_linked_copy(x_kw) -> None:
    d = decide(linked(**x_kw), policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP and not d.delete_data
    r = next(r for r in d.reasons if r.code is ReasonCode.POSSIBLE_LINKED_COPY)
    assert "symlinks" in r.message and "cross-seed policy is skip" in r.message
    assert d.possible_linked_copies == (X,) and d.reclaimable_uncertain is False


@pytest.mark.parametrize("cross", list(CrossSeedPolicy))
@pytest.mark.parametrize("x_kw", MATCHING)
def test_declared_hardlinks_delete_data_but_flag_space(x_kw, cross) -> None:
    d = decide(linked(**x_kw), hardlinks(policy(cross=cross)))[A]
    assert d.status is DecisionStatus.ELIGIBLE and d.action is RuleAction.REMOVE_WITH_DATA and d.delete_data
    assert ReasonCode.POSSIBLE_LINKED_COPY not in codes(d)
    assert not any("symlinks" in r.message for r in d.reasons)
    (eligible,) = [r for r in d.reasons if r.code is ReasonCode.ELIGIBLE]
    assert "may not free space: 1 other torrent(s)" in eligible.message
    assert d.possible_linked_copies == (X,) and d.reclaimable_uncertain is True
    assert d.reclaimable_bytes == 5 * GB + 30  # upper bound stays the full size
    (action,) = plan([d], mode=Mode.AUTO, approved=frozenset(), max_actions=10).actions
    assert action.delete_data


def test_explicit_false_declaration_is_protective() -> None:
    assert not decide(linked(), hardlinks(policy(), declared=False))[A].delete_data


@pytest.mark.parametrize("value", ["yes", 1, "true", None])
def test_only_literal_true_turns_protection_off(value) -> None:
    assert not decide(linked(), hardlinks(policy(), declared=value))[A].delete_data


@pytest.mark.parametrize(
    "x_kw",
    [
        {"name": "Other", "file_sizes": (2 * GB + 1, 3 * GB + 1, 30), "size_bytes": 5 * GB + 32},  # sizes differ
        {"name": "Other", "files": ("Other/RARBG.txt",), "file_sizes": (30,), "size_bytes": 30},  # tiny file only
        {"name": "Other", "files": ("Other/RARBG.txt",), "file_sizes": None, "size_bytes": 30},  # extra, no size
        {"name": "Other", "files": ("Other/sample.mkv",), "file_sizes": (MiB - 1,), "size_bytes": MiB - 1},  # < 1 MiB
        {"name": "Other", "files": ("Other/x1.mkv", "Other/x2.mkv"), "file_sizes": (2 * GB, 3 * GB)},  # other names
    ],
)
def test_unrelated_or_tiny_files_do_not_trigger(x_kw) -> None:
    d = decide(linked(**x_kw), policy())[A]
    assert d.delete_data and d.reclaimable_bytes == 5 * GB + 30
    assert d.possible_linked_copies == () and d.reclaimable_uncertain is False
    (eligible,) = [r for r in d.reasons if r.code is ReasonCode.ELIGIBLE]
    assert "may not free space" not in eligible.message


def test_candidate_with_unknown_file_sizes_is_protected() -> None:
    w = world(name="Show.S01", files=FILES, file_sizes=None, size_bytes=5 * GB + 30)
    w.torrent(X, name="Other", save_path="/links", files=("Other/e2.mkv",), file_sizes=(3 * GB,), size_bytes=3 * GB)
    assert not decide(w, policy())[A].delete_data
    assert decide(w, hardlinks(policy()))[A].delete_data


def test_path_overlap_is_reported_as_sharing_not_as_linked_copy() -> None:
    w = linked(save_path="/downloads")  # same content path: plain same-client sharing (SPEC 6.4)
    d = decide(w, policy())[A]
    assert d.shares_data_with == (X,) and not d.delete_data
    assert ReasonCode.CROSS_SEED_DATA_KEPT in codes(d)
    assert not any("symlinks" in r.message for r in d.reasons)
    d = decide(w, hardlinks(policy()))[A]
    assert not d.delete_data  # the declaration never overrides real sharing
    assert d.possible_linked_copies == () and d.reclaimable_uncertain is False
    d = decide(w, policy(cross=CrossSeedPolicy.SKIP))[A]
    assert d.status is DecisionStatus.KEEP and not any("symlinks" in r.message for r in d.reasons)


def test_cross_client_match_is_not_affected_by_the_declaration() -> None:
    w = world(name="Show.S01", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30)
    w.torrent(X, client=2, name="Show.S01", save_path="/data", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30)
    d = decide(w, hardlinks(policy()))[A]
    assert not d.delete_data and d.shares_data_with_other_clients == ((2, X),)


@pytest.mark.parametrize("action", [RuleAction.REMOVE_KEEP_DATA, RuleAction.TAG])
def test_non_deleting_rules_unchanged(action) -> None:
    d = decide(linked(), policy(default=rule(9999, default=True, action=action, tag="old")))[A]
    assert d.action is action and not d.delete_data and ReasonCode.POSSIBLE_LINKED_COPY not in codes(d)


def test_small_torrent_same_name_and_total_size_is_a_possible_copy() -> None:
    """Torrent-level name + total size match has no size floor (as in F3): a 500 KB release linked elsewhere."""
    w = world(name="Book.epub", files=None, file_sizes=None, size_bytes=500_000)
    w.torrent(X, name="Book.epub", save_path="/links/t1", size_bytes=500_000)
    assert not decide(w, policy())[A].delete_data
    w = world(name="Book.epub", files=None, file_sizes=None, size_bytes=500_000)
    w.torrent(X, name="Book.epub", save_path="/links/t1", size_bytes=500_001)  # same name, other size: unrelated
    assert decide(w, policy())[A].delete_data


def test_waiting_and_keep_decisions_carry_the_flag_consistently() -> None:
    """reclaimable_uncertain is True exactly when delete_data is True and possible linked copies exist."""
    waiting = rule(9999, default=True, grace_hours=10**6)
    d = decide(linked(), hardlinks(policy(default=waiting)))[A]
    assert d.status is DecisionStatus.WAITING and d.delete_data and d.reclaimable_uncertain is True
    d = decide(linked(), policy(default=waiting))[A]
    assert d.status is DecisionStatus.WAITING and not d.delete_data and d.reclaimable_uncertain is False
    assert d.possible_linked_copies == (X,)
    w2 = world(name="Show.S01", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30, category="keep")
    w2.torrent(X, name="Show.S01", save_path="/links/t1", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30)
    excl = (Exclusion(ExclusionKind.LABEL, "keep"),)
    d = decide(w2, hardlinks(policy(exclusions=excl)))[A]
    assert d.status is DecisionStatus.KEEP and not d.delete_data and d.reclaimable_uncertain is False


def test_small_path_overlap_is_not_listed_as_linked_copy() -> None:
    """A torrent-level (name + size) match that also overlaps by path is sharing only, never a linked copy."""
    w = world(name="Book.epub", files=None, file_sizes=None, size_bytes=500_000)
    w.torrent(X, name="Book.epub", size_bytes=500_000)  # same save path: same content path
    d = decide(w, policy())[A]
    assert d.shares_data_with == (X,) and d.possible_linked_copies == ()


def test_small_torrent_name_and_size_match_across_clients() -> None:
    w = world(name="Book.epub", files=None, file_sizes=None, size_bytes=500_000)
    w.torrent(X, client=2, name="Book.epub", save_path="/data", size_bytes=500_000)
    d = decide(w, hardlinks(policy()))[A]
    assert d.shares_data_with_other_clients == ((2, X),) and not d.delete_data


def test_same_files_in_two_clients_keep_their_own_linked_copies() -> None:
    """Candidates in different clients with identical file lists each list only their own client's copies."""
    w = linked()
    c, d_new, y = h("c0"), h("d0"), h("e0")
    m = w.ep(2)
    w.grab(c, m, at(0))
    w.imp(c, m, at(1), "/tv/c.mkv")
    w.grab(d_new, m, at(10))
    w.imp(d_new, m, at(11), "/tv/d.mkv")
    kw = dict(name="Show.S01", files=FILES, file_sizes=SIZES, size_bytes=5 * GB + 30)
    w.torrent(c, client=2, save_path="/data", **kw)
    w.torrent(y, client=2, save_path="/data/links", category="cross-seed", **kw)
    w.torrent(d_new, client=2, name="d-release")
    ds = {d.assessment.key: d for d in evaluate_all(w)}
    assert ds[(1, A)].possible_linked_copies == (X,)
    assert ds[(2, c)].possible_linked_copies == (y,)
    assert ds[(1, A)].shares_data_with_other_clients == ((2, c), (2, y))


def evaluate_all(w):
    snap = w.snapshot()
    return evaluate(detect(snap, NOW), snap, policy(), NOW)
