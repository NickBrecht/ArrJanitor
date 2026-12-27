from __future__ import annotations

from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError
from arrjanitor.contracts.models import DecisionStatus as D

from .conftest import Harness
from .fakes import torrent

PLEX = {
    "name": "plex",
    "url": "http://127.0.0.1:32400/",
    "token": "plex-secret-token",
    "path_mappings": [{"server_prefix": "/data/media/", "arr_prefix": "/media"}],
}
MASK = "********"
FILE = c.MediaServerFile("/data/media/movies/x.mkv", 10, "1", "X (2020)", "Movies", c.MediaType.MOVIE)


def _add(h: Harness) -> int:
    r = h.post("/api/v1/media-servers", PLEX)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_media_server_crud_and_secret_rules(h: Harness) -> None:
    r = h.post("/api/v1/media-servers", PLEX).json()
    assert r["token"] == MASK and r["kind"] == "plex" and r["url"] == "http://127.0.0.1:32400"
    assert r["path_mappings"] == [{"server_prefix": "/data/media", "arr_prefix": "/media"}]
    sid = r["id"]
    assert h.post("/api/v1/media-servers", PLEX).status_code == 409
    assert (
        h.post("/api/v1/media-servers", {**PLEX, "name": "p2", "token": MASK}).json()["error"]["code"]
        == "secret_required"
    )
    bad = h.post(
        "/api/v1/media-servers",
        {**PLEX, "name": "p3", "path_mappings": [{"server_prefix": "relative/path", "arr_prefix": "/media"}]},
    )
    assert bad.status_code == 422
    assert h.post("/api/v1/media-servers", {**PLEX, "name": "p4", "url": "http://169.254.169.254"}).status_code == 422
    r = h.patch(f"/api/v1/media-servers/{sid}", {"url": "http://127.0.0.7:32400"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    r = h.patch(f"/api/v1/media-servers/{sid}", {"path_mappings": [], "token": MASK})
    assert r.status_code == 200 and r.json()["path_mappings"] == []
    assert h.post(f"/api/v1/media-servers/{sid}/test").json()["ok"] is True
    assert h.world.seen_media_configs[-1].token == "plex-secret-token"
    r = h.post("/api/v1/media-servers/test", {**PLEX, "token": MASK, "id": sid})
    assert r.json()["ok"] is True
    r = h.post("/api/v1/media-servers/test", {**PLEX, "url": "http://127.0.0.9:1", "token": MASK, "id": sid})
    assert r.json()["error"]["code"] == "secret_required"
    for url in ("/api/v1/media-servers", "/api/v1/audit?page_size=500"):
        assert "plex-secret-token" not in h.client.get(url).text
    assert h.delete(f"/api/v1/media-servers/{sid}").status_code == 204


def test_media_server_checks_persisted(h: Harness) -> None:
    _, cid = h.add_sources()
    sid = _add(h)
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.world.media_files[sid] = [FILE]
    h.engine.decisions = {"aaa": D.ELIGIBLE}
    run = h.scan()
    assert run["status"] == "succeeded"
    cand = h.candidates()[0]
    assert cand["media_server_checks"] == [{"server_id": sid, "server_name": "plex", "listed": False, "matches": []}]
    ms = h.client.get(f"/api/v1/media-servers/{sid}").json()
    assert ms["last_file_count"] == 1 and ms["last_error"] is None
    # the engine receives mapped config + files
    cfg = h.world.seen_media_configs[-1]
    assert cfg.path_mappings == (c.PathMapping("/data/media", "/media"),)
    dash = h.client.get("/api/v1/dashboard").json()["sources"]
    assert dash["media_servers_total"] == 1 and dash["media_servers_failing"] == 0


def test_media_server_outage_is_partial_and_freezes(h: Harness) -> None:
    _, cid = h.add_sources()
    sid = _add(h)
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.world.media_files[sid] = [FILE]
    h.engine.decisions = {"aaa": D.ELIGIBLE}
    h.set_mode("auto")
    h.patch("/api/v1/settings", {"max_actions_per_run": 0})
    h.scan()
    assert h.candidates()[0]["status"] == "eligible"
    h.patch("/api/v1/settings", {"max_actions_per_run": 10})
    h.world.media_fail[sid] = ServiceUnreachableError("Plex 'plex' unreachable")
    run = h.scan()
    assert run["status"] == "partial" and run["failures"][0]["source_kind"] == "media_server"
    assert h.world.clients[cid].calls == []
    assert h.candidates()[0]["status"] == "eligible"
    assert h.client.get("/api/v1/dashboard").json()["sources"]["media_servers_failing"] == 1


def test_empty_listing_is_a_failure(h: Harness) -> None:
    _, cid = h.add_sources()
    sid = _add(h)
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.engine.decisions = {"aaa": D.ELIGIBLE}
    h.set_mode("auto")
    run = h.scan()
    assert run["status"] == "partial" and "no library files" in run["failures"][0]["error"]
    assert h.world.clients[cid].calls == [] and sid


def test_engine_without_capability_blocks_actions(h: Harness) -> None:
    _, cid = h.add_sources()
    sid = _add(h)
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.world.media_files[sid] = [FILE]
    h.engine.decisions = {"aaa": D.ELIGIBLE}
    h.engine.CAPABILITIES = frozenset()
    h.set_mode("auto")
    run = h.scan()
    assert run["status"] == "partial" and "does not implement the media-server check" in run["failures"][0]["error"]
    assert h.world.clients[cid].calls == []
    # disabling the media server restores today's behaviour
    h.patch(f"/api/v1/media-servers/{sid}", {"enabled": False})
    assert h.scan()["status"] == "succeeded" and h.world.clients[cid].calls[0][0] == "remove"


def test_no_media_servers_behaves_as_before(h: Harness) -> None:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [torrent("aaa", client_id=cid)]
    h.engine.decisions = {"aaa": D.ELIGIBLE}
    h.engine.CAPABILITIES = frozenset()  # capability only matters when a media server is enabled
    h.set_mode("auto")
    assert h.scan()["status"] == "succeeded"
    assert h.candidates()[0]["media_server_checks"] == []
