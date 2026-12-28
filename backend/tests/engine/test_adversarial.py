"""Adversarial tests: a randomised *arr simulator with ground truth, history noise, clock edges, scale.

Core safety property: a torrent whose data is the current library file of ANY item is never superseded and
never planned or acted on, whatever the rule configuration, mode or history noise.
"""

from __future__ import annotations

import dataclasses
import random
import time
from datetime import UTC, timedelta, timezone

import pytest

from arrjanitor import engine
from arrjanitor.contracts.models import (
    ArrKind,
    ClientKind,
    CrossSeedPolicy,
    DecisionStatus,
    DownloadClientConfig,
    Exclusion,
    ExclusionKind,
    Mode,
    RuleAction,
    SeedRequirement,
    UnreadClient,
    apply_path_mappings,
)
from arrjanitor.contracts.testing import FakeDownloadClient
from arrjanitor.engine import detect, evaluate, execute, plan

from ._world import T0, World, at, cleaning, h, hardlinks, policy, rule, with_cross_seeds

Random = random.Random  # seeded, deterministic test data (not crypto)
MANUAL, MISSING, REMOVED, FOREIGN = "<manual>", "<missing>", "<removed>", "<foreign>"


@dataclasses.dataclass
class Sim:
    world: World
    truth: dict  # MediaRef -> hash of the download whose import produced the current file, or a marker
    hashes: list[str]
    produced: dict  # hash -> every library path its imports ever had (import path + renames of its files)
    phys: dict  # (client_id, hash) -> set of physical data files the torrent points at (cross-seeds share)
    plex_listed: set  # hashes that some media server lists (by produced path or file name + size)
    plex_unknowable: set = dataclasses.field(default_factory=set)  # listed, but no history ties the path to it
    linked: set = dataclasses.field(default_factory=set)  # (client, hash) of torrents with a same-client link copy
    owns: dict = dataclasses.field(default_factory=dict)  # files a data delete removes, when not phys (symlinks)


