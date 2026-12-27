"""Sonarr / Radarr clients against the arr mocks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from arrjanitor.contracts.arr import ArrClient
from arrjanitor.contracts.errors import AuthenticationError, ProtocolError, ServiceUnreachableError
from arrjanitor.contracts.models import HistoryEventType, MediaRef, MediaType
from arrjanitor_mocks import MockWorld, start_mocks

from .conftest import make_arr


def test_protocol_and_test_connection(mocks) -> None:
    for name, version in (("sonarr", "4.0.20.2911"), ("radarr", "7.0.3.9950")):
        c = make_arr(mocks, name)
        assert isinstance(c, ArrClient)
        r = c.test_connection()
        assert r.ok and r.version == version, r


def test_wrong_api_key(mocks) -> None:
    c = make_arr(mocks, "sonarr", api_key="wrong-key-123")
    r = c.test_connection()
    assert not r.ok and "401" in r.message and "wrong-key-123" not in r.message
    with pytest.raises(AuthenticationError) as e:
        c.fetch_history()
    assert "wrong-key-123" not in str(e.value)


def test_api_key_only_in_header(mocks) -> None:
    make_arr(mocks, "radarr").snapshot()
    reqs = [r for r in mocks.requests("radarr") if not r["path"].startswith("/__mock__")]
    assert reqs and all(r["api_key_header"] for r in reqs)
    assert all("apikey" not in {k.lower() for k in r["query"]} for r in reqs)


def test_wrong_app_detected(mocks) -> None:
    c = make_arr(mocks, "sonarr", url=mocks.url("radarr"), api_key=mocks.credentials("radarr")["api_key"])
    r = c.test_connection()
    assert not r.ok and "Radarr, not Sonarr" in r.message


def test_old_version_rejected() -> None:
    w = MockWorld()
    w.add_instance("sonarr", "sonarr").version = "3.0.10.1567"
    with start_mocks(w, kinds=("sonarr",)) as m:
        r = make_arr(m, "sonarr").test_connection()
    assert not r.ok and "too old" in r.message and "Sonarr 4 or newer" in r.message


@pytest.mark.parametrize("suffix", ["/sonarr", "/sonarr/", "/sonarr/api/v3"])
def test_url_base(world, suffix: str) -> None:
    with start_mocks(world, kinds=("sonarr",), url_bases={"sonarr": "/sonarr"}) as m:
        root = f"http://127.0.0.1:{m.port('sonarr')}"
        c = make_arr(m, "sonarr", url=root + suffix)
        assert c.test_connection().ok
        assert len(c.fetch_history()) == 6
        missing = make_arr(m, "sonarr", url=root)
        r = missing.test_connection()
        assert not r.ok and "404" in r.message and "URL base" in r.message


def test_invalid_url_never_raises_in_test_connection(mocks) -> None:
    c = make_arr(mocks, "sonarr", url="ftp://nope")
    r = c.test_connection()
    assert not r.ok and "http" in r.message
    with pytest.raises(ProtocolError):
        c.fetch_history()


def test_connection_refused() -> None:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind
    from arrjanitor.integrations.arr import HistoryCache, SonarrClient

    from .conftest import FAST, no_sleep

    c = SonarrClient(
        ArrInstanceConfig(1, "tv", ArrKind.SONARR, f"http://127.0.0.1:{port}", "k", timeout_s=1),
        history_cache=HistoryCache(enabled=False),
        retry=FAST,
        sleep=no_sleep,
    )
    with pytest.raises(ServiceUnreachableError) as e:
        c.fetch_history()
    assert "cannot connect" in str(e.value)


# ------------------------------------------------------------------------------------------- history
def test_history_mapping_sonarr(mocks) -> None:
    events = make_arr(mocks, "sonarr").fetch_history()
    grabs = [e for e in events if e.event_type is HistoryEventType.GRABBED]
    imports = [e for e in events if e.event_type is HistoryEventType.IMPORTED]
    assert len(grabs) == 3 and len(imports) == 3  # season pack: one record per episode
    h = mocks.world.clients["qbittorrent"].torrents[0].hash
    assert {e.download_id for e in events} == {h}  # uppercase in arr -> lowercase (D16)
    ep_ids = {e.id for e in mocks.world.instances["sonarr"].episodes}
    assert {e.media.media_id for e in imports} == ep_ids
    assert all(e.media.media_type is MediaType.EPISODE for e in events)
    first = min(imports, key=lambda e: e.event_id)
    assert first.imported_path and first.imported_path.startswith("/media/tv/Harbor Lights/Season 1/")
    assert first.dropped_path and first.download_client_name == "Deluge"
    lib = make_arr(mocks, "sonarr").fetch_library()
    by_file = {i.current_file.file_id: i for i in lib.values() if i.current_file}
    assert first.imported_file_id in by_file  # data.fileId (a string in the API) == episodefile.id
    assert by_file[first.imported_file_id].current_file.path == first.imported_path
    assert all(e.imported_file_id is None for e in grabs)
    assert grabs[0].indexer == "MockIndexer (Prowlarr)"
    assert all(e.occurred_at.tzinfo is UTC for e in events)


def test_history_mapping_radarr_upgrade_and_rename() -> None:
    w = MockWorld()
    m = w.add_movie("Film", 2020)
    a = w.add_torrent("deluge", "Film.2020.720p-SYNTH")
    b = w.add_torrent("deluge", "Film.2020.1080p-SYNTH")
    w.grab("radarr", a, m)
    w.import_("radarr", a, m)
    w.grab("radarr", b, m)
    w.import_("radarr", b, m)
    w.rename("radarr", m, "/media/movies/Film (2020)/Film (2020) Bluray-1080p.mkv")
    w.fail_download("radarr", a, m)
    w.ignore_download("radarr", a, m)
    w.import_("radarr", None, m, event_type="movieFolderImported")
    with start_mocks(w, kinds=("radarr",)) as mk:
        events = sorted(make_arr(mk, "radarr").fetch_history(), key=lambda e: e.event_id)
    types = [e.event_type for e in events]
    assert types == [
        HistoryEventType.GRABBED,
        HistoryEventType.IMPORTED,
        HistoryEventType.GRABBED,
        HistoryEventType.FILE_DELETED,
        HistoryEventType.IMPORTED,
        HistoryEventType.FILE_RENAMED,
        HistoryEventType.DOWNLOAD_FAILED,
        HistoryEventType.IGNORED,
        HistoryEventType.FILE_DELETED,
        HistoryEventType.IMPORTED,
    ]
    deleted = events[3]
    assert deleted.delete_reason == "Upgrade" and deleted.download_id is None
    ren = events[5]
    assert ren.renamed_from == "/media/movies/Film (2020)/Film.2020.1080p-SYNTH.mkv"
    assert ren.renamed_to == "/media/movies/Film (2020)/Film (2020) Bluray-1080p.mkv"
    assert events[-1].download_id is None and events[-1].media == MediaRef(1, MediaType.MOVIE, m)


def _big_world(n_records: int) -> MockWorld:
    w = MockWorld()
    s = w.add_series("Big Show")
    eps = w.add_episodes(s, 1, 5)
    i = 0
    while i < n_records:
        h = w.add_torrent("deluge", f"Big.Show.{i}")
        w.grab("sonarr", h, eps[i % 5], at=w.anchor - timedelta(days=30) + timedelta(minutes=10 * i))
        i += 1
    return w


@pytest.mark.parametrize(("n", "page"), [(0, 5), (1, 5), (5, 5), (10, 5), (11, 5), (37, 10), (250, 1000)])
def test_history_pagination_boundaries(n: int, page: int) -> None:
    with start_mocks(_big_world(n), kinds=("sonarr",)) as m:
        c = make_arr(m, "sonarr", page_size=page)
        events = c.fetch_history()
        hist_reqs = [r for r in m.requests("sonarr") if r["path"] == "/api/v3/history"]
    assert sorted(e.event_id for e in events) == sorted(r.id for r in m.world.instances["sonarr"].history)
    assert len(hist_reqs) == max(1, -(-n // page))  # ceil, and one request for an empty history
    q = hist_reqs[0]["query"]
    assert q["sortKey"] == "date" and q["sortDirection"] == "ascending" and q["pageSize"] == str(page)


def test_history_page_ties_on_same_date_are_not_lost() -> None:
    w = MockWorld()
    s = w.add_series("Pack")
    eps = w.add_episodes(s, 1, 24)
    h = w.add_torrent("deluge", "Pack.S01")
    w.grab("sonarr", h, eps)  # 24 records with the identical date
    with start_mocks(w, kinds=("sonarr",)) as m:
        events = make_arr(m, "sonarr", page_size=5).fetch_history()
    assert len(events) == 24


def test_incremental_history_uses_cache_and_detects_changes() -> None:
    from arrjanitor.integrations.arr import HistoryCache

    w = _big_world(40)
    cache = HistoryCache()
    with start_mocks(w, kinds=("sonarr",)) as m:
        c = make_arr(m, "sonarr", cache=cache, page_size=10)
        assert len(c.fetch_history()) == 40
        full_reqs = len(m.requests("sonarr"))
        # new records appear
        world = m.world
        e = world.instances["sonarr"].episodes[0].id
        h = world.add_torrent("deluge", "New.Grab")
        world.grab("sonarr", h, e, at=world.anchor)
        world.import_("sonarr", h, e, at=world.anchor + timedelta(minutes=5))
        c2 = make_arr(m, "sonarr", cache=cache, page_size=10)
        events = c2.fetch_history()
        reqs = m.requests("sonarr")[full_reqs:]
        assert len(events) == 42  # 40 grabs + grab + import
        hist = [r for r in reqs if r["path"] == "/api/v3/history"]
        assert len(hist) == 1 and hist[0]["query"]["sortDirection"] == "descending"
        # nothing new: still one cheap request
        n = len(m.requests("sonarr"))
        assert len(make_arr(m, "sonarr", cache=cache, page_size=10).fetch_history()) == 42
        assert len([r for r in m.requests("sonarr")[n:] if r["path"] == "/api/v3/history"]) == 1
        # a record deleted (housekeeping): count mismatch -> full re-read
        world.instances["sonarr"].history.pop(0)
        n = len(m.requests("sonarr"))
        events = make_arr(m, "sonarr", cache=cache, page_size=10).fetch_history()
        hist = [r for r in m.requests("sonarr")[n:] if r["path"] == "/api/v3/history"]
        assert len(events) == 41
        assert any(r["query"]["sortDirection"] == "ascending" for r in hist)


def test_incremental_full_resync_after_interval() -> None:
    from arrjanitor.integrations.arr import HistoryCache

    cache = HistoryCache(full_sync_every=timedelta(hours=1))
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    with start_mocks(_big_world(3), kinds=("sonarr",)) as m:
        from arrjanitor.integrations.arr import SonarrClient

        from .conftest import FAST, arr_config, no_sleep

        def client() -> SonarrClient:
            return SonarrClient(arr_config(m), history_cache=cache, retry=FAST, sleep=no_sleep, clock=lambda: now[0])

        client().fetch_history()
        now[0] += timedelta(hours=2)
        n = len(m.requests("sonarr"))
        client().fetch_history()
        hist = [r for r in m.requests("sonarr")[n:] if r["path"] == "/api/v3/history"]
        assert hist[0]["query"]["sortDirection"] == "ascending"


def test_cache_key_changes_with_api_key(mocks) -> None:
    from arrjanitor.integrations.arr import HistoryCache

    cache = HistoryCache()
    make_arr(mocks, "sonarr", cache=cache).fetch_history()
    with pytest.raises(AuthenticationError):
        make_arr(mocks, "sonarr", cache=cache, api_key="other").fetch_history()


def test_fetch_history_since(mocks) -> None:
    c = make_arr(mocks, "sonarr", page_size=2)
    events = c.fetch_history()
    cut = sorted(e.occurred_at for e in events)[3]
    since = c.fetch_history_since(cut)
    assert {e.event_id for e in since} == {e.event_id for e in events if e.occurred_at >= cut}


# ---------------------------------------------------------------------------------- library / queue
def test_sonarr_library(world) -> None:
    s2 = world.add_series("No Files")
    e_nofile = world.add_episode(s2, 1, 1, title="Pilot")
    s3 = world.add_series("Multi")
    e1, e2 = world.add_episodes(s3, 1, 2)
    h = world.add_torrent("deluge", "Multi.S01E01E02.mkv")
    world.import_("sonarr", h, [e1, e2])
    with start_mocks(world, kinds=("sonarr",)) as m:
        lib = make_arr(m, "sonarr").fetch_library()
    assert len(lib) == 6
    nf = lib[MediaRef(1, MediaType.EPISODE, e_nofile)]
    assert nf.current_file is None and nf.title == "No Files - S01E01 - Pilot"
    f1 = lib[MediaRef(1, MediaType.EPISODE, e1)].current_file
    f2 = lib[MediaRef(1, MediaType.EPISODE, e2)].current_file
    assert f1 is not None and f1 == f2 and "S01E01E02" in f1.path  # D15 multi-episode file
    hl = [v for v in lib.values() if v.title.startswith("Harbor Lights - S01E01")][0]
    assert hl.current_file and hl.current_file.size_bytes == 100 and hl.current_file.date_added is not None


def test_radarr_library(world) -> None:
    world.add_movie("Wanted", 2025)
    with start_mocks(world, kinds=("radarr",)) as m:
        lib = make_arr(m, "radarr").fetch_library()
    by_title = {v.title: v for v in lib.values()}
    assert by_title["Wanted (2025)"].current_file is None
    f = by_title["Paper Lanterns (2019)"].current_file
    assert f is not None and f.path.startswith("/media/movies/Paper Lanterns (2019)/")


def test_queue_download_ids(world) -> None:
    m_id = world.instances["radarr"].movies[0].id
    world.queue("radarr", "ABCDEF0123456789ABCDEF0123456789ABCDEF01", m_id)
    world.queue("radarr", "1111111111111111111111111111111111111111", None)  # unknown item
    world.queue("radarr", None, m_id)  # e.g. pending usenet item without id
    for i in range(600):  # more than one queue page (500)
        world.queue("radarr", f"{i:040x}", m_id)
    with start_mocks(world, kinds=("radarr",)) as m:
        ids = make_arr(m, "radarr").fetch_queue_download_ids()
        q = [r for r in m.requests("radarr") if r["path"] == "/api/v3/queue"]
    assert "abcdef0123456789abcdef0123456789abcdef01" in ids
    assert "1111111111111111111111111111111111111111" in ids
    assert len(ids) == 602 and len(q) == 2
    assert q[0]["query"]["includeUnknownMovieItems"] == "true"


def test_snapshot(mocks) -> None:
    snap = make_arr(mocks, "sonarr").snapshot()
    assert snap.instance_id == 1 and snap.name == "sonarr" and len(snap.events) == 6 and len(snap.library) == 3
    assert snap.fetched_at.tzinfo is UTC


# ------------------------------------------------------------------------------------------- faults
def test_5xx_retried_then_succeeds(mocks) -> None:
    from .conftest import SLEEPS

    SLEEPS.clear()
    mocks.set_fault("sonarr", "http500", ["/api/v3/history"], count=2)
    assert len(make_arr(mocks, "sonarr").fetch_history()) == 6
    assert len(SLEEPS) == 2


def test_5xx_persistent_is_protocol_error(mocks) -> None:
    mocks.set_fault("sonarr", "http500", ["/api/v3/series"])
    with pytest.raises(ProtocolError) as e:
        make_arr(mocks, "sonarr").fetch_library()
    assert "HTTP 500" in str(e.value)


def test_timeout_is_unreachable(mocks) -> None:
    mocks.set_fault("radarr", "timeout", ["/api/v3/movie"], delay_s=1.0)
    with pytest.raises(ServiceUnreachableError) as e:
        make_arr(mocks, "radarr", timeout_s=0.2).fetch_library()
    assert "timed out" in str(e.value)


def test_bad_json(mocks) -> None:
    mocks.set_fault("radarr", "bad_json", ["/api/v3/history"])
    with pytest.raises(ProtocolError) as e:
        make_arr(mocks, "radarr").fetch_history()
    assert "invalid JSON" in str(e.value)


def test_auth_fault_mid_scan(mocks) -> None:
    mocks.set_fault("sonarr", "auth", ["/api/v3/episodefile"])
    with pytest.raises(AuthenticationError):
        make_arr(mocks, "sonarr").snapshot()


def test_html_page_instead_of_api(world) -> None:
    """A reverse proxy / login page answering 200 text/html must not be parsed as data."""
    import httpx

    from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind
    from arrjanitor.integrations.arr import HistoryCache, SonarrClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html="<html>login</html>")

    c = SonarrClient(
        ArrInstanceConfig(1, "tv", ArrKind.SONARR, "http://127.0.0.1:1", "k"),
        history_cache=HistoryCache(enabled=False),
        transport=httpx.MockTransport(handler),
    )
    r = c.test_connection()
    assert not r.ok and "HTML" in r.message


def test_unstable_paging_detected() -> None:
    """If records vanish/duplicate across pages (deletion while paging), the read fails instead of
    silently returning an incomplete history (which could make a re-imported torrent look superseded)."""
    import httpx

    from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind
    from arrjanitor.integrations.arr import HistoryCache, SonarrClient

    def rec(i: int) -> dict:
        return {
            "id": i,
            "episodeId": 1,
            "seriesId": 1,
            "eventType": "grabbed",
            "date": "2026-12-01T00:00:00Z",
            "downloadId": "AA",
            "data": {},
        }

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        # page 2 repeats id 2 (a deletion shifted the offsets): 4 unique ids for totalRecords 5
        records = [rec(1), rec(2)] if page == 1 else [rec(2), rec(3)] if page == 2 else [rec(5)]
        return httpx.Response(200, json={"page": page, "pageSize": 2, "totalRecords": 5, "records": records})

    c = SonarrClient(
        ArrInstanceConfig(1, "tv", ArrKind.SONARR, "http://127.0.0.1:1", "k"),
        history_cache=HistoryCache(enabled=False),
        transport=httpx.MockTransport(handler),
        history_page_size=2,
    )
    with pytest.raises(ProtocolError) as e:
        c.fetch_history()
    assert "changed while" in str(e.value)


def test_large_history_is_feasible() -> None:
    """100k records through an in-process transport: full read, then an incremental read that costs one page."""
    import time

    import httpx

    from arrjanitor.contracts.models import ArrInstanceConfig, ArrKind
    from arrjanitor.integrations.arr import HistoryCache, SonarrClient

    n = 100_000
    base = datetime(2020, 1, 1, tzinfo=UTC)
    calls = []

    def rec(i: int) -> dict:
        return {
            "episodeId": 1 + i % 5000,
            "seriesId": 1,
            "sourceTitle": "X",
            "date": (base + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "downloadId": f"{i:040X}",
            "eventType": "grabbed" if i % 2 else "downloadFolderImported",
            "data": {"importedPath": f"/tv/{i}.mkv", "droppedPath": f"/dl/{i}.mkv", "size": "1"},
            "id": i + 1,
        }

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.params
        page, size = int(p["page"]), int(p["pageSize"])
        calls.append(p["sortDirection"])
        idx = range((page - 1) * size, min(n, page * size))
        if p["sortDirection"] == "descending":
            idx = range(n - 1 - (page - 1) * size, max(-1, n - 1 - page * size), -1)
        return httpx.Response(
            200, json={"page": page, "pageSize": size, "totalRecords": n, "records": [rec(i) for i in idx]}
        )

    cache = HistoryCache()
    cfg = ArrInstanceConfig(1, "tv", ArrKind.SONARR, "http://127.0.0.1:1", "k")
    t0 = time.monotonic()
    events = SonarrClient(cfg, history_cache=cache, transport=httpx.MockTransport(handler)).fetch_history()
    full_s = time.monotonic() - t0
    assert len(events) == n and calls.count("ascending") == 100
    calls.clear()
    events = SonarrClient(cfg, history_cache=cache, transport=httpx.MockTransport(handler)).fetch_history()
    assert len(events) == n and calls == ["descending"]
    assert full_s < 60
