"""Approving in advance and forced removals (SPEC 6.7, 6.8) change no decision: every engine output is identical to
2.0.0-rc.5, compared against a frozen copy of that engine over random worlds. The new fields only describe."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.models import DecisionStatus, Mode, TrackerWatch

from . import _rc5_engine as rc5
from ._unreg import released
from ._world import T0, cleaning, with_cross_seeds
from .test_adversarial import noisy, random_policy, simulate
from .test_rc1_identity import _adapters, undescribed
from .test_unregistered_properties import _keys, _lose, _mixed

NOW = T0 + timedelta(days=3000)
Random = random.Random  # seeded, deterministic test data (not crypto)


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("unregistered", [False, True])
@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
def test_unused_is_identical_to_rc5(links, unregistered, cross) -> None:
    actions = described = 0
    for seed in range(150):
        rng = Random(seed * 13 + 1)
        snap = simulate(seed + 500, links=links).world.snapshot(events_transform=noisy(rng) if seed % 2 else None)
        pol = random_policy(rng)
        if unregistered:
            snap, gone = _mixed(snap, rng, 0.5)
            young = {k: TrackerWatch(NOW - timedelta(hours=rng.randint(1, 90)), rng.randint(1, 5)) for k in gone}
            given = dataclasses.replace(snap.unregistered, watches={**snap.unregistered.watches, **young})
            snap = dataclasses.replace(snap, unregistered=given if rng.random() < 0.5 else snap.unregistered)
        if rng.random() < 0.3:
            snap, _ = _lose(snap, rng, 2)
        if rng.random() < 0.3:
            back = {k: NOW - timedelta(hours=rng.choice([0, 5])) for k in _keys(snap) if rng.random() < 0.3}
            snap = dataclasses.replace(snap, reappeared=back)
        if cross:
            snap, pol = with_cross_seeds(snap), cleaning(pol, hardlinks=rng.random() < 0.5)
        now = NOW if rng.random() < 0.5 else T0 + timedelta(days=rng.choice([1, 30]))
        approved = {k for k in _keys(snap) if rng.random() < 0.5}
        cap = rng.choice([0, 1, 3, 10_000])
        snap, out = released(snap), []
        for e in (engine, rc5):
            a = e.detect(snap, now)
            d = e.evaluate(a, snap, pol, now)
            described += sum(bool(x.unmet or x.force_blockers) for x in d)
            d = undescribed(d)
            plans = [e.plan(d, mode=m, approved=approved, max_actions=cap) for m in Mode]
            done = e.execute(plans[-1], _adapters(snap, Random(seed)), dry_run=False, clock=lambda now=now: now)
            out.append((a, d, plans, done))
        assert out[0] == out[1], seed
        actions += len(out[0][2][-1].actions)
    assert actions > 30 and described > 100


def test_every_wait_is_described() -> None:
    """A waiting or kept candidate says which rules it waits for or why it cannot be forced; an eligible one neither."""
    for seed in range(200):
        rng = Random(seed)
        snap, _ = _mixed(simulate(seed, links=None).world.snapshot(), rng, 0.3)
        for d in engine.evaluate(engine.detect(snap, NOW), snap, random_policy(rng), T0 + timedelta(days=20)):
            assert bool(d.unmet or d.force_blockers) is (d.status is not DecisionStatus.ELIGIBLE), d
