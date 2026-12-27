"""Compare the mocks' JSON shapes with sanitized REAL Sonarr 4.0.20 / Radarr 7.0.3 records.

Optional local samples, never committed: point $ARRJANITOR_SAMPLES at a directory of sanitized API responses to
run these checks; nothing from them is copied into fixtures. Skipped when the variable is unset (CI). The parser is
also run over them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from arrjanitor.contracts.models import HistoryEventType, MediaType
from arrjanitor.integrations.arr.parse import parse_history_record, parse_radarr_library, parse_sonarr_library

_SAMPLES_ENV = os.environ.get("ARRJANITOR_SAMPLES", "")
SAMPLES = Path(_SAMPLES_ENV) if _SAMPLES_ENV else None
pytestmark = pytest.mark.skipif(
    SAMPLES is None or not SAMPLES.is_dir(), reason="set ARRJANITOR_SAMPLES to a directory of sanitized samples"
)


def load(name: str) -> Any:
    return json.loads((SAMPLES / name).read_text(encoding="utf-8"))


def mock_get(mocks, name: str, path: str, **params: Any) -> Any:
    key = mocks.credentials(name)["api_key"]
    r = httpx.get(mocks.url(name) + path, headers={"X-Api-Key": key}, params=params, trust_env=False)
    r.raise_for_status()
    return r.json()


def mock_history_by_type(mocks, name: str) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for r in mock_get(mocks, name, "/api/v3/history", pageSize=1000)["records"]:
        out.setdefault(r["eventType"], []).append(r)
    return out


@pytest.fixture
def rich_world(world):  # noqa: ANN001, ANN201
    m = world.instances["radarr"].movies[0].id
    h = world.clients["deluge"].torrents[1].hash
    world.fail_download("radarr", h, m)
    world.ignore_download("radarr", h, m)
    world.import_("radarr", h, m)  # produces movieFileDeleted (Upgrade)
    e = world.instances["sonarr"].episodes[0].id
    p = world.add_torrent("deluge", "Harbor.Lights.S01E01.1080p-SYNTH.mkv")
    world.grab("sonarr", p, e)
    world.import_("sonarr", p, e)  # produces episodeFileDeleted
    world.ignore_download("sonarr", p, e)
    return world


@pytest.mark.parametrize(
    ("app", "file"), [("sonarr", "sonarr-history-samples.json"), ("radarr", "radarr-history-samples.json")]
)
def test_history_keys_match_real(mocks, rich_world, app: str, file: str) -> None:
    mocks.load(rich_world)
    real = load(file)
    mine = mock_history_by_type(mocks, app)
    for event_type, records in real.items():
        assert event_type in mine, f"mock never emits {event_type}"
        for rr in records:
            mr = mine[event_type][0]
            assert set(mr) == set(rr), f"{app} {event_type} top-level keys differ"
            assert set(mr["data"]) == set(rr["data"]), f"{app} {event_type} data keys differ"
            assert set(mr["quality"]["quality"]) == set(rr["quality"]["quality"])
            assert all(isinstance(v, str) or v is None for v in rr["data"].values())


def test_episodefile_keys_match_real(mocks) -> None:
    real = load("sonarr-episodefile-samples.json")
    sid = mocks.world.instances["sonarr"].series[0].id
    mine = mock_get(mocks, "sonarr", "/api/v3/episodefile", seriesId=sid)
    assert set(mine[0]) == set(real[0])
    assert set(mine[0]["mediaInfo"]) <= set(real[0]["mediaInfo"])


def test_movie_keys_subset_of_real(mocks) -> None:
    real = load("radarr-movie-sample.json")[0]
    mine = next(m for m in mock_get(mocks, "radarr", "/api/v3/movie") if m["hasFile"])
    assert set(mine) <= set(real), set(mine) - set(real)
    assert set(mine["movieFile"]) == set(real["movieFile"])


def test_parser_handles_real_records() -> None:
    for file, mtype in (
        ("sonarr-history-samples.json", MediaType.EPISODE),
        ("radarr-history-samples.json", MediaType.MOVIE),
    ):
        for event_type, records in load(file).items():
            for rec in records:
                ev = parse_history_record(rec, instance_id=1, media_type=mtype)
                assert ev is not None, event_type
                assert ev.event_type is not HistoryEventType.OTHER
                assert ev.occurred_at.tzinfo is not None
                if "downloadId" in rec:
                    assert ev.download_id == rec["downloadId"].lower()
                if ev.event_type is HistoryEventType.IMPORTED:
                    assert ev.imported_path and ev.dropped_path
                    assert ev.imported_file_id == int(rec["data"]["fileId"])
                if ev.event_type is HistoryEventType.FILE_DELETED:
                    assert ev.delete_reason and ev.download_id is None


def test_real_library_records_parse() -> None:
    files = load("sonarr-episodefile-samples.json")
    eps = [{"id": 1, "episodeFileId": files[0]["id"], "seasonNumber": 1, "episodeNumber": 1, "title": "T"}]
    lib = parse_sonarr_library(1, "Show", eps, files)
    (item,) = lib.values()
    assert item.current_file and item.current_file.path == files[0]["path"]
    movies = load("radarr-movie-sample.json")
    (mv,) = parse_radarr_library(1, movies).values()
    assert mv.current_file and mv.current_file.file_id == movies[0]["movieFile"]["id"]


def test_real_import_path_matches_episodefile_path() -> None:
    """The attribution the Engine relies on: data.importedPath == episodefile.path for the same fileId."""
    hist = load("sonarr-history-samples.json")["downloadFolderImported"]
    files = {f["id"]: f["path"] for f in load("sonarr-episodefile-samples.json")}
    matched = [r for r in hist if int(r["data"]["fileId"]) in files]
    assert matched
    for r in matched:
        assert r["data"]["importedPath"] == files[int(r["data"]["fileId"])]


# -------------------------------------------------------------------------------------------------- plex
def test_plex_shapes_match_real() -> None:
    from arrjanitor_mocks import MockWorld, start_mocks

    real_sections = load("plex-sections.json")["MediaContainer"]
    real_movies = load("plex-movies-page.json")["MediaContainer"]
    real_eps = load("plex-episodes-page.json")["MediaContainer"]
    w = MockWorld()
    w.add_plex()
    w.plex_add_movie("Film", 2020, ("/data/movies/Film (2020)/film.mkv", 10))
    w.plex_add_episode("Show", 1, 1, ("/data/tv/Show/s01e01.mkv", 5), title="Pilot")
    with start_mocks(w, kinds=("plex",)) as m:
        h = {
            "X-Plex-Token": m.credentials("plex")["token"],
            "Accept": "application/json",
            "X-Plex-Container-Start": "0",
            "X-Plex-Container-Size": "50",
        }

        def get(path: str, **params: Any) -> Any:
            return httpx.get(m.url("plex") + path, headers=h, params=params, trust_env=False).json()["MediaContainer"]

        ident = get("/identity")
        secs = get("/library/sections")
        movies = get("/library/sections/1/all", type=1)
        eps = get("/library/sections/2/all", type=4)
    assert set(ident) == set(load("plex-identity.json")["MediaContainer"])
    assert set(secs) == set(real_sections)
    assert set(secs["Directory"][0]) == set(real_sections["Directory"][0])
    for mine, real in ((movies, real_movies), (eps, real_eps)):
        assert set(mine) - {"Metadata"} <= set(real) - {"Metadata"} | {"nocache"}
        mi, ri = mine["Metadata"][0], real["Metadata"][0]
        assert set(mi) <= set(ri), set(mi) - set(ri)
        assert set(mi["Media"][0]) <= set(ri["Media"][0])
        assert set(mi["Media"][0]["Part"][0]) <= set(ri["Media"][0]["Part"][0]) | {"audioProfile"}
        assert isinstance(ri["Media"][0]["Part"][0]["size"], int) and isinstance(ri["ratingKey"], str)


def test_plex_parser_on_real_pages() -> None:
    from arrjanitor.contracts.models import MediaServerConfig, MediaServerKind
    from arrjanitor.integrations.media import PlexClient

    c = PlexClient(MediaServerConfig(1, "p", MediaServerKind.PLEX, "http://127.0.0.1:1", "t"))
    for file, mtype in (("plex-movies-page.json", MediaType.MOVIE), ("plex-episodes-page.json", MediaType.EPISODE)):
        for item in load(file)["MediaContainer"]["Metadata"]:
            files = c._item_files(item, item["ratingKey"], "Lib", mtype)
            parts = [p for media in item["Media"] for p in media["Part"]]
            assert [f.path for f in files] == [p["file"] for p in parts]
            assert [f.size_bytes for f in files] == [p["size"] for p in parts]
            if mtype is MediaType.EPISODE:
                assert f" - S{item['parentIndex']:02d}E{item['index']:02d} - " in files[0].item_title
    c.close()


# --------------------------------------------------------------- eventType int filters (round 2 samples)
@pytest.fixture
def every_event_world(rich_world):  # noqa: ANN001, ANN201
    w = rich_world
    e = w.instances["sonarr"].episodes[0].id
    h = w.add_torrent("deluge", "Harbor.Lights.S01E01.720p-SYNTH.mkv")
    w.fail_download("sonarr", h, e)
    sonarr = w.instances["sonarr"]
    f = next(x for x in sonarr.files if any(ep.file_id == x.id for ep in sonarr.episodes if ep.id == e))
    w.rename("sonarr", e, f.path.rsplit("/", 1)[0] + "/Harbor Lights - S01E01 - Renamed.mkv")
    m = w.instances["radarr"].movies[0]
    w.rename("radarr", m.id, m.path + "/Renamed (2019).mkv")
    return w


@pytest.mark.parametrize(
    ("app", "file"),
    [("sonarr", "sonarr-history-by-eventtype-int.json"), ("radarr", "radarr-history-by-eventtype-int.json")],
)
def test_eventtype_int_filters_match_real(mocks, every_event_world, app: str, file: str) -> None:
    from arrjanitor_mocks.arr_app import RADARR_EVENT_INTS, SONARR_EVENT_INTS

    table = RADARR_EVENT_INTS if app == "radarr" else SONARR_EVENT_INTS
    mocks.load(every_event_world)
    for entry in load(file):
        n, real = entry["requested_eventType_int"], entry["records"]
        mine = mock_get(mocks, app, "/api/v3/history", eventType=n, pageSize=1000)["records"]
        if not real:  # no evidence for this int on the real instance (e.g. Radarr 7/8): nothing to compare
            continue
        etype = real[0]["eventType"]
        assert all(r["eventType"] == etype for r in real)
        assert table[n] == etype, f"{app} eventType={n} is {etype} in the real app"
        assert mine and all(r["eventType"] == etype for r in mine), f"mock {app} never emits {etype}"
        for rr in real:
            assert set(mine[0]) == set(rr), f"{app} {etype} top-level keys differ"
            assert set(mine[0]["data"]) == set(rr["data"]), (
                f"{app} {etype} data keys differ: {set(mine[0]['data']) ^ set(rr['data'])}"
            )
            assert all(isinstance(v, str) or v is None for v in rr["data"].values())


@pytest.mark.parametrize(
    ("file", "mtype"),
    [
        ("sonarr-history-by-eventtype-int.json", MediaType.EPISODE),
        ("radarr-history-by-eventtype-int.json", MediaType.MOVIE),
    ],
)
def test_parser_handles_real_eventtype_records(file: str, mtype: MediaType) -> None:
    seen = set()
    for entry in load(file):
        for rec in entry["records"]:
            ev = parse_history_record(rec, instance_id=1, media_type=mtype)
            assert ev is not None and ev.event_type is not HistoryEventType.OTHER, rec["eventType"]
            seen.add(ev.event_type)
            if ev.event_type is HistoryEventType.FILE_RENAMED:
                assert ev.renamed_from == rec["data"]["sourcePath"]
                assert ev.renamed_to == rec["data"]["path"]
                assert ev.renamed_from == rec["sourceTitle"]  # real: sourceTitle is the old path
            if ev.event_type is HistoryEventType.IMPORTED:
                assert ev.imported_file_id == int(rec["data"]["fileId"])
            if ev.event_type in (HistoryEventType.FILE_DELETED, HistoryEventType.FILE_RENAMED):
                assert ev.download_id is None and "downloadId" not in rec
            if ev.event_type is HistoryEventType.GRABBED and rec["data"].get("indexer") is None:
                assert ev.indexer is None
    assert {HistoryEventType.GRABBED, HistoryEventType.IMPORTED, HistoryEventType.DOWNLOAD_FAILED} <= seen
    assert HistoryEventType.FILE_DELETED in seen and HistoryEventType.IGNORED in seen


# ------------------------------------------------------------------------------- status / queue shapes
@pytest.mark.parametrize("app", ["sonarr", "radarr"])
def test_system_status_keys_match_real(mocks, app: str) -> None:
    real = load(f"{app}-system-status.json")
    mine = mock_get(mocks, app, "/api/v3/system/status")
    assert set(mine) == set(real), set(mine) ^ set(real)
    assert real["appName"].lower() == app
    for k, v in real.items():
        assert type(mine[k]) is type(v), k


@pytest.mark.parametrize("app", ["sonarr", "radarr"])
def test_queue_page_keys_match_real(mocks, app: str) -> None:
    real = load(f"{app}-queue-page.json")
    mine = mock_get(mocks, app, "/api/v3/queue", page=1, pageSize=2)
    assert set(mine) == set(real)
    assert real["sortKey"] == mine["sortKey"] and real["sortDirection"] == mine["sortDirection"]


@pytest.mark.parametrize("app", ["sonarr", "radarr"])
def test_client_accepts_real_status(app: str) -> None:
    from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind
    from arrjanitor.integrations.arr import RadarrClient, SonarrClient

    real = load(f"{app}-system-status.json")
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=real))
    cls = RadarrClient if app == "radarr" else SonarrClient
    cfg = ArrInstanceConfig(id=1, name=app, kind=ArrKind(app), url="http://127.0.0.1:1", api_key="k")
    with cls(cfg, transport=transport) as c:
        result = c.test_connection()
    assert result.ok and result.version == real["version"]
    assert "not supported" not in result.message


# ------------------------------------------------------------------------------------------------ deluge
def test_deluge_status_shape_matches_real(mocks) -> None:
    from arrjanitor.integrations.clients.deluge import LIST_KEYS
    from arrjanitor_mocks.deluge_app import torrent_status

    real = load("deluge-torrents-status-sample.json")
    real_one = next(iter(real.values()))
    keys = sorted(real_one)
    t = mocks.world.clients["deluge"].torrents[0]
    mine = torrent_status(t, keys, label_plugin=True)
    assert set(mine) == set(real_one)
    for k, v in real_one.items():
        assert type(mine[k]) is type(v), f"{k}: mock {type(mine[k]).__name__}, real {type(v).__name__}"
    assert 0 <= real_one["progress"] <= 100  # percent, as the adapter assumes
    # every key the adapter's one-call listing asks for, except ones the sample did not request, is real
    assert set(LIST_KEYS) - {"total_wanted", "total_uploaded", "trackers"} <= set(real_one)


def test_deluge_parser_on_real_status() -> None:
    from arrjanitor.contracts.models import ClientKind, DownloadClientConfig, TorrentState
    from arrjanitor.integrations.clients import DelugeAdapter

    cfg = DownloadClientConfig(id=1, name="d", kind=ClientKind.DELUGE, url="http://127.0.0.1:1", password="x")
    with DelugeAdapter(cfg) as d:
        for h, st in load("deluge-torrents-status-sample.json").items():
            t = d._parse(h, st)
            assert t.hash == h and t.progress == 1.0 and t.is_complete
            assert t.state is TorrentState.SEEDING
            assert t.completed_at is not None and t.added_at is not None and t.completed_at >= t.added_at
            assert t.ratio == pytest.approx(st["ratio"]) and t.size_bytes == st["total_size"]
            assert t.category == st["label"]
            assert t.trackers == () and t.files is None  # sample has no "trackers" key; files come from fetch_files
            assert t.seeding_time is not None and t.seeding_time.total_seconds() == st["seeding_time"]
