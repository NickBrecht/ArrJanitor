"""Round 2: history full-read robustness (unstable same-date order, inserts/deletes while paging), download
clients at real scale (~3,600 torrents) with two-phase file fetching, Transmission JSON-RPC 2.0 detection."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor.contracts.download_client import DownloadClientAdapter
from arrjanitor.contracts.errors import ProtocolError
from arrjanitor.integrations.arr.base import covering_page, tie_groups
from arrjanitor_mocks import MockWorld

from .conftest import make_arr, make_client

PAGE = 50


# ------------------------------------------------------------------------------------------ helpers
def tie_world(groups: int = 12, per_group: int = 37) -> MockWorld:
    """Sonarr history made of ``groups`` same-second season-pack grabs of ``per_group`` episodes each, so with
    pages of 50 nearly every page boundary cuts through a group of identical dates."""
    w = MockWorld()
    s = w.add_series("Tide Tables", year=2025)
    eps = w.add_episodes(s, 1, per_group)
    for g in range(groups):
        h = w.add_torrent("deluge", f"Tide.Tables.S01.Pack{g}.1080p-SYNTH")
        w.grab("sonarr", h, eps, at=w.anchor - timedelta(days=groups - g))
    return w


def world_ids(mocks, name: str = "sonarr") -> set[int]:  # noqa: ANN001
    return {r.id for r in mocks.world.instances[name].history}


def history_requests(mocks, name: str = "sonarr") -> list[dict]:  # noqa: ANN001
    return [r for r in mocks.requests(name) if r["path"].endswith("/api/v3/history")]


# --------------------------------------------------------------------------------- pure window helpers
def test_covering_page_contains_range() -> None:
    for start, end in [(0, 1), (40, 60), (13, 87), (990, 1010), (4999, 5037), (123_456, 123_500)]:
        page, size = covering_page(start, end, cap=4000)  # type: ignore[misc]
        lo = (page - 1) * size
        assert lo <= start and end <= lo + size, (start, end, page, size)
        assert size >= end - start
    assert covering_page(10, 10, cap=100) is None


def test_tie_groups_merge_across_full_pages() -> None:
    from datetime import UTC, datetime

    from arrjanitor.integrations.arr.base import _PageInfo

    d1, d2, d3 = (datetime(2026, 1, i, tzinfo=UTC) for i in (1, 2, 3))
    pages = [
        _PageInfo(count=10, first=d1, last=d2, lead=3, trail=4),
        _PageInfo(count=10, first=d2, last=d2, lead=10, trail=10),  # all one date
        _PageInfo(count=10, first=d2, last=d3, lead=2, trail=1),
        _PageInfo(count=5, first=d1, last=d3, lead=1, trail=5),  # boundary 2|3 not a tie (d3 != d1)
    ]
    assert tie_groups(pages, 10) == [(6, 22)]


# ------------------------------------------------------------------------------- history robustness
def test_unstable_tie_order_is_repaired(mocks) -> None:
    mocks.load(tie_world())
    mocks.set_fault("sonarr", "shuffle_ties", ["/api/v3/history"])  # every request, own random order
    client = make_arr(mocks, page_size=PAGE)
    events = client.fetch_history()
    assert {e.event_id for e in events} == world_ids(mocks)
    pages = -(-len(world_ids(mocks)) // PAGE)
    # repaired with targeted window reads, not by re-reading everything
    assert pages < len(history_requests(mocks)) < 3 * pages


def test_unstable_tie_order_without_fault_needs_no_repair(mocks) -> None:
    mocks.load(tie_world())
    events = make_arr(mocks, page_size=PAGE).fetch_history()
    assert {e.event_id for e in events} == world_ids(mocks)
    assert len(history_requests(mocks)) == -(-len(world_ids(mocks)) // PAGE)


def test_shuffled_ties_many_seeds(mocks) -> None:
    """Different shuffles: the read is always complete (or would raise), never silently short."""
    for groups, per in ((3, 120), (20, 7), (8, 51)):
        mocks.load(tie_world(groups, per))
        mocks.set_fault("sonarr", "shuffle_ties", ["/api/v3/history"])
        events = make_arr(mocks, page_size=PAGE).fetch_history()
        assert {e.event_id for e in events} == world_ids(mocks)


def test_records_inserted_mid_pagination_are_read(mocks) -> None:
    mocks.load(tie_world())
    before = world_ids(mocks)
    mocks.set_fault("sonarr", "insert_history", ["/api/v3/history"], after=2, count=3)
    events = make_arr(mocks, page_size=PAGE).fetch_history()
    after = world_ids(mocks)
    assert len(after) == len(before) + 3
    assert {e.event_id for e in events} == after  # appended records land on later pages


def test_inserts_and_shuffled_ties_together(mocks) -> None:
    mocks.load(tie_world())
    mocks.set_fault("sonarr", "shuffle_ties", ["/api/v3/history"])
    client = make_arr(mocks, page_size=PAGE)
    client.fetch_history()  # warm: shuffle fault keeps going
    mocks.set_fault("sonarr", "insert_history", ["/api/v3/history"], after=1, count=2)
    events = client.fetch_history()
    assert {e.event_id for e in events} == world_ids(mocks)


def test_delete_while_paging_retries_then_succeeds(mocks) -> None:
    mocks.load(tie_world())
    mocks.set_fault("sonarr", "delete_history", ["/api/v3/history"], after=2, count=1)
    events = make_arr(mocks, page_size=PAGE).fetch_history()
    assert {e.event_id for e in events} == world_ids(mocks)


def test_deletes_on_every_page_fail_instead_of_returning_partial(mocks) -> None:
    mocks.load(tie_world())
    mocks.set_fault("sonarr", "delete_history", ["/api/v3/history"], after=1)
    with pytest.raises(ProtocolError, match="changed while it was being read"):
        make_arr(mocks, page_size=PAGE).fetch_history()


# ------------------------------------------------------------------------------- download-client scale
def big_world(client: str, n: int = 3600) -> MockWorld:
    w = MockWorld()
    for i in range(n):
        w.add_torrent(
            client,
            f"Big.Show.S{i // 100:02d}E{i % 100:02d}.1080p-SYNTH",
            files=[(f"Big.Show.S{i // 100:02d}E{i % 100:02d}.mkv", 1_000 + i), ("sample.mkv", 10)],
            trackers=["https://tracker.example.org/announce/0123456789abcdef0123456789abcdef"],
        )
    return w


def test_deluge_3600_torrents_one_listing_call_and_chunked_files(mocks) -> None:
    w = big_world("deluge")
    w.clients["deluge"].max_heavy_torrents = 100  # the real daemon chokes on files for everything
    mocks.load(w)
    d = make_client(mocks, "deluge")
    assert isinstance(d, DownloadClientAdapter)
    ts = d.list_torrents()
    assert len(ts) == 3600 and all(t.files is None and t.trackers == ("https://tracker.example.org",) for t in ts)
    status = [r for r in mocks.requests("deluge") if r["rpc"] == "core.get_torrents_status"]
    assert len(status) == 1 and status[0]["ids"] is None and "files" not in status[0]["keys"]
    hashes = [t.hash for t in ts[:450]]
    files = d.fetch_files(hashes)
    assert set(files) == set(hashes)
    one = files[hashes[7]]
    assert one.files == ("Big.Show.S00E07.1080p-SYNTH/Big.Show.S00E07.mkv", "Big.Show.S00E07.1080p-SYNTH/sample.mkv")
    assert one.sizes == (1_007, 10)
    file_calls = [r for r in mocks.requests("deluge") if r["rpc"] == "core.get_torrents_status"][1:]
    assert len(file_calls) == 5 and all(r["keys"] == ["files"] and r["ids"] <= 100 for r in file_calls)


def test_deluge_fetch_files_failure_is_all_or_nothing(mocks) -> None:
    w = big_world("deluge", 120)
    w.clients["deluge"].max_heavy_torrents = 50  # every chunk of 100 now fails
    mocks.load(w)
    d = make_client(mocks, "deluge")
    hashes = [t.hash for t in d.list_torrents()]
    with pytest.raises(ProtocolError):
        d.fetch_files(hashes)


def test_qbittorrent_3600_torrents_one_listing_request(mocks) -> None:
    mocks.load(big_world("qbittorrent"))
    q = make_client(mocks, "qbittorrent")
    ts = q.list_torrents()
    assert len(ts) == 3600 and all(t.trackers == ("https://tracker.example.org",) and t.files is None for t in ts)
    api = [r["path"] for r in mocks.requests("qbittorrent") if not r["path"].endswith("/auth/login")]
    assert api == ["/api/v2/sync/maindata"]
    files = q.fetch_files([t.hash for t in ts[:3]])
    assert [len(f.files) for f in files.values()] == [2, 2, 2]


def test_qbittorrent_without_tracker_map_falls_back_per_torrent(mocks, world) -> None:  # noqa: ANN001
    world.clients["qbittorrent"].sync_trackers = False
    mocks.load(world)
    ts = make_client(mocks, "qbittorrent").list_torrents()
    assert all(t.trackers == ("https://tracker.example.org",) for t in ts)
    per = [r for r in mocks.requests("qbittorrent") if r["path"] == "/api/v2/torrents/trackers"]
    assert len(per) == len(ts)


def test_transmission_3600_torrents_one_listing_call_and_chunked_files(mocks) -> None:
    mocks.load(big_world("transmission"))
    t = make_client(mocks, "transmission")
    assert t.test_connection().ok  # session-id handshake (409) done before counting
    skip = len(mocks.requests("transmission"))
    ts = t.list_torrents()
    assert len(ts) == 3600 and all(x.files is None and x.trackers == ("https://tracker.example.org",) for x in ts)
    gets = [r for r in mocks.requests("transmission")[skip:] if r["rpc"] == "torrent-get"]
    assert len(gets) == 1 and gets[0]["ids"] is None and "files" not in gets[0]["fields"]
    files = t.fetch_files([x.hash for x in ts[:250]])
    assert len(files) == 250
    gets = [r for r in mocks.requests("transmission")[skip:] if r["rpc"] == "torrent-get"][1:]
    assert [r["ids"] for r in gets] == [100, 100, 50] and all(r["fields"] == ["hashString", "files"] for r in gets)


# ------------------------------------------------------------------------------- Transmission 4.1 dialect
def test_transmission_jsonrpc2_only_is_reported_clearly(mocks, world) -> None:  # noqa: ANN001
    world.clients["transmission"].rpc_dialect = "jsonrpc2_only"
    mocks.load(world)
    t = make_client(mocks, "transmission")
    r = t.test_connection()
    assert not r.ok and "JSON-RPC 2.0" in r.message
    with pytest.raises(ProtocolError, match="JSON-RPC 2.0"):
        t.list_torrents()
    assert mocks.calls("transmission") == []


# ------------------------------------------------------------------------------- fetch_files failure modes
@pytest.mark.parametrize("name", ["deluge", "qbittorrent", "transmission"])
def test_listing_makes_no_file_requests(mocks, name: str) -> None:
    c = make_client(mocks, name)
    ts = c.list_torrents()
    assert ts and all(t.files is None and t.file_sizes is None for t in ts)
    assert mocks.file_requests(name) == []
    got = c.fetch_files([t.hash for t in ts])
    assert set(got) == {t.hash for t in ts} and mocks.file_requests(name)
    for f in got.values():
        assert len(f.files) == len(f.sizes) and all(not p.startswith("/") for p in f.files)
    assert c.fetch_files([]) == {}


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("deluge", "core.get_torrents_status"),
        ("qbittorrent", "/api/v2/torrents/files"),
        ("transmission", "torrent-get"),
    ],
)
@pytest.mark.parametrize("mode", ["http500", "bad_json", "auth"])
def test_fetch_files_failure_raises_for_whole_call(mocks, name: str, path: str, mode: str) -> None:
    from arrjanitor.contracts.errors import IntegrationError

    w = big_world(name, 150)
    mocks.load(w)
    c = make_client(mocks, name)
    hashes = [t.hash for t in c.list_torrents()]
    # let the first file request through, fail a later one: no partial dict may come back
    mocks.set_fault(name, mode, [path], after=1)
    with pytest.raises(IntegrationError):
        c.fetch_files(hashes)


def test_fetch_files_hashes_normalised_and_deduplicated(mocks) -> None:
    c = make_client(mocks, "deluge")
    h = c.list_torrents()[0].hash
    got = c.fetch_files([h.upper(), f" {h} ", h])
    assert list(got) == [h]
    calls = [r for r in mocks.file_requests("deluge")]
    assert len(calls) == 1 and calls[0]["ids"] == 1


# ------------------------------------------------------------------------------- history persistence
class Store:
    def __init__(self) -> None:
        self.blobs: dict[int, bytes] = {}
        self.saves = 0
        self.fail_save = False

    def load(self, instance_id: int) -> bytes | None:
        return self.blobs.get(instance_id)

    def save(self, instance_id: int, blob: bytes) -> None:
        if self.fail_save:
            raise RuntimeError("db down")
        self.saves += 1
        self.blobs[instance_id] = bytes(blob)


def restart_client(mocks, store, **over):  # noqa: ANN001, ANN003, ANN201
    """A fresh client with an empty in-process cache = the state after a process restart."""
    from arrjanitor.integrations.arr import HistoryCache, SonarrClient

    from .conftest import FAST, arr_config, no_sleep

    return SonarrClient(
        arr_config(mocks, "sonarr", **over),
        history_cache=HistoryCache(),
        retry=FAST,
        sleep=no_sleep,
        history_page_size=PAGE,
        history_store=store,
    )


def test_history_state_survives_restart(mocks) -> None:
    from arrjanitor.contracts.history_store import HistoryStateStore

    mocks.load(tie_world())
    store = Store()
    assert isinstance(store, HistoryStateStore)
    first = restart_client(mocks, store).fetch_history()
    assert store.saves == 1 and len(store.blobs[1]) < 50_000
    full_reads = len(history_requests(mocks))
    w = mocks.world
    h = w.add_torrent("deluge", "Tide.Tables.S01E01.REPACK-SYNTH.mkv")
    w.grab("sonarr", h, w.instances["sonarr"].episodes[0].id, at=w.anchor + timedelta(minutes=1))
    mocks.set_world(w)
    second = restart_client(mocks, store).fetch_history()  # "after restart": empty process cache
    assert {e.event_id for e in second} == world_ids(mocks)
    assert len(second) == len(first) + 1
    assert len(history_requests(mocks)) - full_reads <= 3  # incremental, not another full read
    assert store.saves == 2
    by_id = {e.event_id: e for e in first}
    assert all(by_id[e.event_id] == e for e in second if e.event_id in by_id)  # round-trips exactly


def test_history_blob_ignored_when_config_changes(mocks) -> None:
    mocks.load(tie_world())
    store = Store()
    restart_client(mocks, store).fetch_history()
    n = len(history_requests(mocks))
    # same instance id, different URL (e.g. the user pointed it elsewhere): blob must not be reused
    url = mocks.url("sonarr").replace("127.0.0.1", "localhost")
    restart_client(mocks, store, url=url).fetch_history()
    assert len(history_requests(mocks)) - n >= -(-len(world_ids(mocks)) // PAGE)  # a full read


@pytest.mark.parametrize("blob", [b"", b"garbage", b"x\x9c\x03\x00\x00\x00\x00\x01"])
def test_corrupt_history_blob_means_full_read(mocks, blob: bytes) -> None:
    mocks.load(tie_world())
    store = Store()
    store.blobs[1] = blob
    events = restart_client(mocks, store).fetch_history()
    assert {e.event_id for e in events} == world_ids(mocks)
    assert store.blobs[1] != blob  # replaced by a good one


def test_wrong_blob_version_ignored(mocks) -> None:
    import json
    import zlib

    mocks.load(tie_world())
    store = Store()
    restart_client(mocks, store).fetch_history()
    doc = json.loads(zlib.decompress(store.blobs[1]))
    doc["v"] = 99
    store.blobs[1] = zlib.compress(json.dumps(doc).encode())
    n = len(history_requests(mocks))
    restart_client(mocks, store).fetch_history()
    assert len(history_requests(mocks)) - n >= -(-len(world_ids(mocks)) // PAGE)


def test_store_save_failure_does_not_fail_the_read(mocks) -> None:
    mocks.load(tie_world())
    store = Store()
    store.fail_save = True
    events = restart_client(mocks, store).fetch_history()
    assert {e.event_id for e in events} == world_ids(mocks)


def test_inconsistent_read_is_never_saved(mocks) -> None:
    mocks.load(tie_world())
    store = Store()
    mocks.set_fault("sonarr", "delete_history", ["/api/v3/history"], after=1)
    with pytest.raises(ProtocolError):
        restart_client(mocks, store).fetch_history()
    assert store.blobs == {}


def test_blob_contains_no_secrets(mocks) -> None:
    import zlib

    mocks.load(tie_world())
    store = Store()
    restart_client(mocks, store).fetch_history()
    text = zlib.decompress(store.blobs[1]).decode()
    assert mocks.credentials("sonarr")["api_key"] not in text and "127.0.0.1" not in text


def test_factory_accepts_history_store(mocks) -> None:
    import inspect

    from arrjanitor.integrations.factory import make_arr_client

    from .conftest import arr_config

    assert "history_store" in inspect.signature(make_arr_client).parameters
    store = Store()
    with make_arr_client(arr_config(mocks, "radarr"), history_store=store) as c:  # type: ignore[attr-defined]
        c.fetch_history()
    assert 1 in store.blobs
