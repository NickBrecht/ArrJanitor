"""Canonical scenario files: in sync with their builders and readable through the real adapters."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from arrjanitor.contracts.models import HistoryEventType
from arrjanitor_mocks import MockWorld, scenario_path, start_mocks
from arrjanitor_mocks.scenarios import SCENARIOS, write_all

from .conftest import make_arr, make_client


def test_files_are_up_to_date(tmp_path: Path) -> None:
    for fresh in write_all(tmp_path):
        committed = scenario_path(fresh.stem)
        assert committed.exists(), f"missing {committed.name}: run python -m arrjanitor_mocks.scenarios"
        assert committed.read_text() == fresh.read_text(), f"{committed.name} is stale: regenerate"


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_load_and_rebase(name: str) -> None:
    w = MockWorld.from_file(scenario_path(name))
    now = datetime(2027, 3, 1, tzinfo=UTC)
    r = w.rebased(now)
    assert r.anchor == now
    for inst_a, inst_b in zip(w.instances.values(), r.instances.values(), strict=True):
        for a, b in zip(inst_a.history, inst_b.history, strict=True):
            assert b.date - a.date == now - w.anchor


def test_d1_through_adapters() -> None:
    w = MockWorld.from_file(scenario_path("d1_movie_upgrade"))
    with start_mocks(w, kinds=("radarr", "deluge")) as m:
        snap = make_arr(m, "radarr").snapshot()
        torrents = make_client(m, "deluge").list_torrents()
    imports = sorted((e for e in snap.events if e.event_type is HistoryEventType.IMPORTED), key=lambda e: e.event_id)
    a, b = (t.hash for t in w.clients["deluge"].torrents)
    assert [e.download_id for e in imports] == [a, b]
    (item,) = snap.library.values()
    assert item.current_file is not None and item.current_file.path == imports[-1].imported_path
    assert {t.hash for t in torrents} == {a, b} and all(t.is_complete for t in torrents)


def test_d2_pack_episode_10_still_from_pack() -> None:
    w = MockWorld.from_file(scenario_path("d2_season_pack"))
    with start_mocks(w, kinds=("sonarr",)) as m:
        snap = make_arr(m, "sonarr").snapshot()
    pack = w.clients["deluge"].torrents[0].hash
    grabs = [e for e in snap.events if e.event_type is HistoryEventType.GRABBED and e.download_id == pack]
    assert len(grabs) == 10
    current = {i.current_file.path for i in snap.library.values() if i.current_file}
    from_pack = {
        e.imported_path for e in snap.events if e.event_type is HistoryEventType.IMPORTED and e.download_id == pack
    }
    assert len(current & from_pack) == 1


def test_d4_queue_and_failed() -> None:
    w = MockWorld.from_file(scenario_path("d4_replacement_not_imported"))
    with start_mocks(w, kinds=("radarr",)) as m:
        snap = make_arr(m, "radarr").snapshot()
    assert len(snap.queue_download_ids) == 2
    assert sum(e.event_type is HistoryEventType.DOWNLOAD_FAILED for e in snap.events) == 1
    assert sum(e.event_type is HistoryEventType.IMPORTED for e in snap.events) == 3


def test_d12_cross_seed_shares_data() -> None:
    w = MockWorld.from_file(scenario_path("d12_cross_seed"))
    with start_mocks(w, kinds=("deluge",)) as m:
        ts = make_client(m, "deluge").list_torrents()
        a, _, x = ts
        files = make_client(m, "deluge").fetch_files([a.hash, x.hash])
    assert a.content_path == x.content_path and files[a.hash] == files[x.hash] and a.hash != x.hash
    assert x.category == "cross-seed" and x.trackers != a.trackers


def test_demo_small_reads_cleanly() -> None:
    w = MockWorld.from_file(scenario_path("demo_small"))
    with start_mocks(w) as m:
        for name in ("sonarr", "radarr"):
            assert make_arr(m, name).snapshot().events
        for name in ("deluge", "qbittorrent", "transmission"):
            assert make_client(m, name).list_torrents()


def test_builtin_demo_world_reads_cleanly_through_every_client() -> None:
    """The realistic demo (walk-through world) is deterministic and every client can read it."""
    from arrjanitor.contracts.models import MediaServerConfig, MediaServerKind
    from arrjanitor.integrations.media import PlexClient
    from arrjanitor_mocks.scenarios import BUILD_ONLY

    w = BUILD_ONLY["demo"]()
    assert w.to_json() == BUILD_ONLY["demo"]().to_json()
    with start_mocks(w) as m:
        for name in ("sonarr", "radarr"):
            snap = make_arr(m, name).snapshot()
            assert snap.events and snap.library
        total = 0
        for name, c in w.clients.items():
            ad = make_client(m, name)
            ts = ad.list_torrents()
            assert len(ts) == len(c.torrents)
            files = ad.fetch_files([t.hash for t in ts[:100]])
            assert len(files) == min(100, len(ts))
            total += len(ts)
        assert total >= 200
        token = m.credentials("plex")["token"]
        with PlexClient(MediaServerConfig(1, "plex", MediaServerKind.PLEX, m.url("plex"), token)) as p:
            assert p.list_files()


def test_builtin_scale_world_shape() -> None:
    from arrjanitor_mocks.scenarios import BUILD_ONLY

    w = BUILD_ONLY["scale"]()
    torrents = sum(len(c.torrents) for c in w.clients.values())
    assert 3_500 <= torrents <= 4_000
    assert len(w.instances["sonarr"].history) > 40_000
    assert sum(len(s.items) for s in w.plex[0].sections) > 15_000


@pytest.mark.parametrize("variant", ["d28_inplace_upgrade_plex_rescanned", "d29_inplace_upgrade_plex_stale"])
def test_inplace_upgrade_scenarios(variant: str) -> None:
    """Same library path for old and new file; Plex lists the path with the new (rescanned) or old (stale) size."""
    from arrjanitor.contracts.models import HistoryEventType, MediaServerConfig, MediaServerKind
    from arrjanitor.integrations.media import PlexClient

    w = MockWorld.from_file(scenario_path(variant))
    gb = 1_000_000_000
    with start_mocks(w) as m:
        for name in ("radarr", "sonarr"):
            snap = make_arr(m, name).snapshot()
            imports = sorted(
                (e for e in snap.events if e.event_type is HistoryEventType.IMPORTED), key=lambda e: e.occurred_at
            )
            old, new = imports
            assert old.imported_path == new.imported_path  # in place
            assert old.imported_file_id != new.imported_file_id
            (item,) = snap.library.values()
            assert item.current_file.path == new.imported_path and item.current_file.file_id == new.imported_file_id
            assert item.current_file.size_bytes == 6 * gb
            deleted = [e for e in snap.events if e.event_type is HistoryEventType.FILE_DELETED]
            assert [e.delete_reason for e in deleted] == ["Upgrade"]
        token = m.credentials("plex")["token"]
        with PlexClient(MediaServerConfig(1, "plex", MediaServerKind.PLEX, m.url("plex"), token)) as p:
            listing = p.list_files()
    assert sorted(f.path for f in listing) == [
        "/data/movies/Quiet Harbor (2021)/Quiet Harbor (2021).mkv",
        "/data/tv/Lantern Street/Season 01/Lantern Street - S01E01.mkv",
    ]
    assert {f.size_bytes for f in listing} == {6 * gb if "rescanned" in variant else 3 * gb}


def test_d33_inplace_pack_one_episode_not_rescanned() -> None:
    from arrjanitor.contracts.models import MediaServerConfig, MediaServerKind
    from arrjanitor.integrations.media import PlexClient

    w = MockWorld.from_file(scenario_path("d33_inplace_pack_one_not_rescanned"))
    gb = 1_000_000_000
    with start_mocks(w) as m:
        snap = make_arr(m, "sonarr").snapshot()
        current = sorted((i.current_file.path, i.current_file.size_bytes) for i in snap.library.values())
        token = m.credentials("plex")["token"]
        with PlexClient(MediaServerConfig(1, "plex", MediaServerKind.PLEX, m.url("plex"), token)) as p:
            listing = sorted((f.path.replace("/data/tv", "/media/tv"), f.size_bytes) for f in p.list_files())
    assert [p for p, _ in current] == [p for p, _ in listing]  # same paths: all four replaced in place
    assert all(s == 3 * gb for _, s in current)
    assert [s for _, s in listing] == [3 * gb, 3 * gb, 3 * gb, 2 * gb]
