"""Round 3: Sonarr library reads only series that could have changed (history, /series fingerprint, periodic)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from arrjanitor.integrations.arr import HistoryCache, SonarrClient
from arrjanitor_mocks import MockWorld

from .conftest import FAST, arr_config, no_sleep

SERIES = 40


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Store:
    def __init__(self) -> None:
        self.blobs: dict[int, bytes] = {}

    def load(self, instance_id: int) -> bytes | None:
        return self.blobs.get(instance_id)

    def save(self, instance_id: int, blob: bytes) -> None:
        self.blobs[instance_id] = bytes(blob)


def lib_world() -> MockWorld:
    w = MockWorld()
    for i in range(SERIES):
        sid = w.add_series(f"Show {i:02d}", year=2020)
        eps = w.add_episodes(sid, 1, 3)
        h = w.add_torrent("deluge", f"Show.{i:02d}.S01.720p-SYNTH", files=[(f"e{n}.mkv", 100 + n) for n in range(3)])
        w.grab("sonarr", h, eps, at=w.anchor - timedelta(days=30))
        for e in eps:
            w.import_("sonarr", h, e, at=w.anchor - timedelta(days=30))
    return w


def client(mocks, *, cache=None, store=None, clock=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return SonarrClient(
        arr_config(mocks, "sonarr"),
        history_cache=cache if cache is not None else HistoryCache(),
        retry=FAST,
        sleep=no_sleep,
        clock=clock or Clock(),
        history_store=store,
        **kw,
    )


def series_reads(mocks) -> list[int]:  # noqa: ANN001
    return [int(r["query"]["seriesId"]) for r in mocks.requests("sonarr") if r["path"].endswith("/api/v3/episodefile")]


def sonarr_requests(mocks) -> int:  # noqa: ANN001
    return len([r for r in mocks.requests("sonarr") if r["path"].startswith("/api/")])


def current(snap, episode_id: int):  # noqa: ANN001, ANN201
    return next(i.current_file for r, i in snap.library.items() if r.media_id == episode_id)


def test_steady_state_reads_no_series(mocks) -> None:
    mocks.load(lib_world())
    c = client(mocks)
    first = c.snapshot()
    assert len(series_reads(mocks)) == SERIES and c.last_library_reads == SERIES
    before = sonarr_requests(mocks)
    second = c.snapshot()
    assert c.last_library_reads == 0 and len(series_reads(mocks)) == SERIES
    # history (1 page) + /series + queue: 3 requests instead of 2 * SERIES + 3
    assert sonarr_requests(mocks) - before == 3
    assert second.library == first.library


def test_upgrade_between_scans_is_seen(mocks) -> None:
    mocks.load(lib_world())
    c = client(mocks)
    c.snapshot()
    w = mocks.world
    ep = w.instances["sonarr"].episodes[3 * 7].id  # a Show 07 episode
    old = next(f for f in w.instances["sonarr"].files if f.id == w.instances["sonarr"].episode(ep).file_id)
    h = w.add_torrent("deluge", "Show.07.S01E01.1080p-SYNTH.mkv")
    w.grab("sonarr", h, ep)
    w.import_("sonarr", h, ep)  # upgrade: new file, episodeFileDeleted + downloadFolderImported records
    mocks.set_world(w)
    n = len(series_reads(mocks))
    snap = c.snapshot()
    assert series_reads(mocks)[n:] == [w.instances["sonarr"].episode(ep).series_id]
    new = current(snap, ep)
    assert new is not None and new.file_id != old.id
    assert new.file_id == w.instances["sonarr"].episode(ep).file_id


def test_in_place_upgrade_same_path_same_size_is_seen_via_history(mocks) -> None:
    """Worst case for the fingerprint: same path, same size, same count. History still forces the re-read."""
    mocks.load(lib_world())
    c = client(mocks)
    c.snapshot()
    w = mocks.world
    arr = w.instances["sonarr"]
    ep = arr.episodes[0].id
    old = next(f for f in arr.files if f.id == arr.episode(ep).file_id)
    h = w.add_torrent("deluge", "Show.00.S01E01.REPACK-SYNTH.mkv")
    w.grab("sonarr", h, ep)
    w.import_("sonarr", h, ep, path=old.path, size=old.size)
    mocks.set_world(w)
    snap = c.snapshot()
    new = current(snap, ep)
    assert new is not None and new.path == old.path and new.file_id != old.id


def test_change_without_history_is_seen_via_fingerprint(mocks) -> None:
    mocks.load(lib_world())
    c = client(mocks)
    c.snapshot()
    w = mocks.world
    arr = w.instances["sonarr"]
    s = arr.series[5]
    s.path = "/media/tv2/" + s.title  # root-folder move: Sonarr writes no history for it
    for f in arr.files:
        if f.series_id == s.id:
            f.path = f.path.replace("/media/tv/", "/media/tv2/")
    mocks.set_world(w)
    n = len(series_reads(mocks))
    snap = c.snapshot()
    assert series_reads(mocks)[n:] == [s.id]
    paths = [i.current_file.path for r, i in snap.library.items() if i.current_file and i.title.startswith(s.title)]
    assert paths and all(p.startswith("/media/tv2/") for p in paths)


def test_periodic_full_refresh(mocks) -> None:
    mocks.load(lib_world())
    clock = Clock()
    c = client(mocks, clock=clock, library_full_refresh=timedelta(hours=6))
    c.snapshot()
    clock.now += timedelta(hours=5)
    c.snapshot()
    assert c.last_library_reads == 0
    clock.now += timedelta(hours=1, seconds=1)
    c.snapshot()
    assert c.last_library_reads == SERIES


def test_full_history_read_means_full_library_read(mocks) -> None:
    mocks.load(lib_world())
    clock = Clock()
    c = client(mocks, clock=clock, library_full_refresh=timedelta(days=30))
    c.snapshot()
    clock.now += timedelta(hours=25)  # history full resync (24 h): the set of new records is unknown
    c.snapshot()
    assert c.last_library_reads == SERIES


def test_new_and_removed_series(mocks) -> None:
    mocks.load(lib_world())
    c = client(mocks)
    c.snapshot()
    w = mocks.world
    arr = w.instances["sonarr"]
    gone = arr.series[0].id
    arr.series = arr.series[1:]
    arr.episodes = [e for e in arr.episodes if e.series_id != gone]
    arr.files = [f for f in arr.files if f.series_id != gone]
    sid = w.add_series("Brand New", year=2026)
    w.add_episodes(sid, 1, 2)
    mocks.set_world(w)
    snap = c.snapshot()
    assert c.last_library_reads == 1
    titles = {i.title.split(" - ")[0] for i in snap.library.values()}
    assert "Brand New" in titles and "Show 00" not in titles


def test_library_without_history_read_is_full(mocks) -> None:
    mocks.load(lib_world())
    c = client(mocks)
    c.snapshot()
    fresh = client(mocks)  # no fetch_history on this instance: changes unknown
    fresh.fetch_library()
    assert fresh.last_library_reads == SERIES


def test_library_state_survives_restart(mocks) -> None:
    mocks.load(lib_world())
    store = Store()
    first = client(mocks, store=store).snapshot()
    w = mocks.world
    ep = w.instances["sonarr"].episodes[3 * 11].id
    h = w.add_torrent("deluge", "Show.11.S01E01.1080p-SYNTH.mkv")
    w.grab("sonarr", h, ep)
    w.import_("sonarr", h, ep)
    mocks.set_world(w)
    restarted = client(mocks, store=store)  # empty in-process cache, blob in the store
    snap = restarted.snapshot()
    assert restarted.last_library_reads == 1
    assert current(snap, ep).file_id == w.instances["sonarr"].episode(ep).file_id
    same = [r for r in first.library if r.media_id != ep]
    assert all(snap.library[r] == first.library[r] for r in same)


def test_concurrent_read_matches_sequential(mocks) -> None:
    mocks.load(lib_world())
    seq = client(mocks, library_concurrency=1).snapshot()
    par = client(mocks, library_concurrency=4).snapshot()
    assert seq.library == par.library and len(par.library) == 3 * SERIES


def test_failed_series_read_fails_the_library(mocks) -> None:
    import pytest

    from arrjanitor.contracts.errors import IntegrationError

    mocks.load(lib_world())
    c = client(mocks)
    mocks.set_fault("sonarr", "http500", ["/api/v3/episodefile"], after=10)
    with pytest.raises(IntegrationError):
        c.snapshot()
    mocks.set_fault("sonarr", None)
    c.snapshot()  # the failed read cached nothing: everything is read again
    assert c.last_library_reads == SERIES