def simulate(seed: int, *, n_media: int = 8, n_ops: int = 40, links: str | None = None) -> Sim:
    """``links``: None, "symlink" or "hardlink": a cross-seed tool adds same-client copies in a link directory.
    Symlink copies point at the original's physical files; hardlink copies are separate physical files (deleting
    the original's data leaves them intact). None draws nothing extra, so existing seeds keep their worlds."""
    rng = Random(seed)
    w = World()
    if rng.random() < 0.4:
        w.instance(2, ArrKind.SONARR, "anime")
    insts = sorted(w.instances)
    media = [w.ep(i, inst=rng.choice(insts)) for i in range(1, n_media + 1)]
    truth: dict = {}
    hashes: list[str] = []
    produced: dict = {}
    t = T0
    paths = iter(range(10**9))
    current_path: dict = {}
    files_at: dict = {}  # path -> [(origin hash or marker, size)] of every file that ever sat there, in order
    imported_by: dict = {}  # hash -> media it imported

    def fsize() -> int:
        return rng.randint(2**20, 2**34)

    def tick() -> None:
        nonlocal t
        t += timedelta(seconds=rng.choice([0, 0, 1, 30, 3600, 86400]))

    for _ in range(n_ops):
        tick()
        op = rng.choices(
            ["grab_import", "grab_only", "manual", "rename", "move", "delete", "remove", "rescan"],
            weights=[10, 2, 1, 2, 1, 1, 0.5, 0.5],
        )[0]
        if op in ("grab_import", "grab_only"):
            if hashes and rng.random() < 0.25:
                dl = rng.choice(hashes)  # re-grab of an existing release (D5/D6)
            else:
                dl = h(rng.getrandbits(64))
                hashes.append(dl)
            alive = [m for m in media if truth.get(m) != REMOVED]
            if not alive:
                continue
            pack = rng.sample(alive, k=min(len(alive), rng.choice([1, 1, 2, 4])))
            for m in pack:
                w.grab(dl.upper() if rng.random() < 0.3 else dl, m, t)
            if op == "grab_only":
                if rng.random() < 0.5:
                    w.queue(dl, inst=pack[0].instance_id)
                continue
            tick()
            multi = rng.random() < 0.2  # multi-episode file shared by the pack
            shared = f"/tv/{next(paths)}.mkv"
            for m in pack:
                if rng.random() < 0.35 and m in current_path:
                    path = current_path[m]  # in-place upgrade: same library path as the file it replaces (R12)
                else:
                    path = shared if multi else f"/tv/{next(paths)}.mkv"
                size = fsize()
                w.imp(dl, m, t, path, record_file_id=rng.random() < 0.5,
                      date_added=t + timedelta(seconds=rng.randint(0, 5)), size=size)  # fmt: skip
                files_at.setdefault(path, []).append((dl, size))
                imported_by.setdefault(dl, set()).add(m)
                truth[m] = dl
                current_path[m] = path
                produced.setdefault(dl, set()).add(path)
        elif op == "manual":
            m = rng.choice(media)
            if truth.get(m) == REMOVED:
                continue
            path = f"/tv/{next(paths)}.mkv"
            size = fsize()
            w.imp(None, m, t, path, size=size)
            files_at.setdefault(path, []).append((MANUAL, size))
            truth[m], current_path[m] = MANUAL, path
        elif op in ("rename", "move"):
            cands = [m for m in media if m in current_path and truth.get(m) not in (MISSING, REMOVED)]
            if not cands:
                continue
            m = rng.choice(cands)
            new = f"/tv/{next(paths)}.mkv"
            cur = w.instances[m.instance_id]["library"][m].current_file
            files_at.setdefault(new, []).append((truth.get(m), cur.size_bytes))
            if op == "rename":
                w.rename(m, current_path[m], new, t)
                if truth.get(m) in produced:
                    produced[truth[m]].add(new)
            else:  # root folder move: no history event, keeps dateAdded
                f = w.instances[m.instance_id]["library"][m].current_file
                w.set_file(m, new, f.date_added, file_id=f.file_id, size=f.size_bytes)
            current_path[m] = new
        elif op == "delete":
            m = rng.choice(media)
            if truth.get(m) in (None, REMOVED, MISSING):
                continue
            w.delete_event(m, t, "Manual")
            w.set_file(m, None, None)
            truth[m] = MISSING
            current_path.pop(m, None)
        elif op == "remove":
            m = rng.choice(media)
            w.remove_item(m)
            truth[m] = REMOVED
            current_path.pop(m, None)
        elif op == "rescan":  # a file appears without any import event
            m = rng.choice(media)
            if truth.get(m) == REMOVED:
                continue
            path = f"/tv/{next(paths)}.mkv"
            size = fsize()
            w.set_file(m, path, t - timedelta(days=rng.randint(30, 900)), size=size)
            files_at.setdefault(path, []).append((FOREIGN, size))
            truth[m], current_path[m] = FOREIGN, path

    phys: dict = {}
    tfiles: dict = {}
    linked: set = set()
    owns: dict = {}
    for dl in hashes:
        kw = {}
        if rng.random() < 0.1:
            kw["is_complete"] = False
        if rng.random() < 0.3:
            kw["seeding_time"] = timedelta(hours=rng.uniform(0, 500))
            kw["ratio"] = rng.choice([None, 0.0, 0.5, 1.0, 3.0])
        if rng.random() < 0.1:
            kw["category"] = "keep"
        name = f"rel-{dl[-6:]}"
        fnames = [f"{dl[-8:]}.e{i}.mkv" for i in range(rng.choice([1, 2, 3]))]
        sizes = [rng.randint(2**21, 2**33) for _ in fnames]
        tfiles[dl] = list(zip(fnames, sizes, strict=True))
        known = rng.random() > 0.15
        data = dict(
            name=name,
            files=tuple(f"{name}/{f}" for f in fnames),
            file_sizes=tuple(sizes) if known else None,
            size_bytes=sum(sizes),
        )
        client = rng.choice([1, 1, 2])
        other = 2 if client == 1 else 1
        w.torrent(dl, client=client, **data, **kw)
        phys[(client, dl)] = {(dl, i) for i in range(len(fnames))}
        r = rng.random()
        if r < 0.1:  # cross-seed in client 1, same path
            x = h(rng.getrandbits(64))
            w.torrent(x, client=1, category="xseed", **data)
            phys[(1, x)] = phys[(client, dl)]
        elif r < 0.25:  # F3: same data in the OTHER client under another mount point
            x = h(rng.getrandbits(64))
            xdata = dict(data, file_sizes=data["file_sizes"] if rng.random() < 0.7 else None)
            w.torrent(x, client=other, save_path="/data/torrents", category="xseed", **xdata)
            phys[(other, x)] = phys[(client, dl)]
        elif r < 0.35:  # F3: one episode cross-seeded as a single-file torrent in the other client
            x = h(rng.getrandbits(64))
            i = rng.randrange(len(fnames))
            w.torrent(x, client=other, save_path="/mnt/seed", name=fnames[i], files=None,
                      size_bytes=sizes[i], category="xseed")  # fmt: skip
            phys[(other, x)] = {(dl, i)}
        if links and rng.random() < 0.35:  # same-client link copy in another directory (round 5)
            x = h(rng.getrandbits(64))
            if rng.random() < 0.6:  # whole torrent linked; the link torrent may list no files
                xdata = dict(data) if rng.random() < 0.7 else dict(data, files=None, file_sizes=None)
                idx = range(len(fnames))
            else:  # one episode linked as a single-file torrent
                i = rng.randrange(len(fnames))
                xdata = dict(name=fnames[i], files=None, file_sizes=None, size_bytes=sizes[i])
                idx = range(i, i + 1)
            w.torrent(x, client=client, save_path=f"/links/{rng.choice(['t1', 't2'])}", category="xseed", **xdata)
            phys[(client, x)] = {(dl, i) for i in idx} if links == "symlink" else {(x, i) for i in idx}
            if links == "symlink":  # deleting a symlink copy's data removes its links, never the target
                owns[(client, x)] = {(x, "link", i) for i in idx}
            linked.add((client, dl))
    for _ in range(rng.randint(0, 3)):
        x = h(rng.getrandbits(64))
        w.torrent(x, category="manual-add", size_bytes=rng.randint(2**21, 2**33))
        phys[(1, x)] = {(x, 0)}

    # media servers: random path mapping, current files, stale/renamed history paths, name+size copies
    plex_listed: set = set()
    plex_unknowable: set = set()
    if rng.random() < 0.6:
        for sid in range(1, rng.choice([2, 3])):
            mapped = rng.random() < 0.5
            prefix = f"/srv{rng.randint(0, 9)}/media"
            maps = ((prefix, "/tv"), ("/unrelated", "/nowhere")) if mapped else ()
            w.server(sid, f"plex{sid}", mappings=maps)

            def to_server(p: str, mapped: bool = mapped, prefix: str = prefix) -> str:
                return prefix + p[len("/tv") :] if mapped else p

            entries = 0
            # Every path that ever held a file: the server shows the latest file there (rescanned), an older one
            # (stale), or a size it does not know. The listed file's true origin is recorded.
            for path, hist in files_at.items():
                if rng.random() > 0.6:
                    continue
                r = rng.random()
                origin, size = hist[-1] if r < 0.5 else rng.choice(hist)
                listed_size = None if rng.random() < 0.1 else size
                w.plex_file(to_server(path), listed_size, "item", sid=sid)
                entries += 1
                # Ground truth: the server is serving a file that came from torrent ``origin``. The engine can only
                # know it when the path is in that torrent's history or is the current file of an item it fed
                # (residual risk otherwise, see report): those torrents must never be superseded.
                if origin in imported_by and (
                    path in produced.get(origin, ()) or any(current_path.get(m) == path for m in imported_by[origin])
                ):
                    plex_listed.add(origin)
                elif origin in imported_by:
                    plex_unknowable.add(origin)
            for dl in hashes:
                if rng.random() < 0.08 and dl in tfiles:
                    fn, size = rng.choice(tfiles[dl])
                    off = rng.random() < 0.3  # same name, other size: must not count
                    w.plex_file(f"/elsewhere/{fn.upper()}", size + 1 if off else size, "copy", sid=sid)
                    entries += 1
                    known = any(t.file_sizes is not None for ts in w.torrents.values() for t in ts if t.hash == dl)
                    if not off and known:
                        plex_listed.add(dl)
            if not entries:
                w.plex_file("/tv/placeholder.mkv", 1, "placeholder", sid=sid)
    return Sim(w, truth, hashes, produced, phys, plex_listed, plex_unknowable, linked, owns)


