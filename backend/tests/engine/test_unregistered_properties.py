"""Random worlds with ground truth for SPEC 5.7 and 6.4c.

- P2: whatever the owner approves and chooses, no unregistered removal deletes data that any listed torrent, any
  recently vanished torrent, the current library or a media server uses.
- P3: nothing unregistered is ever planned without the approval of that torrent.
- P4: a torrent missing from the list never turns a decision into a data delete.
"""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor.contracts.models import (
    ArrSnapshot,
    CandidateKind,
    DataChoice,
    DecisionStatus,
    LibraryItem,
    MediaFile,
    MediaRef,
    MediaServerFile,
    MediaServerKind,
    MediaServerSnapshot,
    MediaType,
    Mode,
    TrackerState,
    TrackerWatch,
    VanishedTorrent,
)
from arrjanitor.engine import detect, evaluate, execute, plan

from ._unreg import edit, status, turned_on
from ._world import T0, at, cleaning, with_cross_seeds
from .test_adversarial import live_hashes, random_policy, simulate
from .test_cross_seeds import adapters_for

Random = random.Random
NOW = T0 + timedelta(days=3000)
RELEASED = TrackerWatch(NOW - timedelta(days=30), 90, guard_released=True)


def _keys(snap):
    return [(t.client_id, t.hash) for c in snap.clients for t in c.torrents]


def _mixed(snap, rng, share: float):
    """Some torrents are unregistered beyond doubt; the rest work, or say something else."""
    gone = {k for k in _keys(snap) if rng.random() < share}
    rest = [status("", state=TrackerState.WORKING), status("timed out"), status("who knows"), status("")]

    def change(t):
        s = status() if (t.client_id, t.hash) in gone else rng.choice(rest)
        # a tracker of its own for every torrent: the outage guard is not what is tested here
        host = f"t{t.hash[-8:]}c{t.client_id}.example.org"
        s = dataclasses.replace(s, host=host)
        return dataclasses.replace(t, tracker_status=(s,), tracker_count=1, trackers=(f"https://{host}/a",))

    choices = {k: rng.random() < 0.8 for k in gone if rng.random() < 0.8}
    return turned_on(edit(snap, change), dict.fromkeys(gone, RELEASED), choices=choices), gone


def _lose(snap, rng, n: int):
    lost = set(rng.sample(_keys(snap), k=min(n, len(_keys(snap)))))
    gone = tuple(
        VanishedTorrent(dataclasses.replace(t, trackers=()), NOW - timedelta(hours=1), NOW + timedelta(hours=23))
        for c in snap.clients
        for t in c.torrents
        if (t.client_id, t.hash) in lost
    )
    snap = edit(snap, lambda t: None if (t.client_id, t.hash) in lost else t)
    return dataclasses.replace(snap, vanished=gone), lost


def _use_in_place(snap, rng):
    """The library or a media server uses files right where a torrent has them, without any history."""
    used, lib, plex = set(), {}, []
    ts = [t for c in snap.clients for t in c.torrents if t.files]
    for i, t in enumerate(rng.sample(ts, k=min(len(ts), 3))):
        path = f"{t.save_path}/{rng.choice(t.files)}"
        if rng.random() < 0.5:
            ref = MediaRef(7, MediaType.MOVIE, i)
            lib[ref] = LibraryItem(ref, f"Film {i}", MediaFile(i, path, None, at(1)))
        else:
            plex.append(MediaServerFile(path, rng.choice([None, 5]), f"p{i}", "in place", "L"))
        used.add((t.client_id, t.hash))
    arr = ArrSnapshot(7, snap.arr[0].kind, "films", at(1000), (), lib)
    servers = snap.media_servers
    if plex:
        servers += (MediaServerSnapshot(77, MediaServerKind.PLEX, "inplace", at(1000), (), tuple(plex)),)
    return dataclasses.replace(snap, arr=(*snap.arr, arr), media_servers=servers), used


