"""What cross-seed matching needs from the download clients (SPEC 5.6 X3): per file the base name and the exact
size in bytes, for single-file torrents and multi-file packs, in Deluge, qBittorrent and Transmission. Plus the
mock behaviour the cross-seed cases rely on (removal, time passing) and the cross-seed scenarios themselves."""

from __future__ import annotations

import json
import unicodedata
from datetime import timedelta
from typing import Any

import httpx
import pytest

from arrjanitor.contracts.models import ClientKind, DownloadClientConfig
from arrjanitor.integrations.clients import DelugeAdapter, QBittorrentAdapter, TransmissionAdapter
from arrjanitor_mocks import MockWorld, scenario_path, start_mocks
from arrjanitor_mocks.cross_seed_scenarios import CROSS_SEED_SCENARIOS
from arrjanitor_mocks.world import LINK_DIR, QBIT_LINK_DIR, link_dir

from .conftest import FAST, make_arr, make_client, no_sleep

BIG = 5_000_000_001  # above 2**32: no 32-bit truncation anywhere
H = "ab" * 20
CLIENTS = ("deluge", "qbittorrent", "transmission")


def base(path: str) -> str:
    return path.rsplit("/", 1)[-1]


# ------------------------------------------------------------------ real adapters against the mocks
def matrix_world() -> MockWorld:
    """In every client: a single-file torrent, a season pack with nested folders, a sample and small extras, and
    a link-folder cross-seed of the pack with a renamed top folder."""
    w = MockWorld()
    for c in CLIENTS:
        w.add_torrent(c, "Single.Movie.2020.1080p.WEB-DL-GRP.mkv", size=BIG)
        w.add_torrent(
            c,
            "Show.S01.1080p.WEB-DL-GRP",
            files=[
                ("Season 01/Show.S01E01.1080p.WEB-DL-GRP.mkv", 1_234_567_891),
                ("Season 01/Show.S01E02.1080p.WEB-DL-GRP.mkv", 1_234_567_892),
                ("Sample/show.s01e01.sample.mkv", 52_428_801),
                ("Show.S01.1080p.WEB-DL-GRP.nfo", 4_321),
                ("Subs/English.srt", 81_920),
            ],
        )
    return w


@pytest.mark.parametrize("client", CLIENTS)
def test_file_lists_give_base_names_and_exact_sizes(client: str) -> None:
    w = matrix_world()
    pack = w.clients[client].torrents[1].hash
    x = w.add_cross_seed(
        client,
        pack,
        save_path=link_dir("TrackerB", QBIT_LINK_DIR if client == "qbittorrent" else LINK_DIR),
        name="Show S01 1080p WEB-DL-GRP",
    )
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        listed = {t.hash: t for t in ad.list_torrents()}
        files = ad.fetch_files(list(listed))
    single, packed, cross = (files[t.hash] for t in w.clients[client].torrents)
    assert single.files == ("Single.Movie.2020.1080p.WEB-DL-GRP.mkv",) and single.sizes == (BIG,)
    assert packed.files[0] == "Show.S01.1080p.WEB-DL-GRP/Season 01/Show.S01E01.1080p.WEB-DL-GRP.mkv"
    assert packed.sizes == (1_234_567_891, 1_234_567_892, 52_428_801, 4_321, 81_920)
    # the cross-seed: other top folder and save path, same base names and sizes (what X3 matches on)
    assert cross.files[0].startswith("Show S01 1080p WEB-DL-GRP/")
    assert [base(f) for f in cross.files] == [base(f) for f in packed.files] and cross.sizes == packed.sizes
    assert listed[x].save_path.endswith("/cross-seed/linkdir/TrackerB")
    assert listed[x].category == ("cross-seed" if client != "transmission" else None)
    assert listed[w.clients[client].torrents[0].hash].size_bytes == BIG


