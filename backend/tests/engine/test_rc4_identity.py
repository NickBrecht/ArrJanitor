"""With clean_unregistered off and nothing vanished or reappeared, every engine output is identical to 2.0.0-rc.4,
compared against a frozen copy of that engine over random worlds, also with clean_cross_seeds on.

Documented differences: a torrent without a tracker host waits (NO_TRACKER_HOST, SPEC 6.1) instead of falling under the
default rule; a superseded torrent with video files that no import accounts for needs the owner's approval (5.8)."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.models import DecisionStatus, Mode, ReasonCode, TrackerState, TrackerStatus, UnreadClient

from . import _rc4_engine as rc4
from ._world import T0, at, cleaning, policy, with_cross_seeds
from .test_adversarial import noisy, random_policy, simulate
from .test_cross_seeds import base, group_of_three
from .test_rc1_identity import _adapters, undescribed, unflagged

Random = random.Random
NOW = T0 + timedelta(days=3000)


def _pipeline(eng, snap, pol, now, seed):
    a = eng.detect(snap, now)
    d = eng.evaluate(a, snap, pol, now)
    rng = Random(seed)
    mode = rng.choice(list(Mode))
    approved = {x.key for x in a if rng.random() < 0.5}
    p = eng.plan(d, mode=mode, approved=approved, max_actions=rng.choice([0, 1, 3, 10_000]))
    return (
        unflagged(a),
        undescribed(d),
        p,
        eng.execute(p, _adapters(snap, Random(seed)), dry_run=False, clock=lambda: now),
    )


def _world(seed, links, cross):
    rng = Random(seed * 7 + 5)
    snap = simulate(seed, links=links).world.snapshot(events_transform=noisy(rng) if seed % 2 else None)
    pol = random_policy(rng)
    if len(snap.clients) > 1 and rng.random() < 0.3:  # one client is disabled: its torrents are only possible users
        gone = snap.clients[-1]
        unread = UnreadClient(gone.client_id, gone.name, "disabled", at(900), gone.torrents)
        snap = dataclasses.replace(snap, clients=snap.clients[:-1], unread_clients=(unread,))
    if cross:
        snap, pol = with_cross_seeds(snap), cleaning(pol, hardlinks=rng.random() < 0.5)
    return snap, pol


def _edit(snap, change):
    clients = tuple(dataclasses.replace(c, torrents=tuple(change(t) for t in c.torrents)) for c in snap.clients)
    return dataclasses.replace(snap, clients=clients)


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
def test_settings_off_matches_rc4_over_random_worlds(links, cross) -> None:
    actions = 0
    for seed in range(200):
        snap, pol = _world(seed, links, cross)
        now = T0 + timedelta(days=Random(seed).choice([1, 30, 3000]))
        new, old = _pipeline(engine, snap, pol, now, seed), _pipeline(rc4, snap, pol, now, seed)
        assert new == old, seed
        actions += len(new[2].actions)
    assert actions > 40


def test_cross_seed_scenarios_match_rc4() -> None:
    for i, w in enumerate((base(), group_of_three(), base({"save_path": "/downloads"}))):
        for links in (False, True):
            snap, pol = with_cross_seeds(w.snapshot()), cleaning(policy(), hardlinks=links)
            assert _pipeline(engine, snap, pol, NOW, i) == _pipeline(rc4, snap, pol, NOW, i)


def test_setting_off_ignores_tracker_states() -> None:
    """Tracker states that reach the engine while the setting is off change nothing."""
    said = (TrackerStatus("tracker.example.org", TrackerState.ERROR, "Unregistered torrent"),)
    for seed in range(40):
        snap, pol = _world(seed, None, False)
        told = _edit(snap, lambda t: dataclasses.replace(t, tracker_status=said, tracker_count=1))
        assert _pipeline(engine, told, pol, NOW, seed) == _pipeline(rc4, snap, pol, NOW, seed)


@pytest.mark.parametrize("cross", [False, True])
def test_only_difference_is_the_wait_without_a_tracker(cross) -> None:
    differs = 0
    for seed in range(200):
        snap, pol = _world(seed, None, cross)
        rng = Random(seed)
        snap = _edit(snap, lambda t, rng=rng: dataclasses.replace(t, trackers=()) if rng.random() < 0.4 else t)
        bare = {(t.client_id, t.hash) for c in snap.clients for t in c.torrents if not t.trackers}
        a_new, d_new, _, _ = _pipeline(engine, snap, pol, NOW, seed)
        a_old, d_old, _, _ = _pipeline(rc4, snap, pol, NOW, seed)
        assert a_new == a_old
        assert [d.assessment.key for d in d_new] == [d.assessment.key for d in d_old]
        for n, o in zip(d_new, d_old, strict=True):
            if n.assessment.key in bare:
                assert n.status is (DecisionStatus.KEEP if o.status is DecisionStatus.KEEP else DecisionStatus.WAITING)
                assert ReasonCode.NO_TRACKER_HOST in {r.code for r in n.reasons}
                assert (n.action, n.delete_data, n.eligible_at) == (o.action, o.delete_data, None)
                differs += n.status is not o.status
            elif not cross:
                assert n == o, seed
            elif n != o:  # its data group waits for a member without a tracker
                assert n.status is DecisionStatus.WAITING and set(n.group_waiting_for) & bare
        auto = [
            {x.key for x in e.plan(d, mode=Mode.AUTO, approved=(), max_actions=10**6).actions}
            for e, d in ((engine, d_new), (rc4, d_old))
        ]
        assert auto[0] <= auto[1] and not auto[0] & bare
    assert differs > 10


def _forget_one_file(snap, rng):
    """Some torrents hold a file that their imports never took: the history names another file of theirs instead."""
    lost = {}
    for c in snap.clients:
        for t in c.torrents:
            names = [f.rsplit("/", 1)[-1] for f in t.files or ()]
            if len(names) > 1 and rng.random() < 0.6:
                lost.setdefault(t.hash, (names[0], names[1]))

    def change(e):
        gone, other = lost.get((e.download_id or "").lower(), ("", ""))
        if gone and e.dropped_path and e.dropped_path.endswith("/" + gone):
            return dataclasses.replace(e, dropped_path=e.dropped_path.replace(gone, other))
        return e

    arr = tuple(dataclasses.replace(s, events=tuple(change(e) for e in s.events)) for s in snap.arr)
    return dataclasses.replace(snap, arr=arr), set(lost)


@pytest.mark.parametrize("cross", [False, True])
def test_only_difference_is_the_approval_for_files_never_imported(cross) -> None:
    held = 0
    for seed in range(200):
        snap, pol = _world(seed, None, cross)
        snap, partial = _forget_one_file(snap, Random(seed))
        d_new = undescribed(engine.evaluate(engine.detect(snap, NOW), snap, pol, NOW))
        d_old = rc4.evaluate(rc4.detect(snap, NOW), snap, pol, NOW)
        flagged = {d.assessment.key for d in d_new if d.requires_approval}
        for n, o in zip(d_new, d_old, strict=True):
            parents = {p.key[1] for p in n.assessment.cross_seed_parents}
            expected = bool((parents or {n.assessment.key[1]}) & partial)
            assert (n.assessment.unaccounted_files > 0) is expected, seed
            assert not n.requires_approval or expected
            same = dataclasses.replace(
                n,
                assessment=dataclasses.replace(n.assessment, unaccounted_files=0),
                requires_approval=False,
                reasons=tuple(r for r in n.reasons if r.code is not ReasonCode.UNACCOUNTED_FILES),
            )
            assert same == o, seed  # status, action and data rule stay as they were
        old = rc4.plan(d_old, mode=Mode.AUTO, approved=(), max_actions=10**6)
        assert engine.plan(d_new, mode=Mode.AUTO, approved=flagged, max_actions=10**6) == old
        auto = {a.key for a in engine.plan(d_new, mode=Mode.AUTO, approved=(), max_actions=10**6).actions}
        assert not auto & flagged and auto <= {a.key for a in old.actions}
        held += len({a.key for a in old.actions} & flagged)
    assert held > 10