@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
@pytest.mark.parametrize("cross", [False, True])
def test_no_input_deletes_data_that_something_uses(links, cross) -> None:
    removed = deleted = protected = waited = 0
    for seed in range(250):
        rng = Random(seed * 11 + 3)
        sim = simulate(seed + 20_000, links=links)
        snap, pol = sim.world.snapshot(), random_policy(rng)
        snap, in_place = _use_in_place(snap, rng) if rng.random() < 0.5 else (snap, set())
        snap, gone = _mixed(snap, rng, rng.choice([0.2, 0.6, 1.0]))
        lost: set = set()
        if rng.random() < 0.5:
            snap, lost = _lose(snap, rng, rng.randint(1, 3))
        if cross:
            snap, pol = with_cross_seeds(snap), cleaning(pol, hardlinks=rng.random() < 0.5)
        else:
            pol = dataclasses.replace(pol, cross_seeds_use_hardlinks=rng.random() < 0.5)
        listed = set(_keys(snap))
        ds = [d for d in evaluate(detect(snap, NOW), snap, pol, NOW) if d.kind is CandidateKind.UNREGISTERED]
        assert {d.assessment.key for d in ds} <= gone & listed
        p = plan(ds, mode=Mode.AUTO, approved=_keys(snap), max_actions=10**6)
        assert plan(ds, mode=Mode.AUTO, approved=(), max_actions=10**6).actions == ()  # P3
        adapters = adapters_for(snap)
        execute(p, adapters, dry_run=True, clock=lambda: NOW)
        assert not any(c.calls for c in adapters.values())
        execute(p, adapters, dry_run=False, clock=lambda: NOW)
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
                for k in (listed | lost) - {key}:
                    assert not files & sim.phys[k], f"seed {seed}: {key} deleted data of {k}"
                if any(hh == g for g in sim.hashes):  # its own imports
                    assert hh not in live, f"seed {seed}: {key} is in the library"
                    assert hh not in sim.plex_listed, f"seed {seed}: {key} is in a media server"
                assert key not in in_place, f"seed {seed}: {key} is used where it lies"
        protected += sum(d.data_choice is DataChoice.KEEP_REQUIRED for d in ds)
        waited += sum(bool(d.shares_data_with_vanished) for d in ds)
    print(f"removed={removed} deleted={deleted} protected={protected} waited={waited}")
    assert deleted > 100 and removed > deleted and protected > 200 and waited > 3


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("on", [False, True])
def test_a_torrent_missing_from_the_list_never_adds_a_data_delete(on, cross) -> None:
    before_total = wrong = 0
    for seed in range(300):
        rng = Random(seed)
        snap, pol = simulate(seed + 40_000, links=rng.choice([None, "symlink"])).world.snapshot(), random_policy(rng)
        if on:
            snap, _ = _mixed(snap, rng, 0.5)
        if cross:
            snap, pol = with_cross_seeds(snap), cleaning(pol, hardlinks=rng.random() < 0.5)

        def deletes(s, pol=pol):
            ds = evaluate(detect(s, NOW), s, pol, NOW)
            p = plan(ds, mode=Mode.AUTO, approved=_keys(s), max_actions=10**6)
            assert all(d.status is DecisionStatus.WAITING for d in ds if d.shares_data_with_vanished)
            return {a.key for a in p.actions if a.delete_data}

        before = deletes(snap)
        before_total += len(before)
        for key in rng.sample(_keys(snap), k=min(4, len(_keys(snap)))):
            t = next(t for c in snap.clients for t in c.torrents if (t.client_id, t.hash) == key)
            unnoticed = edit(snap, lambda x, key=key: None if (x.client_id, x.hash) == key else x)
            gone = VanishedTorrent(t, NOW - timedelta(hours=1), NOW + timedelta(hours=23))
            after = deletes(dataclasses.replace(unnoticed, vanished=(gone,)))
            assert after <= before - {key}, f"seed {seed}: without {key} also {after - before}"
            wrong += len(deletes(unnoticed) - before)
    assert before_total > 50 and wrong > 5  # without the hold a short list does delete shared data