# ------------------------------------------------------------------ shapes the mocks do not produce
def deluge_with(files: Any) -> DelugeAdapter:
    def respond(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        result = {"core.get_torrents_status": {H: {"files": files}}}.get(body["method"], True)
        return httpx.Response(200, json={"result": result, "error": None, "id": body["id"]})

    cfg = DownloadClientConfig(id=1, name="d", kind=ClientKind.DELUGE, url="http://127.0.0.1:1", password="pw")
    return DelugeAdapter(cfg, transport=httpx.MockTransport(respond), retry=FAST, sleep=no_sleep)


def qbit_with(files: Any) -> QBittorrentAdapter:
    def respond(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.", headers={"set-cookie": "SID=abc; path=/"})
        if path.endswith("/app/webapiVersion"):
            return httpx.Response(200, text="2.11.2")
        if path.endswith("/app/version"):
            return httpx.Response(200, text="v5.0.2")
        if path.endswith("/torrents/files"):
            return httpx.Response(200, json=files)
        return httpx.Response(404)

    cfg = DownloadClientConfig(
        id=2, name="q", kind=ClientKind.QBITTORRENT, url="http://127.0.0.1:1", username="u", password="pw"
    )
    return QBittorrentAdapter(cfg, transport=httpx.MockTransport(respond), retry=FAST, sleep=no_sleep)


def transmission_with(files: Any) -> TransmissionAdapter:
    def respond(req: httpx.Request) -> httpx.Response:
        if req.headers.get("X-Transmission-Session-Id") != "s1":
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "s1"})
        body = json.loads(req.content)
        if body.get("method") == "session-get":
            args: dict[str, Any] = {"rpc-version": 17, "version": "4.0.6"}
        else:
            args = {"torrents": [{"hashString": H, "files": files}]}
        return httpx.Response(200, json={"result": "success", "arguments": args})

    cfg = DownloadClientConfig(
        id=3, name="t", kind=ClientKind.TRANSMISSION, url="http://127.0.0.1:1", username="u", password="pw"
    )
    return TransmissionAdapter(cfg, transport=httpx.MockTransport(respond), retry=FAST, sleep=no_sleep)


def entries(client: str, pairs: list[tuple[Any, Any]]) -> list[dict[str, Any]]:
    name_key, size_key = {"deluge": ("path", "size"), "qbittorrent": ("name", "size")}.get(client, ("name", "length"))
    out = []
    for i, (n, s) in enumerate(pairs):
        e: dict[str, Any] = {name_key: n, size_key: s}
        if client == "deluge":
            e |= {"index": i, "offset": 0}
        elif client == "qbittorrent":
            e |= {"index": i, "progress": 1, "priority": 1, "is_seed": True}
        else:
            e |= {"bytesCompleted": s}
        out.append({k: v for k, v in e.items() if v is not MISSING})
    return out


MISSING = object()
BUILD = {"deluge": deluge_with, "qbittorrent": qbit_with, "transmission": transmission_with}


@pytest.mark.parametrize("client", CLIENTS)
def test_windows_separators_and_unicode_pass_through(client: str) -> None:
    """qBittorrent on Windows reports native separators; names are not Unicode-normalised by the adapter (the
    matcher does NFC + casefold), so an NFD name from a macOS-created torrent arrives byte for byte."""
    nfd = unicodedata.normalize("NFD", "Café.Société.S01E01.mkv")
    got = BUILD[client](entries(client, [("Top\\Season 01\\Ep.S01E01.mkv", BIG), (f"Top/{nfd}", 7)])).fetch_files([H])[
        H
    ]
    assert got.files == ("Top/Season 01/Ep.S01E01.mkv", f"Top/{nfd}") and got.sizes == (BIG, 7)


@pytest.mark.parametrize("client", CLIENTS)
def test_integral_float_and_numeric_string_sizes_are_exact(client: str) -> None:
    got = BUILD[client](entries(client, [("a.mkv", 1.5e9), ("b.mkv", "123")])).fetch_files([H])[H]
    assert got.sizes == (1_500_000_000, 123)


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("bad", [MISSING, None, -1, 1.5, "big", True, [1]], ids=repr)
def test_file_without_exact_size_has_unknown_size(client: str, bad: Any) -> None:
    """A missing size must not become 0 (that would hide a media file as ignorable boilerplate): it is None."""
    got = BUILD[client](entries(client, [("ok.mkv", 10), ("bad.mkv", bad)])).fetch_files([H])[H]
    assert got.files == ("ok.mkv", "bad.mkv") and got.sizes == (10, None) and got.problem is None


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("bad", [MISSING, None, "", 5], ids=repr)
def test_file_without_name_makes_the_list_unusable(client: str, bad: Any) -> None:
    got = BUILD[client](entries(client, [("ok.mkv", 10), (bad, 10)])).fetch_files([H])[H]
    assert got.files == () and got.sizes == () and got.problem and "file 2" in got.problem


