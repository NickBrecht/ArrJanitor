"""Runner + API with the REAL engine and fake integrations (synthetic data shaped like real Sonarr/Radarr)."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig
from arrjanitor.contracts import models as c
from arrjanitor.contracts.errors import ServiceUnreachableError

from .conftest import Harness, setup_admin
from .fakes import FakeWorld, torrent

NOW = datetime.now(UTC)
OLD = NOW - timedelta(days=60)
NEW = NOW - timedelta(days=30)  # replaced 30 days ago: past the default 96 h grace
OLD_HASH, NEW_HASH, PACK = "0a" * 20, "0b" * 20, "ab" * 20  # synthetic


def ev(i: int, typ: c.HistoryEventType, at: datetime, media: c.MediaRef, h: str | None, **kw) -> c.ArrHistoryEvent:  # noqa: ANN003
    return c.ArrHistoryEvent(
        instance_id=1, event_id=i, event_type=typ, occurred_at=at, media=media, download_id=h, **kw
    )


@pytest.fixture
def rh(env: EnvConfig) -> Iterator[Harness]:
    world = FakeWorld()
    app = create_app(env, integrations=world.integrations())  # real arrjanitor.engine
    with TestClient(app, base_url="http://127.0.0.1") as cl:
        session = setup_admin(cl)
        yield Harness(cl, world, None, {"X-CSRF-Token": session["csrf_token"]})  # type: ignore[arg-type]


def test_movie_upgrade_and_season_pack_end_to_end(rh: Harness) -> None:
    iid, cid = rh.add_sources()
    movie = c.MediaRef(iid, c.MediaType.MOVIE, 7)
    eps = [c.MediaRef(iid, c.MediaType.EPISODE, 100 + n) for n in range(3)]
    G, I = c.HistoryEventType.GRABBED, c.HistoryEventType.IMPORTED  # noqa: N806, E741
    events = [
        ev(1, G, OLD, movie, OLD_HASH),
        ev(2, I, OLD + timedelta(minutes=5), movie, OLD_HASH, imported_file_id=9100, imported_path="/m/Movie/old.mkv"),
        ev(3, G, NEW, movie, NEW_HASH),
        ev(
            4,
            I,
            NEW + timedelta(minutes=5),
            movie,
            NEW_HASH,
            imported_file_id=9200,
            imported_path="/m/Movie/new.mkv",
            source_title="Movie.2024.REMUX-GRP",
        ),
    ]
    # season pack: 3 episodes imported; only 2 upgraded -> pack must stay
    for n, e in enumerate(eps):
        events.append(ev(10 + n, G, OLD, e, PACK))
        events.append(
            ev(
                20 + n,
                I,
                OLD + timedelta(minutes=1),
                e,
                PACK,
                imported_file_id=500 + n,
                imported_path=f"/tv/S/e{n}.mkv",
            )
        )
    for n, e in enumerate(eps[:2]):
        events.append(ev(30 + n, G, NEW, e, f"{n:040x}"))
        events.append(
            ev(
                40 + n,
                I,
                NEW + timedelta(minutes=1),
                e,
                f"{n:040x}",
                imported_file_id=600 + n,
                imported_path=f"/tv/S/e{n}.v2.mkv",
            )
        )
    library = {
        movie: c.LibraryItem(
            movie, "Movie (2024)", c.MediaFile(9200, "/m/Movie/new.mkv", 10, NEW + timedelta(minutes=5))
        ),
        eps[0]: c.LibraryItem(eps[0], "S - S01E01", c.MediaFile(600, "/tv/S/e0.v2.mkv", 1, NEW + timedelta(minutes=1))),
        eps[1]: c.LibraryItem(eps[1], "S - S01E02", c.MediaFile(601, "/tv/S/e1.v2.mkv", 1, NEW + timedelta(minutes=1))),
        eps[2]: c.LibraryItem(eps[2], "S - S01E03", c.MediaFile(502, "/tv/S/e2.mkv", 1, OLD + timedelta(minutes=1))),
    }
    rh.world.arr_events[iid] = events
    rh.world.arr_library[iid] = library
    rh.world.torrents[cid] = [
        torrent(
            OLD_HASH.upper().lower(),
            client_id=cid,
            name="Movie.2024.720p",
            size=5_000,
            completed_at=OLD,
            seeding_time=timedelta(days=59),
            ratio=1.5,
        ),
        torrent(NEW_HASH, client_id=cid, name="Movie.2024.REMUX", completed_at=NEW),
        torrent(PACK, client_id=cid, name="S.S01.PACK", completed_at=OLD),
        torrent("ff" * 20, client_id=cid, name="manual.add"),
    ]
    run = rh.scan()
    assert run["status"] == "succeeded", run
    cands = rh.candidates()
    assert [x["hash"] for x in cands] == [OLD_HASH]
    old = cands[0]
    assert old["status"] == "eligible" and old["planned_action"] == "remove_with_data"
    assert old["reclaimable_bytes"] == 5_000 and old["media"][0]["status"] == "replaced"
    assert old["media"][0]["replaced_by_title"] == "Movie.2024.REMUX-GRP"
    assert old["seeding_time_s"] == 59 * 86400 and old["ratio"] == 1.5 and old["completed_at"] is not None
    assert rh.client.get(f"/api/v1/candidates/{old['id']}").json()["seeding_time_s"] == 59 * 86400
    title = old["media"][0]["title"]
    assert [x["hash"] for x in rh.candidates(q=title[:6])] == [OLD_HASH]  # media title search
    assert [x["hash"] for x in rh.candidates(q=OLD_HASH[:8].upper())] == [OLD_HASH]  # hash prefix
    assert rh.candidates(q="0b0b0b0b") == []
    by_hash = rh.client.get("/api/v1/torrents", params={"hash": PACK.upper()}).json()
    assert by_hash["total"] == 1 and by_hash["items"][0]["name"] == "S.S01.PACK"
    torrents = {t["hash"]: t for t in rh.client.get("/api/v1/torrents").json()["items"]}
    assert torrents[PACK]["headline_reason"] == "still_current"
    assert torrents[NEW_HASH]["headline_reason"] == "still_current"
    assert torrents["ff" * 20]["headline_reason"] == "not_grabbed_by_arr"
    assert rh.world.clients[cid].calls == []  # report mode

    # dry run then auto: only the superseded movie torrent is removed, with data
    assert rh.scan(dry_run=True)["stats"]["actions_dry_run"] == 1
    assert rh.world.clients[cid].calls == []
    rh.set_mode("auto")
    run = rh.scan()
    assert run["stats"]["actions_ok"] == 1 and run["stats"]["bytes_freed"] == 5_000
    assert rh.world.clients[cid].calls == [("remove", OLD_HASH, {"delete_data": True})]
    assert rh.candidates()[0]["status"] == "done"


def _movie_world(rh: Harness, *, trackers: tuple[str, ...]) -> tuple[int, int]:
    iid, cid = rh.add_sources()
    movie = c.MediaRef(iid, c.MediaType.MOVIE, 7)
    G, I = c.HistoryEventType.GRABBED, c.HistoryEventType.IMPORTED  # noqa: N806, E741
    rh.world.arr_events[iid] = [
        ev(1, G, OLD, movie, OLD_HASH),
        ev(2, I, OLD + timedelta(minutes=5), movie, OLD_HASH, imported_file_id=9100, imported_path="/m/old.mkv"),
        ev(3, G, NEW, movie, NEW_HASH),
        ev(4, I, NEW + timedelta(minutes=5), movie, NEW_HASH, imported_file_id=9200, imported_path="/m/new.mkv"),
    ]
    rh.world.arr_library[iid] = {
        movie: c.LibraryItem(movie, "Movie (2024)", c.MediaFile(9200, "/m/new.mkv", 10, NEW + timedelta(minutes=5)))
    }
    rh.world.torrents[cid] = [
        torrent(
            OLD_HASH,
            client_id=cid,
            name="Movie.720p",
            size=5_000,
            completed_at=OLD,
            seeding_time=timedelta(days=59),
            ratio=1.5,
            trackers=trackers,
        ),
        torrent(NEW_HASH, client_id=cid, name="Movie.REMUX", completed_at=NEW, trackers=trackers),
    ]
    return iid, cid


def test_trailing_dot_tracker_matches_its_rule(rh: Harness) -> None:
    _movie_world(rh, trackers=("https://Tracker.Example.ORG./announce/SECRETPASSKEY",))
    r = rh.post(
        "/api/v1/rules",
        {
            "name": "Example",
            "tracker_patterns": ["example.org"],
            "grace_hours": 1,
            "min_seed_time_hours": 1,
            "action": "tag",
            "action_tag": "superseded",
        },
    )
    assert r.status_code == 201
    rh.scan()
    cand = rh.candidates()[0]
    assert cand["rule_name"] == "Example" and cand["tracker_host"] == "tracker.example.org"
    assert cand["planned_action"] == "tag"
    t = {x["hash"]: x for x in rh.client.get("/api/v1/torrents").json()["items"]}
    assert t[OLD_HASH]["tracker_hosts"] == ["tracker.example.org"]


def test_real_engine_outage_keeps_approval(rh: Harness) -> None:
    """Engine marks nothing superseded while an instance is down (deviation 1); the runner must not react."""
    iid, cid = _movie_world(rh, trackers=("https://t.example.org/announce",))
    rh.set_mode("manual")
    rh.scan()
    cand = rh.candidates()[0]
    assert cand["status"] == "pending_approval"
    from arrjanitor.contracts.errors import ServiceUnreachableError

    rh.world.arr_fail[iid] = ServiceUnreachableError("Sonarr 'tv' unreachable")
    r = rh.post(f"/api/v1/candidates/{cand['id']}/approve")
    rh.wait()
    run = rh.client.get(f"/api/v1/runs/{r.json()['apply_run_id']}").json()
    assert run["status"] == "partial" and run["stats"]["superseded"] == 0
    assert rh.client.get(f"/api/v1/candidates/{cand['id']}").json()["status"] == "approved"
    assert rh.world.clients[cid].calls == []
    torrents = {x["hash"]: x for x in rh.client.get("/api/v1/torrents").json()["items"]}
    assert "instance_unavailable" in [x["code"] for x in torrents[OLD_HASH]["reasons"]]
    del rh.world.arr_fail[iid]
    rh.scan()
    assert rh.world.clients[cid].calls == [("remove", OLD_HASH, {"delete_data": True})]


def test_tag_action_carries_rule_tag(rh: Harness) -> None:
    _, cid = _movie_world(rh, trackers=("https://tracker.example.org/announce",))
    rh.post(
        "/api/v1/rules",
        {
            "name": "Example",
            "tracker_patterns": ["example.org"],
            "grace_hours": 1,
            "min_seed_time_hours": 1,
            "action": "tag",
            "action_tag": "superseded",
        },
    )
    rh.set_mode("auto")
    rh.scan()
    assert rh.candidates()[0]["action_tag"] == "superseded"
    assert rh.world.clients[cid].calls == [("add_tag", OLD_HASH, {"tag": "superseded"})]


def test_lazy_file_lists_reach_the_media_server_check(rh: Harness) -> None:
    """Real adapters list torrents without files; the runner fetches the superseded torrent's files so the
    name+size media-server match (SPEC 5.5 step 4) still keeps it."""
    rh.world.lazy_files = True
    _, cid = _movie_world(rh, trackers=("https://tracker.example.org/announce",))
    t = rh.world.torrents[cid][0]
    rh.world.torrents[cid][0] = dataclasses.replace(
        t, files=("Movie.720p/movie.720p.mkv", "Movie.720p/sample.mkv"), file_sizes=(4_000_000, 1_000)
    )
    r = rh.post(
        "/api/v1/media-servers",
        {"name": "home", "kind": "plex", "url": "http://127.0.0.1:32400", "token": "plex-secret-token"},
    )
    sid = r.json()["id"]
    rh.world.media_files[sid] = [
        c.MediaServerFile("/elsewhere/Movie.720p.MKV", 4_000_000, "9", "Movie (2024)", "Movies", c.MediaType.MOVIE)
    ]
    assert rh.scan()["status"] == "succeeded"
    assert rh.world.clients[cid].fetch_calls == [(OLD_HASH, NEW_HASH)]  # candidates first
    assert rh.candidates() == []
    row = {x["hash"]: x for x in rh.client.get("/api/v1/torrents").json()["items"]}[OLD_HASH]
    assert row["headline_reason"] == "still_in_media_server"


def test_kept_by_media_server_is_findable_and_counted(rh: Harness) -> None:
    """Arr says replaced, Plex still lists the old file: no candidate, but listed and counted."""
    _movie_world(rh, trackers=("https://tracker.example.org/announce",))
    sid = rh.post(
        "/api/v1/media-servers",
        {"name": "home", "kind": "plex", "url": "http://127.0.0.1:32400", "token": "plex-secret-token"},
    ).json()["id"]
    rh.world.media_files[sid] = [
        c.MediaServerFile("/m/old.mkv", 5_000, "9", "Movie (2024)", "Movies", c.MediaType.MOVIE),
        c.MediaServerFile("/m/new.mkv", 10, "9", "Movie (2024)", "Movies", c.MediaType.MOVIE),
    ]
    run = rh.scan()
    assert run["status"] == "succeeded" and run["stats"]["kept_by_media_server"] == 1
    assert rh.candidates() == []
    kept = rh.client.get("/api/v1/torrents", params={"reason": "still_in_media_server"}).json()
    assert [t["hash"] for t in kept["items"]] == [OLD_HASH]
    assert "home" in kept["items"][0]["reasons"][0]["message"]
    assert rh.client.get("/api/v1/dashboard").json()["kept_by_media_server"] == 1
    done = rh.client.get("/api/v1/audit", params={"event": "run_finished"}).json()["items"][0]
    assert "1 kept by media server" in done["message"]


def test_kept_by_media_server_survives_a_partial_run(rh: Harness) -> None:
    """During a Plex outage the run is partial; the kept torrent keeps its last evaluated verdict
    (count, torrents filter, run stats) instead of dropping to 0, and nothing is executed."""
    _, cid = _movie_world(rh, trackers=("https://tracker.example.org/announce",))
    sid = rh.post(
        "/api/v1/media-servers",
        {"name": "home", "kind": "plex", "url": "http://127.0.0.1:32400", "token": "plex-secret-token"},
    ).json()["id"]
    rh.world.media_files[sid] = [
        c.MediaServerFile("/m/old.mkv", 5_000, "9", "Movie (2024)", "Movies", c.MediaType.MOVIE),
        c.MediaServerFile("/m/new.mkv", 10, "9", "Movie (2024)", "Movies", c.MediaType.MOVIE),
    ]
    good = rh.scan()
    assert good["status"] == "succeeded"
    evaluated_at = rh.client.get("/api/v1/dashboard").json()["evaluated_at"]
    assert evaluated_at is not None
    rh.set_mode("auto")
    rh.world.media_fail[sid] = ServiceUnreachableError("Plex 'home' unreachable")
    run = rh.scan()
    assert run["status"] == "partial" and run["stats"]["evaluated"] is False
    assert run["stats"]["kept_by_media_server"] == 1
    dash = rh.client.get("/api/v1/dashboard").json()
    assert dash["kept_by_media_server"] == 1 and dash["evaluated_at"] == evaluated_at
    kept = rh.client.get("/api/v1/torrents", params={"reason": "still_in_media_server"}).json()
    assert [t["hash"] for t in kept["items"]] == [OLD_HASH]
    assert rh.world.clients[cid].calls == [] and rh.candidates() == []
    # Plex back and the old file gone: the next good run re-evaluates
    del rh.world.media_fail[sid]
    rh.world.media_files[sid] = [c.MediaServerFile("/m/new.mkv", 10, "9", "Movie (2024)", "Movies", c.MediaType.MOVIE)]
    rh.set_mode("report")
    assert rh.scan()["status"] == "succeeded"
    assert rh.client.get("/api/v1/dashboard").json()["kept_by_media_server"] == 0
