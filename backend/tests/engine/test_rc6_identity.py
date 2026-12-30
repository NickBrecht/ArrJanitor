"""2.1 with its settings off changes no decision: every engine output is identical to 2.0.0-rc.6, compared against a
frozen copy of that engine over random worlds, share and burst holds aside. The same with Prowlarr configured but not
answering, except for the sentence that says so, and with seeders known but no limit set, except for the number."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.models import Mode, ReasonCode, TrackerWatch
from arrjanitor.contracts.prowlarr import ListingCause, ListingCheck, ListingResult, ListingVerdict

from . import _rc6_engine as rc6
from ._unreg import edit, released
from ._world import T0, cleaning, with_cross_seeds
from .test_adversarial import noisy, random_policy, simulate
from .test_rc1_identity import _adapters
from .test_unregistered_properties import _keys, _lose, _mixed

NOW = T0 + timedelta(days=3000)
Random = random.Random  # seeded, deterministic test data (not crypto)


def _silent(d):
    """Without what 2.1 only tells."""
    reasons = tuple(r for r in d.reasons if r.code is not ReasonCode.LISTING_NO_ANSWER)
    return dataclasses.replace(d, reasons=reasons, seeders=None)


@pytest.mark.parametrize("variant", ["off", "no answer", "seeders known"])
@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
def test_unused_is_identical_to_rc6(links, cross, variant) -> None:
    actions = forced = told = 0
    for seed in range(120):
        rng = Random(seed * 17 + 3)
        snap = simulate(seed + 900, links=links).world.snapshot(events_transform=noisy(rng) if seed % 2 else None)
        pol = random_policy(rng)
        if rng.random() < 0.7:
            snap, gone = _mixed(snap, rng, 0.5)
            young = {k: TrackerWatch(NOW - timedelta(hours=rng.randint(1, 90)), rng.randint(1, 5)) for k in gone}
            given = snap.unregistered
            if rng.random() < 0.5:
                given = dataclasses.replace(given, watches={**given.watches, **young})
            if variant == "no answer":
                none = ListingResult(ListingVerdict.NO_ANSWER, rng.choice(list(ListingCause)), 0, 0, False)
                tried = {k: (ListingCheck(NOW - timedelta(minutes=5), none, "x"),) for k in gone}
                given = dataclasses.replace(given, listings=tried)
            snap = dataclasses.replace(snap, unregistered=given)
        if variant == "seeders known":
            snap = edit(snap, lambda t, rng=rng: dataclasses.replace(t, seeders=rng.choice([None, 0, 1, 50])))
        if rng.random() < 0.3:
            snap, _ = _lose(snap, rng, 2)
        if rng.random() < 0.3:
            back = {k: NOW - timedelta(hours=rng.choice([0, 5])) for k in _keys(snap) if rng.random() < 0.3}
            snap = dataclasses.replace(snap, reappeared=back)
        if cross:
            snap, pol = with_cross_seeds(snap), cleaning(pol, hardlinks=rng.random() < 0.5)
        approved = {k for k in _keys(snap) if rng.random() < 0.5}
        cap = rng.choice([0, 1, 3, 10_000])
        snap, out = released(snap), []
        for e in (engine, rc6):
            a = e.detect(snap, NOW)
            d = e.evaluate(a, snap, pol, NOW)
            if e is engine:
                assert all(x.auto_removal is None and not x.rare for x in d)
                told += sum(_silent(x) != x for x in d)
            d = d if variant == "off" else [_silent(x) for x in d]
            plans = [e.plan(d, mode=m, approved=approved, max_actions=cap) for m in Mode]
            force = e.plan_forced(d, [engine_order(k) for k in sorted(approved)[:20]])
            done = e.execute(plans[-1], _adapters(snap, Random(seed)), dry_run=False, clock=lambda: NOW)
            out.append((a, d, plans, force, done))
        assert out[0] == out[1], seed
        actions += len(out[0][2][-1].actions)
        forced += len(out[0][3].plan.actions)
    assert actions > 20 and forced > 20 and (told > 50) is (variant != "off")


def engine_order(key):
    from arrjanitor.contracts.engine import ForceOrder

    return ForceOrder(key)
