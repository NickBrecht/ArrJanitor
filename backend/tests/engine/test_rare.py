"""SPEC 6.9: rare torrents are removed only with the owner's approval."""

from __future__ import annotations

import dataclasses

import pytest

from arrjanitor.contracts.engine import RARE_CHECK
from arrjanitor.contracts.models import CandidateKind, DecisionStatus, Mode, ReasonCode, RuleAction
from arrjanitor.engine import CAPABILITIES, detect, evaluate, execute, plan

from ._unreg import NOW, unregister
from ._world import cleaning, h, policy, rule, with_cross_seeds
from .test_cross_seeds import adapters_for
from .test_unregistered import KA, KX, STRICT, codes, decide, pair, upgraded

R = ReasonCode


def rare(limit: int | None = 3, own: int | None = None, **kw):
    r = dataclasses.replace(rule(9999, default=True, **kw), rare_max_seeders=own)
    return dataclasses.replace(policy(default=r), rare_max_seeders=limit)


def one(seeders, pol, **kw):
    return decide(upgraded(seeders=seeders, **kw).snapshot(), pol)


def test_capability() -> None:
    assert RARE_CHECK in CAPABILITIES


@pytest.mark.parametrize(
    ("limit", "own", "seeders", "code"),
    [
        (3, None, 3, R.RARE_TORRENT),
        (3, None, 0, R.RARE_TORRENT),
        (3, None, 4, None),
        (3, None, None, R.SEEDERS_UNKNOWN),
        (3, None, -1, R.SEEDERS_UNKNOWN),
        (3, 0, 1, None),  # the rule says: never rare
        (3, 0, None, None),
        (3, 10, 10, R.RARE_TORRENT),  # the rule's own limit wins
        (10, 3, 5, None),
        (None, 5, 5, R.RARE_TORRENT),  # and works while the global one is off
        (None, None, 1, None),
        (None, None, None, None),
        (0, None, 0, None),
    ],
)
def test_limit(limit, own, seeders, code) -> None:
    d = one(seeders, rare(limit, own))
    assert d.status is DecisionStatus.ELIGIBLE and d.delete_data  # status, action and data rule stay as they were
    assert (d.rare, d.requires_approval) == (code is not None, code is not None)
    assert [x for x in codes(d) if x in (R.RARE_TORRENT, R.SEEDERS_UNKNOWN)] == ([code] if code else [])
    assert d.seeders == (seeders if seeders is None or seeders >= 0 else None)


def test_text_counts_ourselves() -> None:
    assert "3 seeders including you; rare at 3 or fewer" in [r.message for r in one(3, rare()).reasons]
    assert "1 seeder including you; rare at 3 or fewer" in [r.message for r in one(1, rare()).reasons]


@pytest.mark.parametrize("action", list(RuleAction))
def test_every_removal_asks_and_nothing_else(action) -> None:
    d = one(1, rare(action=action, tag="old"))
    removes = action in (RuleAction.REMOVE_WITH_DATA, RuleAction.REMOVE_KEEP_DATA)
    assert d.rare is removes and d.requires_approval is removes and d.action is action


@pytest.mark.parametrize("dry", [True, False])
def test_never_removed_without_approval(dry) -> None:
    snap = upgraded(seeders=2).snapshot()
    ds = evaluate(detect(snap, NOW), snap, rare(), NOW)
    for mode in Mode:
        assert plan(ds, mode=mode, approved=(), max_actions=9).actions == ()
    p = plan(ds, mode=Mode.AUTO, approved=[KA], max_actions=9)
    adapters = adapters_for(snap)
    execute(p, adapters, dry_run=dry, clock=lambda: NOW)
    assert adapters[1].calls == ([] if dry else [("remove", KA[1], {"delete_data": True})])


def test_waiting_rare_torrent_says_so_already() -> None:
    d = one(2, rare(seed_hours=10**6))
    assert d.status is DecisionStatus.WAITING and d.rare and R.RARE_TORRENT in codes(d)
    assert R.RARE_TORRENT not in {r.code for r in d.force_blockers}  # R5: no blocker


def test_group_waits_for_its_rare_member() -> None:
    w = pair()
    w.torrents[1][1] = dataclasses.replace(w.torrents[1][1], seeders=1)
    w.torrents[1][0] = dataclasses.replace(w.torrents[1][0], seeders=50)
    snap, pol = with_cross_seeds(w.snapshot()), cleaning(rare())
    ds = evaluate(detect(snap, NOW), snap, pol, NOW)
    assert {d.assessment.key: d.rare for d in ds} == {KA: False, KX: True}
    for approved, n in (((), 0), ((KA,), 0), ((KX,), 2)):
        assert len(plan(ds, mode=Mode.AUTO, approved=approved, max_actions=9).actions) == n


def test_not_for_unregistered_torrents() -> None:
    """The tracker no longer counts them."""
    snap = unregister(upgraded(seeders=1).snapshot(), [KA])
    d = decide(snap, dataclasses.replace(STRICT, rare_max_seeders=3))
    assert d.kind is CandidateKind.UNREGISTERED and not d.rare and d.seeders == 1 and R.RARE_TORRENT not in codes(d)


def test_excluded_torrent_is_not_called_rare() -> None:
    from arrjanitor.contracts.models import Exclusion, ExclusionKind

    pol = dataclasses.replace(rare(), exclusions=(Exclusion(ExclusionKind.HASH, h("a")),))
    d = one(1, pol)
    assert d.status is DecisionStatus.KEEP and not d.rare and not d.requires_approval
