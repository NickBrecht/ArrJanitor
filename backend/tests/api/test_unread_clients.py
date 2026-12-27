"""SPEC 6.4b runner input: torrents of download clients that are not read in a run (disabled, or removed within
RETIRED_TORRENT_DAYS) reach the engine as ``ScanSnapshot.unread_clients``, so their data use is still known.

The engine's keep-data rule is tested in tests/engine; here a scripted engine records the snapshot."""

from __future__ import annotations

from datetime import timedelta

from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError

from .conftest import Harness
from .fakes import torrent

ORIG, COPY, OTHER = "aa" * 20, "cc" * 20, "dd" * 20  # synthetic
FILES = {"files": ("Movie.2024/movie.mkv",), "file_sizes": (4_000_000,)}


def _two_clients(h: Harness) -> tuple[int, int]:
    _, cid = h.add_sources()
    r = h.post(
        "/api/v1/download-clients",
        {"name": "qbit", "kind": "qbittorrent", "url": "http://127.0.0.1:18080", "username": "u", "password": "p"},
    )
    assert r.status_code == 201, r.text
    cid2 = r.json()["id"]
    h.world.torrents[cid] = [torrent(ORIG, client_id=cid, name="Movie.2024", **FILES)]
    h.world.torrents[cid2] = [
        torrent(COPY, client_id=cid2, name="Movie.2024", save_path="/cross", **FILES),
        torrent(OTHER, client_id=cid2, name="Other", files=None, file_sizes=None),  # no file list known
    ]
    h.engine.decisions = {}
    h.scan()
    assert h.engine.snapshots[-1].unread_clients == ()  # every client read
    from arrjanitor.db import models

    with h.client.app.state.sessionmaker() as db:  # OTHER's file list was never fetched
        row = db.get(models.Torrent, (cid2, OTHER))
        row.files = row.file_sizes = row.files_for_name = row.files_for_size = None
        db.commit()
    return cid, cid2


def test_disabled_client_is_passed_with_its_last_seen_torrents(h: Harness) -> None:
    _, cid2 = _two_clients(h)
    assert h.patch(f"/api/v1/download-clients/{cid2}", {"enabled": False}).status_code == 200
    h.scan()
    (u,) = h.engine.snapshots[-1].unread_clients
    assert (u.client_id, u.name, u.reason) == (cid2, "qbit", "disabled")
    assert u.last_seen_at is not None
    by_hash = {t.hash: t for t in u.torrents}
    assert set(by_hash) == {COPY, OTHER}
    assert by_hash[COPY].files == FILES["files"] and by_hash[COPY].file_sizes == FILES["file_sizes"]
    assert by_hash[COPY].save_path == "/cross" and by_hash[COPY].client_id == cid2
    assert by_hash[OTHER].files is None  # unknown list stays unknown
    assert h.patch(f"/api/v1/download-clients/{cid2}", {"enabled": True}).status_code == 200
    h.scan()
    assert h.engine.snapshots[-1].unread_clients == ()


def test_removed_client_is_retired_for_30_days_then_forgotten(h: Harness) -> None:
    _, cid2 = _two_clients(h)
    assert h.delete(f"/api/v1/download-clients/{cid2}").status_code == 204
    entry = h.client.get("/api/v1/audit", params={"event": "config_changed"}).json()["items"][0]
    assert entry["details"]["retired_torrents"] == 2 and "kept 30 days" in entry["message"]
    h.scan()
    (u,) = h.engine.snapshots[-1].unread_clients
    assert (u.client_id, u.name, u.reason) == (-cid2, "qbit", "removed")
    assert {t.hash: t.files for t in u.torrents} == {COPY: FILES["files"], OTHER: None}
    assert {t.client_id for t in u.torrents} == {-cid2}
    runs = h.client.app.state.runs
    real = runs.clock
    runs.clock = lambda: real() + timedelta(days=c.RETIRED_TORRENT_DAYS + 1)
    h.scan()
    assert h.engine.snapshots[-1].unread_clients == ()


def test_retired_torrent_seen_again_is_dropped(h: Harness) -> None:
    cid, cid2 = _two_clients(h)
    h.delete(f"/api/v1/download-clients/{cid2}")
    h.world.clients[cid].torrents[COPY] = torrent(COPY, client_id=cid, name="Movie.2024", **FILES)  # added back
    h.scan()
    (u,) = h.engine.snapshots[-1].unread_clients
    assert [t.hash for t in u.torrents] == [OTHER]


def test_a_failed_client_is_not_an_unread_client(h: Harness) -> None:
    _, cid2 = _two_clients(h)
    h.world.client_fail[cid2] = ServiceUnreachableError("qbit unreachable")
    run = h.scan()
    assert run["status"] == "partial"  # nothing executes in a partial run anyway (SPEC 7)
    assert h.engine.snapshots[-1].unread_clients == ()


def test_candidate_shows_the_unread_torrents_that_keep_its_data(h: Harness) -> None:
    cid, cid2 = _two_clients(h)
    h.patch(f"/api/v1/download-clients/{cid2}", {"enabled": False})
    h.engine.decisions = {ORIG: c.DecisionStatus.ELIGIBLE}
    h.engine.extra = {ORIG: {"shares_data_with_unread": ((cid2, COPY),), "delete_data": False}}
    h.scan()
    (cand,) = h.candidates()
    (sharer,) = cand["shares_data_with_unread_clients"]
    assert sharer.pop("last_seen_at")  # when the disabled client was last read
    assert sharer == {
        "client_id": cid2,
        "client_name": "qbit",
        "hash": COPY,
        "name": "Movie.2024",
        "reason": "disabled",
    }
    h.patch(f"/api/v1/download-clients/{cid2}", {"enabled": True})
    h.engine.extra = {}
    h.scan()
    assert h.candidates()[0]["shares_data_with_unread_clients"] == []