def noisy(rng: random.Random):
    """Duplicate, shuffle and re-case history (overlapping pages, unordered APIs)."""

    def transform(events):
        out = list(events)
        out += rng.sample(out, k=len(out) // 3) if out else []
        out = [
            dataclasses.replace(e, download_id=e.download_id.upper()) if e.download_id and rng.random() < 0.3 else e
            for e in out
        ]
        rng.shuffle(out)
        return out

    return transform


def random_policy(rng: random.Random):
    def r(rid, default=False):
        return rule(
            rid,
            default=default,
            patterns=("example.org",) if not default else (),
            seed_hours=rng.choice([None, 0, 1, 100]),
            ratio=rng.choice([None, 0, 0.5, 2.0]),
            req=rng.choice(list(SeedRequirement)),
            grace_hours=rng.choice([0, 0, 1, 96]),
            action=rng.choice(list(RuleAction)),
            tag="old",
            priority=rng.randint(1, 100),
            enabled=default or rng.random() < 0.8,
        )

    excl = (Exclusion(ExclusionKind.LABEL, "keep"),) if rng.random() < 0.5 else ()
    return policy(
        *[r(i) for i in range(1, rng.randint(1, 3))],
        exclusions=excl,
        cross=rng.choice(list(CrossSeedPolicy)),
        max_actions=rng.choice([0, 1, 5, 10_000]),
        default=r(9999, default=True),
    )


def live_hashes(sim: Sim) -> set[str]:
    return {v for v in sim.truth.values() if v not in (MANUAL, MISSING, REMOVED, FOREIGN)}


SEEDS = range(300)


@pytest.mark.parametrize("noise", [False, True])
def test_current_torrents_never_superseded_or_acted_on(noise) -> None:
    """Includes P1 (SPEC 5.5): a torrent with any file listed by any media server (path via random mappings and
    rename chains, or name + size) is never superseded, ELIGIBLE, planned or acted on. And the F3 invariant:
    data is never deleted while another torrent in any client, under any mount path, uses one of its files."""
    superseded_total = acted_total = plex_saved = in_place_superseded = residual = 0
    for seed in SEEDS:
        rng = Random(seed * 7 + noise)
        sim = simulate(seed)
        snap = sim.world.snapshot(events_transform=noisy(rng) if noise else None)
        now = T0 + timedelta(days=rng.choice([1, 30, 3000]))
        live = live_hashes(sim) | sim.plex_listed
        assessments = detect(snap, now)
        if snap.media_servers:
            without = {a.key[1] for a in detect(dataclasses.replace(snap, media_servers=()), now) if a.superseded}
            plex_saved += len(without & sim.plex_listed)
        for a in assessments:
            if a.key[1] in live:
                assert not a.superseded, f"seed {seed}: live torrent {a.key} superseded: {a.reasons}"
        superseded = {a.key for a in assessments if a.superseded}
        residual += len({k[1] for k in superseded} & (sim.plex_unknowable - sim.plex_listed))
        for ms in snap.media_servers:  # R12 non-vacuity: listed at an own path, superseded only via the rule
            listed = {apply_path_mappings(f.path, ms.path_mappings) for f in ms.files}
            in_place_superseded += sum(1 for k in superseded if listed & sim.produced.get(k[1], set()))
        superseded_total += len(superseded)

        pol = random_policy(rng)
        decisions = evaluate(assessments, snap, pol, now)
        assert {d.assessment.key for d in decisions} == superseded
        assert not {d.assessment.key[1] for d in decisions if d.status is DecisionStatus.ELIGIBLE} & live
        p = plan(decisions, mode=Mode.AUTO, approved=(), max_actions=pol.max_actions_per_run)
        assert len(p.actions) <= max(pol.max_actions_per_run, 0)
        assert not ({a.key[1] for a in p.actions} & live)

        adapters = {
            cs.client_id: FakeDownloadClient(
                DownloadClientConfig(cs.client_id, "c", ClientKind.DELUGE, "http://127.0.0.1:1"), torrents=cs.torrents
            )
            for cs in snap.clients
        }
        execute(p, adapters, dry_run=True, clock=lambda now=now: now)
        assert all(not c.calls for c in adapters.values())
        execute(p, adapters, dry_run=False, clock=lambda now=now: now)
        touched = {(cid, call[1]) for cid, c in adapters.items() for call in c.calls}
        acted_total += len(touched)
        assert not ({k[1] for k in touched} & live)
        assert touched <= superseded
        # data is deleted only when no other torrent in any client shares a physical file (any mount path)
        _assert_no_shared_data_deleted(sim, adapters)
    # the generator is not vacuous: it produces plenty of superseded torrents and real actions
    print(
        f"superseded={superseded_total} acted={acted_total} plex_saved={plex_saved} "
        f"in_place={in_place_superseded} residual={residual}"
    )
    assert superseded_total > 100 and acted_total > 30 and plex_saved > 20 and in_place_superseded > 10, (
        superseded_total,
        acted_total,
        plex_saved,
        in_place_superseded,
    )


def _assert_no_shared_data_deleted(sim: Sim, adapters) -> None:
    """A torrent whose data was deleted shares no physical file with any other torrent in any client (F3)."""
    for cid, c in adapters.items():
        for name, hh, kw in c.calls:
            if name == "remove" and kw["delete_data"]:
                mine = sim.phys[(cid, hh)]
                for key, files in sim.phys.items():
                    assert key == (cid, hh) or not (mine & files), f"deleted data shared with {key}"


def _run_deleting(sim: Sim, snap, pol, now):
    p = plan(evaluate(detect(snap, now), snap, pol, now), mode=Mode.AUTO, approved=(), max_actions=10**6)
    adapters = {
        cs.client_id: FakeDownloadClient(
            DownloadClientConfig(cs.client_id, "c", ClientKind.DELUGE, "http://127.0.0.1:1"), torrents=cs.torrents
        )
        for cs in snap.clients
    }
    execute(p, adapters, dry_run=False, clock=lambda: now)
    return adapters, {(cid, hh) for cid, c in adapters.items() for n, hh, kw in c.calls if kw.get("delete_data")}


def test_link_copies_never_lose_data() -> None:
    """Round 5 (SPEC 6.4 extension): physical-file model with same-client link copies. Under the protective default
    a file a symlink copy depends on is never deleted; with 'hardlinks or copies' declared (and true), deleting the
    original is harmless and does happen. Declaring hardlinks in a symlink world does break data: the protection
    is load-bearing, not vacuous."""
    kept_by_default = deleted_with_hardlinks = broken_if_misdeclared = 0
    for seed in range(200):
        rng = Random(seed)
        now = T0 + timedelta(days=rng.choice([30, 3000]))
        pol = random_policy(rng)
        sym = simulate(seed, links="symlink")
        snap = sym.world.snapshot()
        adapters, deleted = _run_deleting(sym, snap, pol, now)
        _assert_no_shared_data_deleted(sym, adapters)  # default: nothing a symlink copy uses is deleted
        _, wrong = _run_deleting(sym, snap, hardlinks(pol), now)
        broken_if_misdeclared += len(wrong & sym.linked)
        kept_by_default += len((wrong - deleted) & sym.linked)

        hard = simulate(seed, links="hardlink")
        snap = hard.world.snapshot()
        adapters, deleted = _run_deleting(hard, snap, hardlinks(pol), now)
        _assert_no_shared_data_deleted(hard, adapters)  # hardlink copies have their own physical files
        deleted_with_hardlinks += len(deleted & hard.linked)
    print(f"kept_by_default={kept_by_default} deleted_with_hardlinks={deleted_with_hardlinks} "
          f"broken_if_misdeclared={broken_if_misdeclared}")  # fmt: skip
    assert kept_by_default > 10 and deleted_with_hardlinks > 10 and broken_if_misdeclared > 10


@pytest.mark.parametrize("seed", range(40))
def test_permissive_policy_still_safe(seed) -> None:
    """No thresholds, no grace, unlimited cap, delete data: only detection protects. Still never live."""
    sim = simulate(seed + 1000, n_media=12, n_ops=80)
    snap = sim.world.snapshot()
    now = T0 + timedelta(days=5000)
    pol = policy(max_actions=10**6)
    p = plan(evaluate(detect(snap, now), snap, pol, now), mode=Mode.AUTO, approved=(), max_actions=10**6)
    assert not ({a.key[1] for a in p.actions} & live_hashes(sim))


def test_noise_does_not_change_results() -> None:
    for seed in range(100):
        sim = simulate(seed)
        now = T0 + timedelta(days=30)
        clean = detect(sim.world.snapshot(), now)
        dirty = detect(sim.world.snapshot(events_transform=noisy(Random(seed))), now)
        assert [(a.key, a.superseded, a.superseded_at, [r.code for r in a.reasons]) for a in clean] == [
            (a.key, a.superseded, a.superseded_at, [r.code for r in a.reasons]) for a in dirty
        ], seed


# ---------------------------------------------------------------------------------------- clocks


def simple() -> World:
    w = World()
    m = w.ep(1)
    w.grab(h(1), m, at(0))
    w.imp(h(1), m, at(1), "/tv/a.mkv")
    w.grab(h(2), m, at(2))
    w.imp(h(2), m, at(3), "/tv/b.mkv")
    w.torrent(h(1))
    return w


def test_detect_rejects_naive_now() -> None:
    with pytest.raises(ValueError):
        detect(simple().snapshot(), at(10).replace(tzinfo=None))


def test_naive_event_times_are_treated_as_utc() -> None:
    def strip(events):
        return [dataclasses.replace(e, occurred_at=e.occurred_at.replace(tzinfo=None)) for e in events]

    a = detect(simple().snapshot(events_transform=strip), at(10))[0]
    assert a.superseded and a.superseded_at == at(3) and a.superseded_at.tzinfo is UTC


def test_mixed_offsets_compare_as_instants() -> None:
    plus14, minus12 = timezone(timedelta(hours=14)), timezone(timedelta(hours=-12))

    def shift(events):
        return [dataclasses.replace(e, occurred_at=e.occurred_at.astimezone(plus14 if i % 2 else minus12))
                for i, e in enumerate(events)]  # fmt: skip

    a = detect(simple().snapshot(events_transform=shift), at(10).astimezone(plus14))[0]
    assert a.superseded and a.superseded_at == at(3)


def test_same_second_imports_ordered_by_event_id() -> None:
    w = World()
    m = w.ep(1)
    w.grab(h(1), m, at(0))
    w.grab(h(2), m, at(0))
    w.imp(h(1), m, at(1), "/tv/same.mkv")
    w.imp(h(2), m, at(1), "/tv/same.mkv")  # same timestamp, later id: B wrote the file last
    w.torrent(h(1))
    w.torrent(h(2))
    res = {a.key[1]: a for a in detect(w.snapshot(events_transform=lambda ev: ev[::-1]), at(10))}
    assert res[h(1)].superseded and not res[h(2)].superseded


def test_dst_and_leap_irrelevant_grace_is_absolute() -> None:
    # 96 h grace across a (local) DST change is still exactly 96 h of UTC time
    from arrjanitor.contracts.models import DecisionStatus

    w = simple()
    snap = w.snapshot()
    pol = policy(default=rule(9999, default=True, grace_hours=96))
    end = at(3) + timedelta(hours=96)
    for now, status in ((end - timedelta(seconds=1), DecisionStatus.WAITING), (end, DecisionStatus.ELIGIBLE)):
        d = evaluate(detect(snap, now), snap, pol, now)[0]
        assert d.status is status


# ------------------------------------------------------------------------------------------ scale


def big_world(pairs: int = 2500, eps: int = 20) -> World:
    w = World()
    for p in range(pairs):
        old, new = h(2 * p + 1), h(2 * p + 2)
        media = [w.ep(p * eps + e) for e in range(eps)]
        base = at(p * 0.01)
        for m in media:
            w.grab(old, m, base)
            w.imp(old, m, base + timedelta(minutes=5), f"/tv/{p}/{m.media_id}.720p.mkv")
        for m in media:
            w.grab(new, m, base + timedelta(days=1))
            w.imp(new, m, base + timedelta(days=1, minutes=5), f"/tv/{p}/{m.media_id}.1080p.mkv")
        files = tuple(f"S{p}/{e}.mkv" for e in range(eps))
        w.torrent(old, name=f"S{p}.720p", files=files)
        w.torrent(new, name=f"S{p}.1080p", files=files)
    return w


def test_scale_5000_torrents_200k_events() -> None:
    w = big_world()
    snap = w.snapshot()
    assert sum(len(s.events) for s in snap.arr) == 200_000
    assert sum(len(c.torrents) for c in snap.clients) == 5_000
    now = at(10_000)
    t0 = time.perf_counter()
    assessments = detect(snap, now)
    t1 = time.perf_counter()
    decisions = evaluate(assessments, snap, policy(), now)
    t2 = time.perf_counter()
    p = plan(decisions, mode=Mode.AUTO, approved=(), max_actions=10_000)
    t3 = time.perf_counter()
    assert sum(a.superseded for a in assessments) == 2_500
    assert len(p.actions) == 2_500 and all(int(a.key[1], 16) % 2 == 1 for a in p.actions)
    # measured ~3.2 s on the dev VM (detect ~2.0, evaluate ~1.1: every candidate here has 4,998 possible linked
    # copies, since all torrents list files "0.mkv".."19.mkv" with unknown sizes). 12 s catches a 3x regression;
    # round 5 shipped a quadratic match that took evaluate to ~30 s.
    timing = f"detect {t1 - t0:.2f}s evaluate {t2 - t1:.2f}s plan {t3 - t2:.2f}s"
    print(timing)
    assert len(decisions[0].possible_linked_copies) == 4_998  # pathological all-match world: output-bound, not O(n^2)
    assert t3 - t0 < 12, timing
    # the same world with cross-seed cleanup on: one data component of 5,000 torrents, none removable as a whole
    on = with_cross_seeds(snap)
    t4 = time.perf_counter()
    d_on = evaluate(detect(on, now), on, cleaning(policy()), now)
    t5 = time.perf_counter()
    print(f"setting on: {t5 - t4:.2f}s")
    assert all(not d.delete_data for d in d_on) and t5 - t4 < 12, f"setting on {t5 - t4:.2f}s"


def linked_world(groups: int = 1000, eps: int = 5) -> World:
    """5,000 torrents in name/size groups: per group a superseded original (client 1), a whole-torrent link copy and
    a single-episode link copy in /links (client 1), its replacement, and in even groups a copy in client 2.
    Known sizes; every torrent also lists RARBG.txt (tiny, ignored) and sample.mkv (> 1 MiB, size varies per group:
    one huge name bucket that must be looked up by (name, size), not scanned)."""
    w = World()
    for g in range(groups):
        old, new, full, single, other = (h(f"{g:08x}{k}".rjust(40, "f")) for k in "abcde")
        media = [w.ep(g * eps + e) for e in range(eps)]
        base = at(g * 0.01)
        for m in media:
            w.grab(old, m, base)
            w.imp(old, m, base + timedelta(minutes=5), f"/tv/{g}/{m.media_id}.720p.mkv")
            w.grab(new, m, base + timedelta(days=1))
            w.imp(new, m, base + timedelta(days=1, minutes=5), f"/tv/{g}/{m.media_id}.1080p.mkv")
        name = f"Show{g}.S01.720p"
        names = [f"Show{g}.S01E{e:02}.720p.mkv" for e in range(eps)]
        sizes = [(1 << 30) + g * 1000 + e for e in range(eps)]
        files = (*(f"{name}/{n}" for n in names), f"{name}/RARBG.txt", f"{name}/sample.mkv")
        fsizes = (*sizes, 30, (50 << 20) + g)
        data = dict(name=name, files=files, file_sizes=fsizes, size_bytes=sum(fsizes))
        w.torrent(old, **data)
        w.torrent(full, save_path="/links/t1", category="xseed", **data)
        w.torrent(single, save_path="/links/t2", category="xseed", name=names[0], size_bytes=sizes[0])
        nname = f"Show{g}.S01.1080p"
        w.torrent(new, name=nname, files=tuple(f"{nname}/{n.replace('720p', '1080p')}" for n in names),
                  file_sizes=tuple(s + 7 for s in sizes), size_bytes=sum(sizes) + 7 * eps)  # fmt: skip
        if g % 2 == 0:
            w.torrent(other, client=2, save_path="/data", category="xseed", **data)
        else:
            w.torrent(other, client=2, name=f"Unrelated{g}", size_bytes=(2 << 30) + g)
    return w


def test_scale_5000_torrents_in_linked_copy_groups() -> None:
    w = linked_world()
    snap = w.snapshot()
    assert sum(len(c.torrents) for c in snap.clients) == 5_000
    now = at(10_000)
    t0 = time.perf_counter()
    assessments = detect(snap, now)
    t1 = time.perf_counter()
    default = evaluate(assessments, snap, policy(), now)
    t2 = time.perf_counter()
    declared = evaluate(assessments, snap, hardlinks(policy()), now)
    t3 = time.perf_counter()
    timing = f"detect {t1 - t0:.2f}s evaluate {t2 - t1:.2f}s evaluate(hardlinks) {t3 - t2:.2f}s"
    print(timing)
    assert len(default) == 1_000
    for d in default:
        assert len(d.possible_linked_copies) == 2 and not d.delete_data and not d.reclaimable_uncertain
    deleted = [d for d in declared if d.delete_data]
    assert len(deleted) == 500 and all(
        d.reclaimable_uncertain and not d.shares_data_with_other_clients for d in deleted
    )
    assert all(len(d.shares_data_with_other_clients) == 1 for d in declared if not d.delete_data)
    assert t3 - t0 < 12, timing


def owner_world(grabbed_pairs: int = 700, current: int = 35, eps: int = 10) -> World:
    """Owner-scale shape: 3,633 torrents, 2,198 of them not grabbed by any arr (cross-seeds in link folders and in a
    second client, plus manual adds). 1,435 grabbed: 700 superseded/replacement pairs and 35 current singles."""
    w = World()
    n = 0
    grabbed: list[tuple[str, str, tuple[str, ...], tuple[int, ...], int]] = []
    for p in range(grabbed_pairs + current):
        old, new = h(f"{p:08x}a".rjust(40, "e")), h(f"{p:08x}b".rjust(40, "e"))
        media = [w.ep(p * eps + e) for e in range(eps)]
        base = at(p * 0.01)
        for m in media:
            w.grab(old, m, base)
            w.imp(old, m, base + timedelta(minutes=5), f"/tv/{p}/{m.media_id}.a.mkv", size=(1 << 30) + m.media_id)
        name = f"Show{p}.S01.720p"
        files = tuple(f"{name}/Show{p}.S01E{e:02}.720p.mkv" for e in range(eps)) + (f"{name}/RARBG.txt",)
        sizes = tuple((1 << 30) + p * eps + e for e in range(eps)) + (30,)
        w.torrent(old, name=name, files=files, file_sizes=sizes, size_bytes=sum(sizes))
        n += 1
        grabbed.append((old, name, files, sizes, p))
        if p < grabbed_pairs:
            for m in media:
                w.grab(new, m, base + timedelta(days=1))
                w.imp(
                    new,
                    m,
                    base + timedelta(days=1, minutes=5),
                    f"/tv/{p}/{m.media_id}.b.mkv",
                    size=(2 << 30) + m.media_id,
                )
            nname = f"Show{p}.S01.1080p"
            nfiles = tuple(f"{nname}/Show{p}.S01E{e:02}.1080p.mkv" for e in range(eps))
            nsizes = tuple((2 << 30) + p * eps + e for e in range(eps))
            w.torrent(new, name=nname, files=nfiles, file_sizes=nsizes, size_bytes=sum(nsizes))
            n += 1
    not_grabbed = 0
    for i in range(2_198):
        old, name, files, sizes, p = grabbed[i % len(grabbed)]
        x = h(f"{i:08x}c".rjust(40, "d"))
        if i < 1_400:  # link-folder cross-seed in the same client
            w.torrent(x, name=name, save_path=f"/links/t{i % 7}", files=files, file_sizes=sizes, size_bytes=sum(sizes),
                      trackers=(f"https://t{i % 7}.example.net",))  # fmt: skip
        elif i < 1_900:  # cross-seed in a second client
            w.torrent(x, client=2, name=name, save_path="/data/torrents", files=files, file_sizes=sizes,
                      size_bytes=sum(sizes), trackers=(f"https://t{i % 5}.example.org",))  # fmt: skip
        else:  # manual add, unrelated
            w.torrent(x, name=f"Manual.{i}", files=(f"Manual.{i}/m.mkv",), file_sizes=((3 << 30) + i,),
                      size_bytes=(3 << 30) + i)  # fmt: skip
        not_grabbed += 1
    assert n + not_grabbed == 3_633 and not_grabbed == 2_198
    return w


def _pipeline(eng, snap, pol, now) -> tuple[float, float, float, list, list]:
    t0 = time.perf_counter()
    a = eng.detect(snap, now)
    t1 = time.perf_counter()
    d = eng.evaluate(a, snap, pol, now)
    t2 = time.perf_counter()
    eng.plan(d, mode=Mode.AUTO, approved=(), max_actions=10_000)
    t3 = time.perf_counter()
    return t1 - t0, t2 - t1, t3 - t2, a, d


def test_scale_owner_shape_cross_seeds() -> None:
    """3,633 torrents (2,198 not grabbed): setting off costs the same as rc.1; setting on stays within budget and
    proves the cross-seeds of the 700 superseded torrents."""
    from . import _rc1_engine as rc1

    snap = owner_world().snapshot()
    now = at(10_000)
    pol = policy(max_actions=10_000)
    best: dict[str, float] = {}
    out = {}
    cases = (
        ("rc1", rc1, snap, pol),
        ("off", engine, snap, pol),
        ("on", engine, with_cross_seeds(snap), cleaning(pol)),
        ("on+unread", engine, with_cross_seeds(_mirrored_unread(snap)), cleaning(pol)),
    )
    # Take turns and keep the fastest run of each, so that a busy machine slows both engines or gets another chance;
    # only an engine that is slower every time fails.
    for turn in range(10):
        for label, eng, s, p in cases if turn < 3 else cases[:2]:
            r = _pipeline(eng, s, p, now)
            best[label] = min(best.get(label, 1e9), sum(r[:3]))
            out.setdefault(label, r)
        if turn >= 2 and best["off"] < best["rc1"] * 1.5 + 0.2:
            break
    timing = " ".join(f"{k} {v:.2f}s" for k, v in best.items())
    print(timing)
    a_on = out["on"][3]
    proven = [x for x in a_on if x.superseded and x.cross_seed_parents]
    assert len(proven) == 1_900 * 700 // 735 or len(proven) > 1_700, len(proven)
    assert out["off"][3] == out["rc1"][3]
    assert best["off"] < best["rc1"] * 1.5 + 0.2, timing
    assert best["on"] < 12, timing
    assert best["on+unread"] < 12, timing
    assert not any(d.delete_data for d in out["on+unread"][4])  # every torrent has a copy in the unread client


def _mirrored_unread(snap):
    """6.4b worst case: a disabled spare client that last held a copy of every torrent (other mount, other hash)."""
    ts = tuple(
        dataclasses.replace(t, client_id=9, hash=h(f"u{i}"), save_path="/spare", content_path=f"/spare/{t.name}",
                            trackers=())
        for i, t in enumerate(t for cs in snap.clients for t in cs.torrents)
    )  # fmt: skip
    return dataclasses.replace(snap, unread_clients=(UnreadClient(9, "spare", "disabled", at(9_000), ts),))
