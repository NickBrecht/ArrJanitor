"""SPEC 6.8: what a forced removal overrides, what stops it, data groups, and that it never deletes data in use."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor.contracts.engine import FORCED_REMOVAL, ForceOrder, UnmetUnit
from arrjanitor.contracts.models import (
    CrossSeedPolicy,
    DecisionStatus,
    Exclusion,
    ExclusionKind,
    ReasonCode,
    RuleAction,
    SeedRequirement,
    TrackerState,
    TrackerWatch,
    VanishedTorrent,
)
from arrjanitor.engine import CAPABILITIES, detect, evaluate, execute, plan_forced

from ._unreg import NOW as UNOW
from ._unreg import status, turned_on, watch, with_working
from ._world import World, at, cleaning, h, policy, with_cross_seeds
from .test_adversarial import live_hashes, random_policy, simulate
from .test_cross_seeds import A, X, Y, adapters_for, group_of_three
from .test_unregistered_properties import NOW, _lose, _mixed, _use_in_place

R = ReasonCode


def movie(**kw) -> World:
    """h('old') was replaced by h('new') at hour 100; seeded two days, ratio 0.5."""
    w = World()
    m = w.ep(1)
    for name, hour in (("old", 0), ("new", 100)):
        w.grab(h(name), m, at(hour))
        w.imp(h(name), m, at(hour + 1), f"/m/{name}.mkv")
    kw = {"seeding_time": timedelta(days=2), "ratio": 0.5, **kw}
    w.torrent(h("old"), name="old", **kw)
    w.torrent(h("new"), name="new")
    return w


def strict(action: RuleAction | None = None, days: int = 7):
    """Seven days, ratio 1 and four days of grace."""
    p = policy()
    rule = dataclasses.replace(
        p.rules[-1],
        min_seed_time=timedelta(days=days),
        min_ratio=1.0,
        seed_requirement=SeedRequirement.ALL,
        grace=timedelta(days=4),
        action=action or p.rules[-1].action,
    )
    return dataclasses.replace(p, rules=(*p.rules[:-1], rule))


def decide(snap, pol, now=None):
    now = now or at(110)
    return evaluate(detect(snap, now), snap, pol, now)


def force(ds, *orders):
    return plan_forced(ds, [o if isinstance(o, ForceOrder) else ForceOrder(o) for o in orders])


OLD = (1, h("old"))


def test_capability() -> None:
    assert FORCED_REMOVAL in CAPABILITIES


def test_overrides_seed_time_ratio_and_grace_with_real_numbers() -> None:
    (d,) = decide(movie().snapshot(), strict())
    assert d.status is DecisionStatus.WAITING and d.force_blockers == ()
    got = {u.code: (u.unit, u.have, u.need) for u in d.unmet}
    day = 86400.0
    assert got == {
        R.SEED_TIME_NOT_MET: (UnmetUnit.SECONDS, 2 * day, 7 * day),
        R.RATIO_NOT_MET: (UnmetUnit.RATIO, 0.5, 1.0),
        R.GRACE_NOT_ELAPSED: (UnmetUnit.SECONDS, 9 * 3600.0, 4 * day),
    }
    out = force([d], OLD)
    assert out.refused == () and [(a.key, a.delete_data) for a in out.plan.actions] == [(OLD, True)]
    kept = force([d], ForceOrder(OLD, keep_data=True)).plan.actions[0]
    assert (kept.action, kept.delete_data, kept.reclaimable_bytes) == (RuleAction.REMOVE_KEEP_DATA, False, 0)


def test_unknown_seeding_data_is_overridable_and_says_unknown() -> None:
    w = movie(seeding_time=None, completed_at=None, ratio=None)
    (d,) = decide(w.snapshot(), strict())
    assert [(u.code, u.have) for u in d.unmet if u.code is R.SEED_DATA_UNKNOWN] == [(R.SEED_DATA_UNKNOWN, None)] * 2
    assert force([d], OLD).refused == ()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("label", R.EXCLUDED_LABEL),
        ("hash", R.EXCLUDED_HASH),
        ("no_tracker", R.NO_TRACKER_HOST),
        ("returned", R.GRACE_NOT_ELAPSED),
        ("vanished", R.VANISHED_SHARER),
        ("pause", R.NOT_APPROVED),
        ("shared_skip", R.CROSS_SEED_SKIPPED),
    ],
)
def test_what_is_never_overridden(change, code) -> None:
    w, pol = movie(**({"trackers": ()} if change == "no_tracker" else {"category": "keep"})), strict()
    if change == "shared_skip":
        w.torrent(h("x"), name="old")
        pol = dataclasses.replace(pol, cross_seed_policy=CrossSeedPolicy.SKIP)
    if change in ("label", "hash"):
        kind, value = (ExclusionKind.LABEL, "keep") if change == "label" else (ExclusionKind.HASH, h("old"))
        pol = dataclasses.replace(pol, exclusions=(Exclusion(kind, value),))
    if change == "pause":
        pol = strict(action=RuleAction.PAUSE)
    snap = w.snapshot()
    if change == "returned":
        snap = dataclasses.replace(snap, reappeared={OLD: at(110)})
    if change == "vanished":
        gone = dataclasses.replace(snap.clients[0].torrents[0], hash=h("gone"), trackers=())
        snap = dataclasses.replace(snap, vanished=(VanishedTorrent(gone, at(109), at(130)),))
    (d,) = decide(snap, pol)
    out = force([d], OLD)
    assert out.plan.actions == () and [r.key for r in out.refused] == [OLD]
    assert code in {r.code for r in out.refused[0].reasons}
    if change == "vanished":  # only the data needs protection
        assert force([d], ForceOrder(OLD, keep_data=True)).refused == ()


def test_only_candidates_can_be_forced() -> None:
    """Still used by the arr: there is no decision, so nothing to force."""
    ds = decide(movie().snapshot(), strict())
    out = force(ds, OLD, (1, h("new")), (1, h("nobody")))
    assert [r.key for r in out.refused] == sorted([(1, h("new")), (1, h("nobody"))])
    assert all("not a candidate" in r.reasons[0].message for r in out.refused)


def test_shared_data_is_kept_as_usual() -> None:
    w = movie()
    w.torrent(h("x"), name="old")  # an unrelated torrent on the same files
    (d,) = decide(w.snapshot(), strict())
    (a,) = force([d], OLD).plan.actions
    assert a.action is RuleAction.REMOVE_KEEP_DATA and a.delete_data is False


# ------------------------------------------------------------------------------------------------ data groups


def group():
    return decide(with_cross_seeds(group_of_three().snapshot()), cleaning(strict(days=5000)), NOW)


def test_a_group_member_alone_never_takes_the_data_and_never_forces_the_others() -> None:
    ds = group()
    assert len(ds) == 3 and all(d.status is DecisionStatus.WAITING and d.delete_data for d in ds)
    out = force(ds, (1, A))
    assert out.plan.actions == () and out.refused[0].reasons[0].code is R.GROUP_INCOMPLETE
    out = force(ds, ForceOrder((1, A), keep_data=True))
    assert out.refused == () and [(a.key, a.delete_data) for a in out.plan.actions] == [((1, A), False)]


def test_the_whole_group_runs_in_the_usual_order() -> None:
    ds = group()
    out = force(ds, (1, A), (1, X), (1, Y))
    assert out.refused == () and [a.key[1] for a in out.plan.actions] == [*sorted([X, Y]), A]
    assert len({a.group for a in out.plan.actions}) == 1 and out.plan.actions[-1].delete_data
    two = force(ds, (1, A), (1, X), ForceOrder((1, Y), keep_data=True))
    assert [r.key[1] for r in two.refused] == sorted([A, X])  # a member that keeps the data stops the deletion


def test_a_group_with_an_excluded_member_keeps_the_data() -> None:
    w = group_of_three()
    pol = dataclasses.replace(cleaning(strict()), exclusions=(Exclusion(ExclusionKind.HASH, X),))
    ds = decide(with_cross_seeds(w.snapshot()), pol, NOW)
    out = force(ds, (1, A), (1, X), (1, Y))
    assert [r.key[1] for r in out.refused] == [X]
    assert not any(a.delete_data for a in out.plan.actions)


# ----------------------------------------------------------------------------------------- unregistered torrents


def unregistered(w: TrackerWatch, st=None):
    world = World()
    world.torrent(h("dead"), name="dead", tracker_status=(st or status(),), tracker_count=1)
    snap = with_working(turned_on(world.snapshot(), {(1, h("dead")): w}))
    return evaluate(detect(snap, UNOW), snap, policy(), UNOW)


DEAD = (1, h("dead"))


def test_forces_the_wait_and_the_owners_kind_of_hold() -> None:
    (d,) = unregistered(watch(0.5, 1))
    assert {(u.code, u.unit) for u in d.unmet} == {
        (R.UNREGISTERED_NOT_PERSISTENT, UnmetUnit.SECONDS),
        (R.UNREGISTERED_NOT_PERSISTENT, UnmetUnit.SCANS),
    }
    assert [a.delete_data for a in force([d], DEAD).plan.actions] == [False]
    world = World()
    world.torrent(h("dead"), name="dead", tracker_status=(status(),), tracker_count=1)  # its tracker's only torrent
    snap = turned_on(world.snapshot(), {DEAD: watch(5)})
    (d,) = evaluate(detect(snap, UNOW), snap, policy(), UNOW)
    assert [u.code for u in d.unmet] == [R.UNREGISTERED_TRACKER_HOLD] and d.unmet[0].until is not None
    assert force([d], DEAD).refused == ()


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("unhealthy", R.UNREGISTERED_TRACKER_UNHEALTHY),
        ("asking", R.UNREGISTERED_NOT_CONFIRMED),
        ("other_tracker", R.UNREGISTERED_OTHER_TRACKERS),
    ],
)
def test_never_when_the_message_cannot_be_believed(case, code) -> None:
    world = World()
    st = status(state=TrackerState.UPDATING) if case == "asking" else status()
    world.torrent(h("dead"), name="dead", tracker_status=(st,), tracker_count=2 if case == "other_tracker" else 1)
    if case == "unhealthy":
        for i in range(20):
            world.torrent(
                h(f"b{i:03x}"), name=f"b{i}", tracker_status=(status("Connection timed out"),), tracker_count=1
            )
    snap = turned_on(world.snapshot(), {DEAD: watch(30)})
    ds = evaluate(detect(snap, UNOW), snap, policy(), UNOW)
    out = force(ds, DEAD, )  # fmt: skip
    assert out.plan.actions == () and code in {r.code for r in out.refused[0].reasons}


# ------------------------------------------------------------------------------------------- random worlds


@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
@pytest.mark.parametrize("cross", [False, True])
def test_forcing_anything_never_deletes_data_that_something_uses(links, cross) -> None:
    """The owner orders random torrents, candidates or not. Whatever is planned deletes no data of a torrent that
    stays, of a recently vanished one, of the library or of a media server, and touches nothing that was not ordered."""
    removed = deleted = refused = overridden = 0
    for seed in range(200):
        rng = random.Random(seed * 17 + 5)  # noqa: S311 - test data
        sim = simulate(seed + 40_000, links=links)
        snap = sim.world.snapshot()
        pol = random_policy(rng)
        rules = tuple(
            dataclasses.replace(r, min_seed_time=timedelta(days=4000), grace=timedelta(days=5000)) for r in pol.rules
        )
        if rng.random() < 0.7:  # nothing is ready by its rules
            pol = dataclasses.replace(pol, rules=rules)
        snap, in_place = _use_in_place(snap, rng) if rng.random() < 0.3 else (snap, set())
        if rng.random() < 0.5:
            snap, _ = _mixed(snap, rng, 0.4)
        lost: set = set()
        if rng.random() < 0.3:
            snap, lost = _lose(snap, rng, 2)
        if cross:
            snap, pol = with_cross_seeds(snap), cleaning(pol, hardlinks=links == "hardlink")
        else:
            pol = dataclasses.replace(pol, cross_seeds_use_hardlinks=links == "hardlink")
        listed = {(t.client_id, t.hash) for c in snap.clients for t in c.torrents}
        ds = evaluate(detect(snap, NOW), snap, pol, NOW)
        candidates = {d.assessment.key: d for d in ds}
        wanted = [k for k in sorted(listed) if rng.random() < (0.9 if k in candidates else 0.05)]
        orders = [ForceOrder(k, keep_data=rng.random() < 0.2) for k in wanted]
        out = plan_forced(ds, orders)
        assert {a.key for a in out.plan.actions} <= set(wanted)
        assert not {a.key for a in out.plan.actions} & {r.key for r in out.refused}
        refused += len(out.refused)
        overridden += sum(bool(candidates[a.key].unmet) for a in out.plan.actions)
        adapters = adapters_for(snap)
        execute(out.plan, adapters, dry_run=True, clock=lambda: NOW)
        assert not any(c.calls for c in adapters.values())
        execute(out.plan, adapters, dry_run=False, clock=lambda: NOW)
        gone = {(cid, hh) for cid, c in adapters.items() for _, hh, _ in c.calls}
        live = live_hashes(sim)
        for cid, c in adapters.items():
            for name, hh, kw in c.calls:
                key = (cid, hh)
                assert name == "remove"
                removed += 1
                if not kw["delete_data"]:
                    continue
                deleted += 1
                files = sim.owns.get(key, sim.phys[key])
                for k in (listed | lost) - gone - {key}:
                    assert not files & sim.phys[k], f"seed {seed}: {key} deleted data of {k}"
                if any(hh == g for g in sim.hashes):
                    assert hh not in live and hh not in sim.plex_listed, seed
                if candidates[key].kind.value == "unregistered":
                    assert key not in in_place, seed
    assert removed > 60 and deleted > 20 and refused > 20 and overridden > 30, (removed, deleted, refused, overridden)
