"""SPEC 5.6 property tests: physical-file safety of cross-seed cleanup with data groups (X2, X9-X11), and monotonic
safety of the proof (X2/X7b): adding evidence of use only moves a cross-seed toward "kept"."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor.contracts.download_client import DownloadClientConfig
from arrjanitor.contracts.errors import IntegrationError, ServiceUnreachableError
from arrjanitor.contracts.models import ActionStatus, ClientKind, DecisionStatus, Mode, RuleAction
from arrjanitor.contracts.testing import FakeDownloadClient
from arrjanitor.engine import detect, evaluate, execute, plan

from ._world import T0, cleaning, h, policy, rule, with_cross_seeds
from .test_adversarial import live_hashes, random_policy, simulate

Random = random.Random


def _grabbed(snap) -> set[str]:
    return {
        e.download_id.lower() for s in snap.arr for e in s.events if e.download_id and e.event_type.value == "grabbed"
    }


def _run(sim, pol, now, rng: Random | None = None):
    snap = with_cross_seeds(sim.world.snapshot())
    assessments = detect(snap, now)
    decisions = evaluate(assessments, snap, pol, now)
    p = plan(decisions, mode=Mode.AUTO, approved=(), max_actions=10**6)
    hashes = [t.hash for cs in snap.clients for t in cs.torrents]
    fail = {}
    if rng is not None:
        for x in rng.sample(hashes, k=min(len(hashes), rng.randint(0, 2))):
            fail[x] = IntegrationError("boom") if rng.random() < 0.7 else ServiceUnreachableError("down")
    adapters = {
        cs.client_id: FakeDownloadClient(
            DownloadClientConfig(cs.client_id, "c", ClientKind.DELUGE, "http://127.0.0.1:1"),
            torrents=cs.torrents,
            fail_on=fail,
        )
        for cs in snap.clients
    }
    results = execute(p, adapters, dry_run=False, clock=lambda: now)
    return snap, assessments, decisions, p, results


def _check_physical(sim, snap, results) -> int:
    """Replay the results in order: when a torrent's data is deleted, no torrent still present may need any file it
    removes (symlink copies need the original's files; same-path and cross-client copies may be the same files).
    Returns the number of data deletes."""
    present = {(cs.client_id, t.hash) for cs in snap.clients for t in cs.torrents}
    needs = {k: set(v) | sim.owns.get(k, set()) for k, v in sim.phys.items()}
    deletes = 0
    for r in results:
        if r.status is not ActionStatus.OK:
            continue
        k = r.planned.key
        if r.planned.action is RuleAction.REMOVE_WITH_DATA and r.planned.delete_data:
            gone = sim.owns.get(k, sim.phys[k])
            for other in present - {k}:
                assert not (needs.get(other, set()) & gone), f"deleted data of {k} still needed by {other}"
            deletes += 1
        if r.planned.action in (RuleAction.REMOVE_WITH_DATA, RuleAction.REMOVE_KEEP_DATA):
            present.discard(k)
    return deletes


@pytest.mark.parametrize("links", [None, "symlink", "hardlink"])
def test_cross_seed_cleanup_never_deletes_data_still_needed(links) -> None:
    """Random worlds with same-path, cross-client and link-folder cross-seeds; random policies and adapter failures.
    No data delete ever runs while a torrent that may need the files is present (also after a failure part-way),
    and nothing that shares files with a live torrent is touched."""
    cross_deleted = groups = deletes = 0
    for seed in range(250):
        rng = Random(seed * 5 + 3)
        sim = simulate(seed, links=links)
        now = T0 + timedelta(days=rng.choice([30, 3000]))
        pol = cleaning(random_policy(rng), hardlinks=links == "hardlink" and rng.random() < 0.7)
        snap, assessments, decisions, p, results = _run(sim, pol, now, rng)
        deletes += _check_physical(sim, snap, results)
        grabbed = _grabbed(snap)
        live = live_hashes(sim) | sim.plex_listed
        live_files = set().union(*(f for k, f in sim.phys.items() if k[1] in live)) if live else set()
        for a in p.actions:
            assert a.key[1] not in live
            if a.key[1] not in grabbed:  # a cross-seed: never one of a live torrent's files
                assert not (sim.phys[a.key] & live_files), (seed, a.key)
        removed = {r.planned.key for r in results if r.status is ActionStatus.OK}
        cross_deleted += len({k for k in removed if k[1] not in grabbed})
        groups += len({a.group for a in p.actions if a.group})
    print(f"links={links} deletes={deletes} cross_seeds_removed={cross_deleted} groups={groups}")
    assert deletes > 50 and cross_deleted > 10 and groups > 5, (deletes, cross_deleted, groups)


# ------------------------------------------------------------------------------- monotonic safety (X2/X7b)


def _proven_and_deleting(world, pol, now):
    snap = with_cross_seeds(world.snapshot())
    a = detect(snap, now)
    grabbed = _grabbed(snap)
    proven = {x.key for x in a if x.superseded and x.key[1] not in grabbed}
    d = evaluate(a, snap, pol, now)
    deleting = {x.assessment.key for x in d if x.delete_data and x.status is DecisionStatus.ELIGIBLE}
    return proven, deleting, a


def _superseded_grabbed(a) -> set:
    return {x.key for x in a if x.superseded and not x.cross_seed_parents}


def _children(assessments):
    return [x for x in assessments if x.cross_seed_parents]


def _perturb(sim, assessments, rng: Random, kind: str) -> bool:
    """Add evidence of use. Returns False when the world has nothing to perturb this way."""
    w = sim.world
    kids = _children(assessments)
    if not kids:
        return False
    kid = rng.choice(kids)
    later = T0 + timedelta(days=10_000)
    if kind == "child_file":  # the child's file list turns out to hold one more media file
        for cid, ts in w.torrents.items():
            for i, t in enumerate(ts):
                if (cid, t.hash) == kid.key and t.files is not None and t.file_sizes is not None:
                    size = rng.randint(2**21, 2**33)
                    ts[i] = dataclasses.replace(t, files=(*t.files, "x/extra.mkv"), file_sizes=(*t.file_sizes, size),
                                                size_bytes=t.size_bytes + size)  # fmt: skip
                    return True
        return False
    if kind == "current_parent":  # another grabbed torrent with the child's file, still current
        t = next(t for cs in w.torrents.values() for t in cs if (t.client_id, t.hash) == kid.key)
        if not t.files or t.file_sizes is None:
            return False
        z = h(rng.getrandbits(64))
        m = w.ep(10_000 + rng.randrange(1000))
        w.grab(z, m, later)
        w.imp(z, m, later + timedelta(minutes=1), f"/tv/z{z[-6:]}.mkv")
        j = rng.randrange(len(t.files))
        w.torrent(z, client=rng.choice([1, 2]), name="z", files=(f"z/{t.files[j].split('/')[-1]}",),
                  file_sizes=(t.file_sizes[j],), size_bytes=t.file_sizes[j])  # fmt: skip
        return True
    present = [p for p in kid.cross_seed_parents if p.present]
    if not present:
        return False
    parent = rng.choice(present)
    pa = next(x for x in assessments if x.key == parent.key)
    if not pa.media:
        return False
    ma = rng.choice(pa.media)
    if kind == "parent_current":  # the parent's release is imported again (D6)
        w.imp(parent.key[1], ma.media, later, f"/tv/again{parent.key[1][-6:]}.mkv")
        return True
    if kind == "same_size":  # X7b: the current library file has the size of one of the child's files
        item = w.instances[ma.media.instance_id]["library"].get(ma.media)
        t = next(t for cs in w.torrents.values() for t in cs if (t.client_id, t.hash) == kid.key)
        if item is None or item.current_file is None or not t.file_sizes:
            return False
        cf = item.current_file
        w.set_file(ma.media, cf.path, cf.date_added, file_id=cf.file_id, size=rng.choice(t.file_sizes))
        return True
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["child_file", "current_parent", "parent_current", "same_size"])
def test_adding_evidence_only_moves_cross_seeds_toward_kept(kind) -> None:
    changed = applied = 0
    for seed in range(200):
        rng = Random(seed * 11 + 7)
        links = rng.choice([None, "symlink", "hardlink"])
        now = T0 + timedelta(days=20_000)
        pol = cleaning(policy(max_actions=10**6), hardlinks=rng.random() < 0.5)
        sim = simulate(seed, links=links)
        p0, d0, a0 = _proven_and_deleting(sim.world, pol, now)
        if not _perturb(sim, a0, rng, kind):
            continue
        applied += 1
        p1, d1, a1 = _proven_and_deleting(sim.world, pol, now)
        if _superseded_grabbed(a1) - _superseded_grabbed(a0):
            # the new import also replaced another torrent's file: that is a new supersession, not added evidence
            applied -= 1
            continue
        assert p1 <= p0, (seed, kind, p1 - p0)
        assert d1 <= d0, (seed, kind, d1 - d0)
        changed += (p1 != p0) or (d1 != d0)
    print(f"{kind}: applied={applied} changed={changed}")
    assert applied > 20 and changed > 3, (applied, changed)


def test_more_torrents_present_never_add_data_deletes_for_existing_ones() -> None:
    """A new not-grabbed copy of a cross-seed (another client or link folder) joins its data group: existing
    torrents can only lose data deletes (the copy may still be waiting on its own rule)."""
    changed = 0
    for seed in range(200):
        rng = Random(seed)
        now = T0 + timedelta(days=rng.choice([30, 20_000]))
        pol = cleaning(policy(default=rule(9999, default=True, seed_hours=1), max_actions=10**6))
        sim = simulate(seed, links=rng.choice([None, "symlink"]))
        _, d0, a0 = _proven_and_deleting(sim.world, pol, now)
        kids = [k for k in _children(a0) if k.key in d0] or _children(a0)
        if not kids:
            continue
        kid = rng.choice(kids)
        t = next(t for cs in sim.world.torrents.values() for t in cs if (t.client_id, t.hash) == kid.key)
        z = h(rng.getrandbits(64))
        sim.world.torrent(z, client=rng.choice([1, 2]), name=t.name, save_path=f"/links/{z[-4:]}", files=t.files,
                          file_sizes=t.file_sizes, size_bytes=t.size_bytes,
                          seeding_time=timedelta(hours=rng.choice([0, 0, 10**5])))  # fmt: skip
        _, d1, _ = _proven_and_deleting(sim.world, pol, now)
        before = {k for k in d0}
        assert {k for k in d1 if k[1] != z} <= before, seed
        changed += {k for k in d1 if k[1] != z} != d0
    assert changed > 3, changed
