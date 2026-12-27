"""Two-phase file lists (SPEC 4.4) and persisted arr history state (SPEC 4.5)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig
from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError

from .conftest import Harness, setup_admin
from .fakes import FakeWorld, ScriptedEngine, torrent

A, B, X = "aa" * 20, "bb" * 20, "cc" * 20


def files(t: c.TorrentInfo, n: int = 2) -> c.TorrentInfo:
    return dataclasses.replace(
        t, files=tuple(f"{t.name}/f{i}.mkv" for i in range(n)), file_sizes=tuple(100 + i for i in range(n))
    )


def seen_files(h: Harness) -> dict[str, tuple | None]:
    snap = h.engine.snapshots[-1]
    return {t.hash: t.files for cs in snap.clients for t in cs.torrents}


@pytest.fixture
def lazy(env: EnvConfig) -> Iterator[Harness]:
    world, engine = FakeWorld(lazy_files=True), ScriptedEngine()
    app = create_app(env, integrations=world.integrations(), engine_impl=engine)
    with TestClient(app, base_url="http://127.0.0.1") as cl:
        yield Harness(cl, world, engine, {"X-CSRF-Token": setup_admin(cl)["csrf_token"]})


def test_single_client_indexes_every_torrent_superseded_first_and_caches(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(B, client_id=cid)), files(torrent(A, client_id=cid))]
    lazy.engine.decisions = {B: c.DecisionStatus.WAITING}
    assert lazy.scan()["status"] == "succeeded"
    fc = lazy.world.clients[cid]
    assert fc.fetch_calls == [(B, A)]  # hole 1: current torrents are indexed too; candidates first
    assert all(v is not None for v in seen_files(lazy).values())

    lazy.scan()
    assert fc.fetch_calls == [(B, A)]  # served from the cache

    fc.torrents[B] = files(dataclasses.replace(fc.torrents[B], size_bytes=999), n=3)  # changed torrent: refetch
    lazy.scan()
    assert fc.fetch_calls[-1] == (B,) and len(seen_files(lazy)[B]) == 3
    # hole 3: content_path / save_path are part of the cache key
    fc.torrents[A] = dataclasses.replace(fc.torrents[A], content_path="/data/renamed")
    lazy.scan()
    assert fc.fetch_calls[-1] == (A,)
    progress = lazy.client.get(f"/api/v1/download-clients/{cid}").json()
    assert (progress["file_lists_indexed"], progress["file_lists_total"]) == (2, 2)


def test_multi_client_fetches_every_uncached_torrent_once(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    r = lazy.post(
        "/api/v1/download-clients",
        {"name": "qbit", "kind": "qbittorrent", "url": "http://127.0.0.1:18080", "password": "qbit-secret"},
    )
    cid2 = r.json()["id"]
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid)), files(torrent(B, client_id=cid))]
    lazy.world.torrents[cid2] = [files(torrent(X, client_id=cid2))]
    lazy.engine.decisions = {A: c.DecisionStatus.WAITING}
    lazy.scan()
    assert lazy.world.clients[cid].fetch_calls == [(A, B)]
    assert lazy.world.clients[cid2].fetch_calls == [(X,)]
    lazy.scan()
    assert lazy.world.clients[cid].fetch_calls == [(A, B)] and lazy.world.clients[cid2].fetch_calls == [(X,)]


def test_indexing_budget_blocks_data_deletion_until_complete(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(h, client_id=cid)) for h in (A, B, X)]
    lazy.engine.decisions = {B: c.DecisionStatus.ELIGIBLE}
    lazy.patch("/api/v1/settings", {"file_fetch_batch_size": 1, "file_fetch_max_batches": 2, "file_fetch_pause_ms": 40})
    slept: list[float] = []
    lazy.client.app.state.runs.sleep = slept.append
    lazy.set_mode("auto")

    run = lazy.scan()
    fc = lazy.world.clients[cid]
    assert run["status"] == "succeeded" and fc.calls == []  # nothing deleted while indexing
    assert fc.fetch_calls == [(B,), (A,)] and slept == [0.04]  # sequential batches, pause between, budget 2
    cand = lazy.candidates()[0]
    assert cand["hash"] == B and cand["status"] == "eligible"
    reason = next(r for r in cand["reasons"] if r["code"] == "file_lists_incomplete")
    assert "2 of 3" in reason["message"]
    dash = lazy.client.get("/api/v1/dashboard").json()
    assert dash["file_indexing"] == [{"client_id": cid, "client_name": "deluge", "indexed": 2, "total": 3}]

    run = lazy.scan()  # remaining torrent indexed -> complete -> fresh lists for the candidate -> act
    assert fc.fetch_calls[2:] == [(X,), (B,)]
    assert fc.calls == [("remove", B, {"delete_data": True})]
    assert lazy.client.get("/api/v1/dashboard").json()["file_indexing"] == []


def test_incomplete_client_does_not_block_non_deleting_actions(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(h, client_id=cid)) for h in (A, B)]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.engine.action = c.RuleAction.PAUSE
    lazy.patch("/api/v1/settings", {"file_fetch_batch_size": 1, "file_fetch_max_batches": 1})
    lazy.set_mode("auto")
    lazy.scan()
    assert lazy.world.clients[cid].calls == [("pause", A, {})]


def test_missing_hash_in_answer_is_a_failed_fetch(lazy: Harness) -> None:
    """Hole 2: an answer without a requested torrent the client still lists fails the client (partial)."""
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid)), files(torrent(B, client_id=cid))]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.set_mode("auto")
    lazy.scan(dry_run=True)  # creates the fake client (and indexes both)
    fc = lazy.world.clients[cid]
    fc.torrents[B] = files(dataclasses.replace(fc.torrents[B], size_bytes=5))  # needs a refetch
    fc.fetch_omit = {B}
    run = lazy.scan()
    assert run["status"] == "partial" and fc.calls == []
    assert "still lists" in lazy.client.get(f"/api/v1/download-clients/{cid}").json()["last_error"]


def test_missing_hash_of_a_torrent_gone_since_listing_is_fine(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid)), files(torrent(B, client_id=cid))]
    lazy.engine.decisions = {A: c.DecisionStatus.WAITING}
    lazy.scan(dry_run=True)
    fc = lazy.world.clients[cid]
    fc.torrents[B] = files(dataclasses.replace(fc.torrents[B], size_bytes=5))
    fc.fetch_omit = {B}
    real = fc.fetch_files

    def fetch_then_remove(hashes):  # noqa: ANN001, ANN202 - B is removed in the client right after listing
        out = real(hashes)
        fc.torrents.pop(B, None)
        return out

    fc.fetch_files = fetch_then_remove  # type: ignore[method-assign]
    assert lazy.scan()["status"] == "succeeded"
    assert B not in seen_files(lazy)


def test_fresh_file_lists_before_acting(lazy: Harness) -> None:
    """Hole 3: a cached list is never acted on; the planned torrent is refetched and re-decided."""
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid))]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.scan()  # report mode: indexes A, no action
    fc = lazy.world.clients[cid]
    assert fc.fetch_calls == [(A,)]
    # files renamed inside the torrent: name, size and paths unchanged, so the cache still looks valid
    fc.torrents[A] = dataclasses.replace(fc.torrents[A], files=("torrent-x/renamed.mkv",), file_sizes=(201,))
    lazy.set_mode("auto")
    lazy.scan()
    assert fc.fetch_calls == [(A,), (A,)]  # the refetch right before acting
    assert seen_files(lazy)[A] == ("torrent-x/renamed.mkv",)  # final decision used the fresh list
    assert fc.calls == [("remove", A, {"delete_data": True})]


def test_failed_fetch_before_acting_executes_nothing(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid))]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.scan()
    fc = lazy.world.clients[cid]
    fc.fetch_fail_with = ServiceUnreachableError("deluge timed out", service="deluge")
    lazy.set_mode("auto")
    run = lazy.scan()
    assert run["status"] == "partial" and fc.calls == []
    assert "before acting" in lazy.client.get(f"/api/v1/download-clients/{cid}").json()["last_error"]


def test_failed_file_fetch_makes_run_partial_and_executes_nothing(lazy: Harness) -> None:
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid))]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.set_mode("auto")
    lazy.scan(dry_run=True)  # creates the client
    with lazy.client.app.state.sessionmaker() as db:  # forget the cached list from the dry run
        from arrjanitor.db import models

        for row in db.query(models.Torrent):
            row.files_for_name = None
        db.commit()
    lazy.world.clients[cid].fetch_fail_with = ServiceUnreachableError("deluge timed out", service="deluge")
    run = lazy.scan()
    assert run["status"] == "partial"
    assert lazy.world.clients[cid].calls == []
    src = lazy.client.get(f"/api/v1/download-clients/{cid}").json()
    assert "file list fetch failed" in (src["last_error"] or "")


def test_adapter_without_fetch_files_still_works(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [files(torrent(A, client_id=cid))]
    h.engine.decisions = {A: c.DecisionStatus.WAITING}
    h.scan(dry_run=True)
    h.world.clients[cid].fetch_files = None  # type: ignore[assignment,method-assign] - pre-4.4 adapter
    assert h.scan()["status"] == "succeeded"


# ---------------------------------------------------------------------------------------- history state


class StoreSpy:
    """Factory wrapper that accepts ``history_store`` like the real factory and round-trips a blob."""

    def __init__(self, world: FakeWorld) -> None:
        self.world, self.loaded = world, []

    def make_arr_client(self, cfg: c.ArrInstanceConfig, *, history_store=None):  # noqa: ANN001, ANN201
        assert history_store is not None
        prev = history_store.load(cfg.id)
        self.loaded.append(prev)
        history_store.save(cfg.id, (prev or b"") + b"x")
        return self.world.make_arr(cfg)


def test_history_state_persists_across_restarts(env: EnvConfig) -> None:
    world = FakeWorld()
    spy = StoreSpy(world)
    for round_ in range(2):
        integ = dataclasses.replace(world.integrations(), make_arr_client=spy.make_arr_client)
        app = create_app(env, integrations=integ, engine_impl=ScriptedEngine())
        with TestClient(app, base_url="http://127.0.0.1") as cl:
            if round_ == 0:
                h = Harness(cl, world, ScriptedEngine(), {"X-CSRF-Token": setup_admin(cl)["csrf_token"]})
                h.add_sources()
            else:
                r = cl.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse 1"})
                h = Harness(cl, world, ScriptedEngine(), {"X-CSRF-Token": r.json()["csrf_token"]})
            assert h.scan()["status"] == "succeeded"
    assert spy.loaded == [None, b"x"]  # the second process started from the saved blob
    iid = 1
    with TestClient(create_app(env, integrations=world.integrations()), base_url="http://127.0.0.1") as cl:
        r = cl.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse 1"})
        csrf = {"X-CSRF-Token": r.json()["csrf_token"]}
        assert cl.delete(f"/api/v1/instances/{iid}", headers=csrf).status_code == 204
        from arrjanitor.db import models

        with cl.app.state.sessionmaker() as db:
            assert db.get(models.ArrHistoryState, iid) is None  # deleted with the instance


def test_incomplete_other_client_blocks_deletes_everywhere(lazy: Harness) -> None:
    """Several clients: unknown lists in one client may be cross-client sharers (F3) of any candidate."""
    _, cid = lazy.add_sources()
    cid2 = lazy.post(
        "/api/v1/download-clients",
        {"name": "qbit", "kind": "qbittorrent", "url": "http://127.0.0.1:18080", "password": "qbit-secret"},
    ).json()["id"]
    lazy.world.torrents[cid] = [files(torrent(A, client_id=cid))]
    lazy.world.torrents[cid2] = [files(torrent(h, client_id=cid2)) for h in (B, X)]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.patch("/api/v1/settings", {"file_fetch_batch_size": 1, "file_fetch_max_batches": 1})
    lazy.set_mode("auto")
    lazy.scan()
    assert lazy.world.clients[cid].calls == []  # client 1 is fully indexed, but qbit is not
    reason = next(r for r in lazy.candidates()[0]["reasons"] if r["code"] == "file_lists_incomplete")
    assert "qbit 1 of 2" in reason["message"]
    lazy.scan()
    assert lazy.world.clients[cid].calls == [("remove", A, {"delete_data": True})]


def test_ready_now_excludes_candidates_waiting_for_indexing(lazy: Harness) -> None:
    """In report mode too, eligible delete-data candidates of an indexing client are held back."""
    _, cid = lazy.add_sources()
    lazy.world.torrents[cid] = [files(torrent(h, client_id=cid, size=1000)) for h in (A, B)]
    lazy.engine.decisions = {A: c.DecisionStatus.ELIGIBLE}
    lazy.patch("/api/v1/settings", {"file_fetch_batch_size": 1, "file_fetch_max_batches": 1})
    run = lazy.scan()  # report mode (default)
    assert run["stats"]["waiting_for_indexing"] == 1
    cand = lazy.candidates()[0]
    assert [r["code"] for r in cand["reasons"]][-1] == "file_lists_incomplete"
    dash = lazy.client.get("/api/v1/dashboard").json()
    assert dash["ready_bytes"] == 0 and dash["ready_after_indexing_bytes"] == 1000
    lazy.scan()  # indexing completes
    dash = lazy.client.get("/api/v1/dashboard").json()
    assert dash["ready_bytes"] == 1000 and dash["ready_after_indexing_bytes"] == 0
    assert "file_lists_incomplete" not in [r["code"] for r in lazy.candidates()[0]["reasons"]]