# ------------------------------------------------------------------ mock behaviour for the cross-seed cases
@pytest.mark.parametrize("client", CLIENTS)
def test_removed_parent_is_gone_from_the_next_listing(client: str) -> None:
    """D38 driver: a removed torrent disappears from every later listing and file fetch; deleting its data breaks a
    torrent sharing the same path in that client but not a link-folder cross-seed."""
    w = MockWorld()
    a = w.add_torrent(client, "Movie.2019.1080p.WEB-DL-GRP.mkv", size=BIG)
    same_path = w.add_cross_seed(client, a, tracker_host="tracker-c.example.com")
    linked = w.add_cross_seed(client, a, tracker_host="tracker-b.example.net", save_path=link_dir("TrackerB"))
    a_root = "/downloads/complete/Movie.2019.1080p.WEB-DL-GRP.mkv"
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        ad.remove(a, delete_data=True)
        listed = {t.hash: t for t in ad.list_torrents()}
        assert a not in listed and ad.fetch_files([a]) == {}
        assert set(listed) == {same_path, linked}
        assert m.world.clients[client].deleted_data == [a_root]
        assert m.world.torrent(client, same_path).error and not m.world.torrent(client, linked).error


def test_advance_lets_time_pass_for_rules_and_grace() -> None:
    w = MockWorld.from_file(scenario_path("d37_two_cross_seeds_two_trackers"))
    x = w.roles["cross_seed_c"]
    before_secs = w.torrent("deluge", x).seeding_time_s
    before_hist = [r.date for r in w.instances["radarr"].history]
    with start_mocks(w, kinds=("deluge",)) as m:
        r = m.control("deluge", "POST", "/advance", json={"days": 8})
        assert r.status_code == 200
        ad = make_client(m, "deluge")
        t = next(t for t in ad.list_torrents() if t.hash == x)
        assert m.world.anchor == w.anchor
        assert [r.date for r in m.world.instances["radarr"].history] == [d - timedelta(days=8) for d in before_hist]
    assert t.seeding_time == timedelta(seconds=before_secs) + timedelta(days=8)


# ------------------------------------------------------------------ the scenarios
def not_grabbed(w: MockWorld) -> set[str]:
    grabbed = {r.download_id.lower() for a in w.instances.values() for r in a.history if r.download_id}
    return {t.hash for c in w.clients.values() for t in c.torrents} - grabbed


def file_keys(t: Any, min_size: int = 1 << 20) -> set[tuple[str, int]]:
    return {(unicodedata.normalize("NFC", base(f.path)).casefold(), f.size) for f in t.files if f.size >= min_size}


@pytest.mark.parametrize("name", sorted(CROSS_SEED_SCENARIOS))
def test_cross_seed_scenario_shapes(name: str) -> None:
    """Every cross-seed: in a link folder, cross-seed label, its own tracker, no arr history, and its media files
    keyed (base name, size) as the engine keys them."""
    w = MockWorld.from_file(scenario_path(name))
    assert w.roles and w.notes
    xs = [h for role, h in w.roles.items() if role.startswith("cross_seed")]
    assert xs and set(xs) <= not_grabbed(w)
    for h in xs:
        client = next(c for c, s in w.clients.items() if s.torrent(h) is not None)
        t = w.torrent(client, h)
        assert "/cross-seed/linkdir/" in t.save_path and t.label == "cross-seed"
        assert all("tracker-a." not in u for u in t.trackers)
        assert file_keys(t)


def test_d35_pack_cross_seed_matches_current_pack_and_superseded_single() -> None:
    w = MockWorld.from_file(scenario_path("d35_pack_cross_seed_parent_current"))
    x, pack, single = (w.torrent("deluge", w.roles[r]) for r in ("cross_seed", "pack", "single_e03"))
    assert file_keys(x) == file_keys(pack) and file_keys(single) < file_keys(x)
    assert x.name != pack.name


def test_d36_partial_pack_half_matches() -> None:
    w = MockWorld.from_file(scenario_path("d36_pack_cross_seed_partial_match"))
    x = w.torrent("deluge", w.roles["cross_seed_pack"])
    singles = set().union(*(file_keys(w.torrent("deluge", w.roles[f"single_e0{n}"])) for n in (1, 2, 3)))
    assert len(file_keys(x)) == 6 and len(file_keys(x) & singles) == 3


