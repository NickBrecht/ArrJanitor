"""D51: with the clean_cross_seeds setting off (ScanSnapshot.cross_seeds None, Policy.clean_cross_seeds False) every
engine output is identical to 2.0.0-rc.1, compared against a frozen copy of the rc.1 engine over random worlds."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.download_client import DownloadClientConfig
from arrjanitor.contracts.errors import IntegrationError, ServiceUnreachableError
from arrjanitor.contracts.models import ClientKind, Mode
from arrjanitor.contracts.testing import FakeDownloadClient

from . import _rc1_engine as rc1
from ._world import T0, policy
from .test_adversarial import noisy, random_policy, simulate
from .test_cross_seeds import base, group_of_three

Random = random.Random


def _adapters(snap, rng: Random):
    hashes = [t.hash for cs in snap.clients for t in cs.torrents]
    fail = {x: (IntegrationError("boom") if rng.random() < 0.5 else ServiceUnreachableError("down"))
            for x in rng.sample(hashes, k=min(len(hashes), rng.randint(0, 3)))}  # fmt: skip
    return {
        cs.client_id: FakeDownloadClient(
            DownloadClientConfig(cs.client_id, "c", ClientKind.DELUGE, "http://127.0.0.1:1"),
            torrents=cs.torrents,
            fail_on=fail,
        )
        for cs in snap.clients
    }


def unflagged(assessments):
    """Without the rc.5 count of files that no import accounts for (SPEC 5.8) where it decides nothing: torrents that
    were grabbed but never imported have one, too."""
    return [a if a.superseded else dataclasses.replace(a, unaccounted_files=0) for a in assessments]


def undescribed(decisions):
    """Without the rc.6 descriptions (SPEC 6.8), which decide nothing."""
    return [dataclasses.replace(d, unmet=(), force_blockers=(), hit_and_run=False) for d in decisions]


def _same(snap, pol, now, seed: int) -> int:
    assert snap.cross_seeds is None and pol.clean_cross_seeds is False
    a_new, a_old = engine.detect(snap, now), rc1.detect(snap, now)
    assert unflagged(a_new) == a_old, seed
    d_new, d_old = engine.evaluate(a_new, snap, pol, now), rc1.evaluate(a_old, snap, pol, now)
    assert undescribed(d_new) == d_old, seed
    rng = Random(seed)
    mode = rng.choice(list(Mode))
    approved = {d.assessment.key for d in d_new if rng.random() < 0.5}
    cap = rng.choice([0, 1, 3, 10_000])
    p_new = engine.plan(d_new, mode=mode, approved=approved, max_actions=cap)
    p_old = rc1.plan(d_old, mode=mode, approved=approved, max_actions=cap)
    assert p_new == p_old, seed
    r_new = engine.execute(p_new, _adapters(snap, Random(seed)), dry_run=False, clock=lambda: now)
    r_old = rc1.execute(p_old, _adapters(snap, Random(seed)), dry_run=False, clock=lambda: now)
    assert r_new == r_old, seed
    return len(p_new.actions)


@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
def test_d51_setting_off_matches_rc1_over_random_worlds(links) -> None:
    actions = 0
    for seed in range(200):
        rng = Random(seed * 3 + 1)
        sim = simulate(seed, links=links)
        snap = sim.world.snapshot(events_transform=noisy(rng) if seed % 2 else None)
        now = T0 + timedelta(days=rng.choice([1, 30, 3000]))
        actions += _same(snap, random_policy(rng), now, seed)
    assert actions > 40  # not vacuous


def test_d51_cross_seed_scenarios_with_setting_off_match_rc1() -> None:
    now = T0 + timedelta(days=30)
    for i, w in enumerate((base(), group_of_three(), base({"save_path": "/downloads"}))):
        snap = w.snapshot()
        for pol in (policy(), dataclasses.replace(policy(), cross_seeds_use_hardlinks=True)):
            _same(snap, pol, now, i)
