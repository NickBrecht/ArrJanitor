"""SPEC 4.4 file lists with unknown parts: a size the client could not give is None (kept through the cache), and a
torrent whose list is unusable as a whole is indexed with no files, shown, never cached and refetched every run;
neither fails the client nor keeps it incompletely indexed."""

from __future__ import annotations

from arrjanitor.contracts import models as c

from .conftest import Harness
from .fakes import torrent

GOOD, ODD, BAD = "aa" * 20, "bb" * 20, "cc" * 20  # synthetic
PROBLEM = "file 2 of 3 has no name"


def _world(h: Harness) -> int:
    _, cid = h.add_sources()
    h.world.lazy_files = True  # like real adapters: lists only through fetch_files
    h.world.torrents[cid] = [
        torrent(GOOD, client_id=cid, files=("a/x.mkv",), file_sizes=(4_000_000,)),
        torrent(ODD, client_id=cid, files=("b/y.mkv", "b/z.nfo"), file_sizes=(4_000_000, None)),
        torrent(BAD, client_id=cid, files=None, file_sizes=None, file_list_problem=PROBLEM),
    ]
    h.engine.decisions = {}
    return cid


def _client_torrents(h: Harness, cid: int) -> dict[str, c.TorrentInfo]:
    return {t.hash: t for cs in h.engine.snapshots[-1].clients if cs.client_id == cid for t in cs.torrents}


def test_unknown_sizes_and_unusable_lists_do_not_fail_the_client(h: Harness) -> None:
    cid = _world(h)
    run = h.scan()
    assert run["status"] == "succeeded" and run["failures"] == []
    seen = _client_torrents(h, cid)
    assert seen[ODD].file_sizes == (4_000_000, None)
    assert (seen[BAD].files, seen[BAD].file_sizes, seen[BAD].file_list_problem) == ((), (), PROBLEM)
    rows = {t["hash"]: t for t in h.client.get("/api/v1/torrents").json()["items"]}
    assert rows[BAD]["file_list_problem"] == PROBLEM and rows[GOOD]["file_list_problem"] is None
    client = h.client.get(f"/api/v1/download-clients/{cid}").json()
    assert client["file_lists_indexed"] == client["file_lists_total"] == 3
    assert h.client.get("/api/v1/dashboard").json()["file_indexing"] == []

    fc = h.world.clients[cid]
    fc.fetch_calls.clear()
    assert rows[ODD]["file_sizes_unknown"] == 1 and rows[GOOD]["file_sizes_unknown"] == 0
    run = h.scan()  # second scan: lists with an unknown size or a problem are fetched again, never served cached
    assert run["status"] == "succeeded"
    assert _client_torrents(h, cid)[ODD].file_sizes == (4_000_000, None)
    assert [h_ for call in fc.fetch_calls for h_ in call] == [ODD, BAD]

    fc.torrents[ODD] = torrent(ODD, client_id=cid, files=("b/y.mkv", "b/z.nfo"), file_sizes=(4_000_000, 900))
    h.scan()  # the client reports the size now: picked up at once, then cached like any list
    assert _client_torrents(h, cid)[ODD].file_sizes == (4_000_000, 900)
    rows = {t["hash"]: t for t in h.client.get("/api/v1/torrents").json()["items"]}
    assert rows[ODD]["file_sizes_unknown"] == 0
    fc.fetch_calls.clear()
    h.scan()
    assert [h_ for call in fc.fetch_calls for h_ in call] == [BAD]
    assert h.engine.snapshots[-1].cross_seeds is None

    fixed = torrent(BAD, client_id=cid, files=("c/w.mkv",), file_sizes=(5_000_000,))
    fc.torrents[BAD] = fixed  # the client gives a usable list again
    h.scan()
    rows = {t["hash"]: t for t in h.client.get("/api/v1/torrents").json()["items"]}
    assert rows[BAD]["file_list_problem"] is None
    assert _client_torrents(h, cid)[BAD].files == ("c/w.mkv",)
