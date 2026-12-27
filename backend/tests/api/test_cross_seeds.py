"""SPEC 5.6 superseded cross-seeds: runner/API side (setting, snapshot input, link persistence, API fields).

Detection itself is the engine's (tests/engine); here a scripted engine reports the parents."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig
from arrjanitor.contracts import models as c
from arrjanitor.contracts.engine import CrossSeedParent

from .conftest import Harness, setup_admin
from .fakes import FakeWorld, ScriptedEngine, torrent

PARENT, CHILD, OTHER = "aa" * 20, "cc" * 20, "dd" * 20  # synthetic
T_SUP = datetime(2026, 11, 1, tzinfo=UTC)
FILES = {"files": ("Movie.2024.720p/movie.720p.mkv",), "file_sizes": (4_000_000,)}


def _parent(cid: int, *, present: bool = True, superseded: bool = True) -> CrossSeedParent:
    return CrossSeedParent(
        key=(cid, PARENT),
        name="Movie.2024.720p",
        present=present,
        superseded=superseded,
        superseded_at=T_SUP if superseded else None,
        headline=c.ReasonCode.SUPERSEDED if superseded else c.ReasonCode.STILL_CURRENT,
        files_matched=1,
    )


def _world(h: Harness) -> int:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [
        torrent(PARENT, client_id=cid, name="Movie.2024.720p", **FILES),
        torrent(CHILD, client_id=cid, name="Movie.2024.720p", save_path="/links", **FILES),
    ]
    h.engine.decisions = {PARENT: c.DecisionStatus.WAITING, CHILD: c.DecisionStatus.WAITING}
    h.engine.assess_extra = {CHILD: {"cross_seed_parents": (_parent(cid),)}}
    return cid


def _links(h: Harness) -> list[tuple]:
    from arrjanitor.db import models

    with h.client.app.state.sessionmaker() as db:
        return [
            (x.child_hash, x.parent_hash, tuple(x.parent_files), x.parent_superseded)
            for x in db.query(models.CrossSeedLink).order_by(models.CrossSeedLink.child_hash)
        ]


def test_off_by_default_snapshot_unchanged(h: Harness) -> None:
    _world(h)
    assert h.client.get("/api/v1/settings").json()["clean_cross_seeds"] is False
    h.scan()
    assert h.engine.snapshots[-1].cross_seeds is None
    assert h.engine.policies[-1].clean_cross_seeds is False
    assert _links(h) == []


def test_on_passes_input_stores_links_and_shows_parents(h: Harness) -> None:
    cid = _world(h)
    assert h.patch("/api/v1/settings", {"clean_cross_seeds": True}).json()["clean_cross_seeds"] is True
    h.scan()
    snap = h.engine.snapshots[-1]
    assert snap.cross_seeds == c.CrossSeedInput(file_lists_complete=True, absent_parents=())
    assert h.engine.policies[-1].clean_cross_seeds is True
    assert _links(h) == [(CHILD, PARENT, FILES["files"], True)]
    by_hash = {x["hash"]: x for x in h.candidates()}
    child = by_hash[CHILD]
    assert child["is_cross_seed"] is True and by_hash[PARENT]["is_cross_seed"] is False
    assert child["cross_seed_parents"] == [
        {
            "client_id": cid,
            "client_name": "deluge",
            "hash": PARENT,
            "name": "Movie.2024.720p",
            "present": True,
            "superseded": True,
        }
    ]
    assert [x["hash"] for x in h.candidates(cross_seed="true")] == [CHILD]
    assert [x["hash"] for x in h.candidates(cross_seed="false")] == [PARENT]
    rows = {x["hash"]: x for x in h.client.get("/api/v1/torrents").json()["items"]}
    assert rows[CHILD]["is_cross_seed"] is True and rows[CHILD]["cross_seed_parents"][0]["present"] is True


def test_absent_parent_is_passed_with_its_children_and_survives_restart(env: EnvConfig) -> None:
    world, engine = FakeWorld(), ScriptedEngine()
    with TestClient(
        create_app(env, integrations=world.integrations(), engine_impl=engine), base_url="http://127.0.0.1"
    ) as cl:
        s = setup_admin(cl)
        h = Harness(cl, world, engine, {"X-CSRF-Token": s["csrf_token"]})
        cid = _world(h)
        h.patch("/api/v1/settings", {"clean_cross_seeds": True})
        h.scan()
        del world.clients[cid].torrents[PARENT]  # removed (by hand or by us)
        engine.decisions = {CHILD: c.DecisionStatus.WAITING}
        engine.assess_extra = {CHILD: {"cross_seed_parents": (_parent(cid, present=False),)}}
        h.scan()
        (absent,) = engine.snapshots[-1].cross_seeds.absent_parents
        assert (absent.client_id, absent.hash, absent.children) == (cid, PARENT, ((cid, CHILD),))
        assert absent.files == FILES["files"] and absent.file_sizes == FILES["file_sizes"]
        assert absent.superseded is True and absent.superseded_at == T_SUP
        child = {x["hash"]: x for x in h.candidates()}[CHILD]
        assert child["cross_seed_parents"][0]["present"] is False
    engine2 = ScriptedEngine()
    engine2.decisions = {CHILD: c.DecisionStatus.WAITING}
    with TestClient(
        create_app(env, integrations=world.integrations(), engine_impl=engine2), base_url="http://127.0.0.1"
    ) as cl:
        s = cl.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse 1"}).json()
        h2 = Harness(cl, world, engine2, {"X-CSRF-Token": s["csrf_token"]})
        h2.scan()
        assert [p.hash for p in engine2.snapshots[-1].cross_seeds.absent_parents] == [PARENT]


def test_links_go_when_the_child_goes_and_new_torrents_get_no_absent_parent(h: Harness) -> None:
    cid = _world(h)
    h.patch("/api/v1/settings", {"clean_cross_seeds": True})
    h.scan()
    fc = h.world.clients[cid]  # parent and child gone, a new copy of the same files added
    fc.torrents.clear()
    fc.torrents[OTHER] = torrent(OTHER, client_id=cid, **FILES)
    h.engine.decisions, h.engine.assess_extra = {}, {}
    h.scan()
    assert _links(h) == []
    assert h.engine.snapshots[-1].cross_seeds.absent_parents == ()


def test_present_parent_that_no_longer_matches_is_unlinked(h: Harness) -> None:
    _world(h)
    h.patch("/api/v1/settings", {"clean_cross_seeds": True})
    h.scan()
    h.engine.assess_extra = {}
    h.scan()
    assert _links(h) == []


def test_indexing_incomplete_is_passed_to_the_engine(h: Harness) -> None:
    cid = _world(h)
    h.world.lazy_files = True
    h.world.torrents[cid] = [torrent(x, client_id=cid) for x in (PARENT, CHILD, OTHER)]
    h.patch("/api/v1/settings", {"clean_cross_seeds": True, "file_fetch_batch_size": 1, "file_fetch_max_batches": 1})
    h.scan()
    assert h.engine.snapshots[-1].cross_seeds.file_lists_complete is False


def test_partial_run_keeps_links_and_parents(h: Harness) -> None:
    from arrjanitor.contracts.errors import ServiceUnreachableError

    _world(h)
    h.patch("/api/v1/settings", {"clean_cross_seeds": True})
    h.scan()
    iid = h.client.get("/api/v1/instances").json()[0]["id"]
    h.world.arr_fail[iid] = ServiceUnreachableError("Sonarr unreachable")
    h.engine.assess_extra = {}
    assert h.scan()["status"] == "partial"
    assert _links(h) == [(CHILD, PARENT, FILES["files"], True)]
    rows = {x["hash"]: x for x in h.client.get("/api/v1/torrents").json()["items"]}
    assert rows[CHILD]["is_cross_seed"] is True  # last evaluated verdict kept (SPEC 6.6)
