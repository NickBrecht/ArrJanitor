"""Monotonic safety of 2.0.0-rc.2's unknown parts (SPEC 4.4 step 8, 5.6 X2a, 6.4, 6.4b): an unknown file size, an
unusable file list or a torrent of a client not read in this run may only move decisions toward keeping data. Over
random worlds, with cross-seed cleanup off and on, each perturbation may only shrink the superseded set, the set of
decisions that delete data and the set of planned data deletes."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor.contracts.models import Mode, UnreadClient
from arrjanitor.engine import detect, evaluate, plan

from ._world import T0, at, cleaning, h, with_cross_seeds
from .test_adversarial import random_policy, simulate

Random = random.Random
N_WORLDS = 120


def _map(snap, fn):
    clients = tuple(dataclasses.replace(cs, torrents=tuple(fn(t) for t in cs.torrents)) for cs in snap.clients)
    return dataclasses.replace(snap, clients=clients)


def _decoys(snap, rng: Random):
    """Torrents with a file of the same base name as a live torrent's file but another size (a different release),
    in another directory of either client: they share nothing while sizes are known."""
    clients = list(snap.clients)
    ids = [c.client_id for c in clients]
    for cs in snap.clients:
        extra = []
        for t in cs.torrents:
            if t.files and t.file_sizes and rng.random() < 0.3:
                n = t.files[0].rsplit("/", 1)[-1]
                size = (t.file_sizes[0] or 0) + 12_345
                extra.append(dataclasses.replace(t, client_id=rng.choice(ids), hash=h(rng.getrandbits(64)),
                                                 name=f"decoy-{n}", save_path="/decoys", content_path=f"/decoys/{n}",
                                                 files=(n,), file_sizes=(size,), size_bytes=size,
                                                 category="decoy"))  # fmt: skip
        for t in extra:
            j = next(k for k, c in enumerate(clients) if c.client_id == t.client_id)
            clients[j] = dataclasses.replace(clients[j], torrents=clients[j].torrents + (t,))
    return dataclasses.replace(snap, clients=tuple(clients))


def _none_size(snap, rng: Random):
    """Base: the world plus decoys. Perturbed: some known sizes replaced by None (one file, or every file of a
    torrent)."""
    snap = _decoys(snap, rng)

    def fn(t):
        if not t.file_sizes or rng.random() > 0.4:
            return t
        sizes = list(t.file_sizes)
        for i in range(len(sizes)) if rng.random() < 0.3 else [rng.randrange(len(sizes))]:
            sizes[i] = None
        return dataclasses.replace(t, file_sizes=tuple(sizes))

    return snap, _map(snap, fn)


def _unusable(snap, rng: Random):
    """Base: some torrents without a file list (rc.1 view). Perturbed: the same torrents with an unusable list."""
    picked = {(cs.client_id, t.hash) for cs in snap.clients for t in cs.torrents if rng.random() < 0.35}

    def base(t):
        return dataclasses.replace(t, files=None, file_sizes=None) if (t.client_id, t.hash) in picked else t

    def bad(t):
        if (t.client_id, t.hash) not in picked:
            return t
        return dataclasses.replace(t, files=(), file_sizes=(), file_list_problem="file 1 has no name")

    return _map(snap, base), _map(snap, bad)


def _unread(snap, rng: Random):
    """Base: the world. Perturbed: plus one or two unread clients holding copies of some live torrents (same data,
    renamed, single episode, without a file list, other mount) and unrelated torrents."""
    live = [t for cs in snap.clients for t in cs.torrents]
    unread = []
    for cid, reason in rng.sample([(3, "disabled"), (-7, "removed")], k=rng.randint(1, 2)):
        ts = []
        for t in rng.sample(live, k=min(len(live), rng.randint(0, 6))):
            kind = rng.choice(["same", "mount", "nofiles", "episode", "unknown"])
            x = dict(client_id=cid, hash=h(rng.getrandbits(64)), trackers=())
            if kind == "mount":
                x.update(save_path="/old/mount", content_path=f"/old/mount/{t.name}")
            elif kind == "nofiles":
                x.update(files=None, file_sizes=None, content_path=f"/elsewhere/{t.name}")
            elif kind == "episode" and t.files and t.file_sizes:
                i = rng.randrange(len(t.files))
                n = t.files[i].rsplit("/", 1)[-1]
                x.update(name=n, save_path="/seed", content_path=f"/seed/{n}", files=(n,),
                         file_sizes=(t.file_sizes[i],), size_bytes=t.file_sizes[i] or 1)  # fmt: skip
            elif kind == "unknown" and t.files:
                x.update(save_path="/u", content_path=f"/u/{t.name}", name="renamed", size_bytes=1,
                         file_sizes=tuple(None for _ in t.files))  # fmt: skip
            ts.append(dataclasses.replace(t, **x))
        for _ in range(rng.randint(0, 3)):
            ts.append(dataclasses.replace(rng.choice(live), client_id=cid, hash=h(rng.getrandbits(64)), name="noise",
                                          content_path="/noise/x", files=("noise/x.mkv",), file_sizes=(5,),
                                          size_bytes=5, trackers=()))  # fmt: skip
        unread.append(UnreadClient(cid, f"old-{reason}", reason, at(900), tuple(ts)))
    unread.sort(key=lambda u: u.client_id)
    return snap, dataclasses.replace(snap, unread_clients=tuple(unread))


def _all(snap, rng: Random):
    base, bad = _unusable(snap, rng)
    _, bad = _none_size(bad, rng)
    _, bad = _unread(bad, rng)
    return base, bad


PERTURB = {"none_size": _none_size, "unusable": _unusable, "unread": _unread, "all": _all}


def _outcome(snap, pol, now):
    assessments = detect(snap, now)
    decisions = evaluate(assessments, snap, pol, now)
    p = plan(decisions, mode=Mode.AUTO, approved=(), max_actions=10**6)
    return (
        {a.key for a in assessments if a.superseded},
        {d.assessment.key for d in decisions if d.delete_data},
        {a.key for a in p.actions if a.delete_data},
    )


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("kind", sorted(PERTURB))
def test_unknown_parts_only_move_toward_keeping_data(kind, cross) -> None:
    shrank = 0
    deletes = 0
    for seed in range(N_WORLDS):
        rng = Random(seed * 7 + len(kind) + cross)
        sim = simulate(seed + 9000, links=rng.choice([None, "symlink", "hardlink"]))
        snap = sim.world.snapshot()
        pol = random_policy(rng)
        if cross:
            snap = with_cross_seeds(snap)
            pol = cleaning(pol, hardlinks=rng.random() < 0.5)
        now = T0 + timedelta(days=3000)
        base, bad = PERTURB[kind](snap, rng)
        before, after = _outcome(base, pol, now), _outcome(bad, pol, now)
        for name, b, a in zip(("superseded", "delete", "planned-delete"), before, after, strict=True):
            assert a <= b, f"seed {seed}: {name} grew with {kind}: {a - b}"
        shrank += len(before[1] - after[1])
        deletes += len(before[1])
    assert deletes > 50 and shrank > 0  # not vacuous: data deletes exist and the perturbation removes some