def test_d37_cross_seeds_differ_in_tracker_and_seed_stats() -> None:
    w = MockWorld.from_file(scenario_path("d37_two_cross_seeds_two_trackers"))
    b, c, a = (w.torrent("deluge", w.roles[r]) for r in ("cross_seed_b", "cross_seed_c", "original"))
    assert file_keys(b) == file_keys(c) == file_keys(a)
    assert b.trackers != c.trackers and b.save_path != c.save_path
    assert b.seeding_time_s > 14 * 86400 > c.seeding_time_s and b.ratio > 1.0 > c.ratio
    # c's rule boundary is half a day away from either advance step, never seconds (default rule: 14 days)
    day = 86400
    assert c.seeding_time_s + 7 * day <= 14 * day - day // 2 and c.seeding_time_s + 8 * day >= 14 * day + day // 2
    for days, eligible in ((7, False), (8, True), (9, True)):
        later = w.copy_world().advance(days=days).torrent("deluge", w.roles["cross_seed_c"])
        assert (later.seeding_time_s >= 14 * day) is eligible and later.ratio < 1.0


@pytest.mark.parametrize("case", ["d38_parent_removed_child_waiting", "d40_regrab_same_release"])
def test_stage2_parent_gone_child_stays(case: str) -> None:
    s1 = MockWorld.from_file(scenario_path(f"{case}_stage1"))
    s2 = MockWorld.from_file(scenario_path(f"{case}_stage2"))
    a, x = s1.roles["original"], s1.roles["cross_seed"]
    assert s1.clients["deluge"].torrent(a) and s2.clients["deluge"].torrent(a) is None
    assert s2.torrent("deluge", x).seeding_time_s > s1.torrent("deluge", x).seeding_time_s


def test_d40_regrab_library_size_equals_cross_seed_file() -> None:
    w = MockWorld.from_file(scenario_path("d40_regrab_same_release_stage2"))
    x = w.torrent("deluge", w.roles["cross_seed"])
    with start_mocks(w, kinds=("radarr",)) as m:
        (item,) = make_arr(m, "radarr").snapshot().library.values()
    assert item.current_file is not None and item.current_file.size_bytes == x.size
    assert w.clients["deluge"].torrent(w.roles["regrab"]) is None


def test_d41_absent_parent_still_in_history_and_upgraded() -> None:
    w = MockWorld.from_file(scenario_path("d41_parent_removed_by_hand_then_upgraded_stage2"))
    a, b = w.roles["original"], w.roles["upgrade"]
    with start_mocks(w, kinds=("radarr", "deluge")) as m:
        snap = make_arr(m, "radarr").snapshot()
        listed = {t.hash for t in make_client(m, "deluge").list_torrents()}
    assert a not in listed and b in listed
    assert {e.download_id for e in snap.events} >= {a, b}


def test_d34_cross_client_shape() -> None:
    w = MockWorld.from_file(scenario_path("d34_cross_client"))
    x = w.torrent("qbittorrent", w.roles["cross_seed"])
    a = w.torrent("deluge", w.roles["original"])
    assert x.save_path.startswith(QBIT_LINK_DIR) and x.tags == ["cross-seed"] and file_keys(x) == file_keys(a)


def test_demo_world_cross_seeds() -> None:
    from arrjanitor_mocks.scenarios import BUILD_ONLY

    w = BUILD_ONLY["demo"]()
    linked = [t for c in w.clients.values() for t in c.torrents if "/cross-seed/linkdir/" in t.save_path]
    assert len(linked) == 5 and {t.hash for t in linked} <= not_grabbed(w)
    assert any(t.save_path.startswith(QBIT_LINK_DIR) for t in linked)


def test_scale_world_not_grabbed_share() -> None:
    """Owner shape: ~60 % of torrents not grabbed, a few hundred of them true cross-seeds of grabbed torrents."""
    from arrjanitor_mocks.scenarios import BUILD_ONLY

    w = BUILD_ONLY["scale"]()
    torrents = w.clients["deluge"].torrents
    ng = not_grabbed(w)
    assert 3_600 <= len(torrents) <= 3_800 and 0.57 <= len(ng) / len(torrents) <= 0.62
    grabbed_keys = set().union(*(file_keys(t) for t in torrents if t.hash not in ng))
    crossed = [t for t in torrents if t.hash in ng and file_keys(t) and file_keys(t) <= grabbed_keys]
    assert 300 <= len(crossed) <= 400
    assert all(t.label == "cross-seed" for t in crossed)
    others = [t for t in torrents if t.hash in ng and t.label != "cross-seed"]
    assert not any(file_keys(t) & grabbed_keys for t in others)
