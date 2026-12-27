"""SPEC 4.4: the engine is monotonic in file lists. The runner's two-phase fetch relies on this:
adding file lists may only add protection. With more torrents carrying files:
- superseded set can only shrink;
- the set of torrents planned with data deletion can only shrink (and nothing protected becomes deletable)."""

from __future__ import annotations

import dataclasses
import random
from datetime import timedelta

import pytest

from arrjanitor.contracts.models import (
    ClientSnapshot,
    DecisionStatus,
    MediaServerFile,
    MediaServerKind,
    MediaServerSnapshot,
    Mode,
)
from arrjanitor.engine import detect, evaluate, plan

from ._world import T0, at, h
from .test_adversarial import Random, random_policy, simulate

N_WORLDS = 250


def _perturb(snap, rng: random.Random):
    """Make the file-less fallback (content name, total size) differ from the real file list for some torrents,
    and point media-server entries and other-client copies at the fallback, so it actually matters."""
    clients = []
    extra_plex: list[MediaServerFile] = []
    for cs in snap.clients:
        ts = []
        for t in cs.torrents:
            if t.files and rng.random() < 0.3:
                fallback = f"{t.name}.fallback.mkv"
                t = dataclasses.replace(t, content_path=f"{t.save_path}/{fallback}")  # renamed in the client
                if rng.random() < 0.5:
                    extra_plex.append(MediaServerFile(f"/plex/x/{fallback}", t.size_bytes, f"k{t.hash}", "fb", "L"))
            ts.append(t)
        clients.append(dataclasses.replace(cs, torrents=tuple(ts)))
    # other-client copies named after another torrent's fallback name (no files fetched for the copy)
    if len(clients) > 1:
        donors = [t for t in clients[0].torrents if t.files]
        copies = []
        for t in rng.sample(donors, k=min(len(donors), 2)):
            name = t.content_path.rsplit("/", 1)[-1]
            copies.append(dataclasses.replace(t, client_id=clients[1].client_id, hash=h(rng.getrandbits(64)),
                                              name=name, save_path="/other", content_path=f"/other/{name}",
                                              files=None, file_sizes=None, category="xseed"))  # fmt: skip
        clients[1] = dataclasses.replace(clients[1], torrents=clients[1].torrents + tuple(copies))
    servers = list(snap.media_servers)
    if extra_plex:
        servers.append(MediaServerSnapshot(99, MediaServerKind.PLEX, "extra", at(1000), (), tuple(extra_plex)))
    return dataclasses.replace(snap, clients=tuple(clients), media_servers=tuple(servers))


def _with_files(snap, keep: set) -> object:
    """Keep file lists only for torrent keys in ``keep``."""
    clients = []
    for cs in snap.clients:
        ts = tuple(
            t if (cs.client_id, t.hash) in keep else dataclasses.replace(t, files=None, file_sizes=None)
            for t in cs.torrents
        )
        clients.append(ClientSnapshot(cs.client_id, cs.kind, cs.name, cs.fetched_at, ts))
    return dataclasses.replace(snap, clients=tuple(clients))


def _outcome(snap, pol, now):
    assessments = detect(snap, now)
    decisions = evaluate(assessments, snap, pol, now)
    p = plan(decisions, mode=Mode.AUTO, approved=(), max_actions=10**6)
    return (
        {a.key for a in assessments if a.superseded},
        {d.assessment.key for d in decisions if d.delete_data},
        {d.assessment.key for d in decisions if d.status is DecisionStatus.ELIGIBLE},
        {a.key for a in p.actions if a.delete_data},
    )


@pytest.mark.parametrize("perturb", [False, True])
def test_monotonic_in_file_lists(perturb) -> None:
    shrank = 0
    for seed in range(N_WORLDS):
        rng = Random(seed + 77 * perturb)
        snap = simulate(seed + 5000).world.snapshot()
        if perturb:
            snap = _perturb(snap, rng)
        now = T0 + timedelta(days=3000)
        pol = random_policy(rng)
        keys = sorted({(cs.client_id, t.hash) for cs in snap.clients for t in cs.torrents if t.files})
        # nested subsets: none <= some <= more <= all
        rng.shuffle(keys)
        cuts = sorted({0, rng.randint(0, len(keys)), rng.randint(0, len(keys)), len(keys)})
        prev = None
        for cut in cuts:
            cur = _outcome(_with_files(snap, set(keys[:cut])), pol, now)
            if prev is not None:
                for name, before, after in zip(("superseded", "delete", "eligible", "planned-delete"), prev, cur,
                                               strict=True):  # fmt: skip
                    assert after <= before, f"seed {seed}: {name} grew with more file lists: {after - before}"
                shrank += len(prev[1] - cur[1]) + len(prev[0] - cur[0])
            prev = cur
    assert shrank > 0  # file lists do add protection somewhere (test is not vacuous)
