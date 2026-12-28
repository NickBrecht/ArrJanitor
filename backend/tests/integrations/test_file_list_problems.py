"""Bad file-list data stays on its torrent (SPEC 4.4): a file without a usable size keeps its name with size None;
a file without a name, or no list at all, makes that torrent's list unusable (``TorrentFiles.problem``). The rest
of the client is read normally, one warning per torrent names the hash and the file index, never the file name.

Through-the-engine tests feed adapter output to the real engine (as the runner does) and check the protective
handling: an unknown size never counts as a match or proof nor as ignorable boilerplate; an unusable list never
deletes its own data (FILE_LIST_UNUSABLE).
"""

from __future__ import annotations

import dataclasses
import logging
from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.models import (
    ClientSnapshot,
    CrossSeedInput,
    Policy,
    ReasonCode,
    Rule,
    RuleAction,
    ScanSnapshot,
    SeedRequirement,
)
from arrjanitor_mocks import MockWorld, start_mocks
from arrjanitor_mocks.cross_seed_scenarios import _single_movie
from arrjanitor_mocks.world import QBIT_LINK_DIR, link_dir

from .conftest import make_arr, make_client

CLIENTS = ("deluge", "qbittorrent", "transmission")
CLIENT_IDS = {"deluge": 1, "qbittorrent": 2, "transmission": 3}
SIZE_FAULTS = ("missing_size", "negative_size", "text_size")
LIST_FAULTS = ("missing_name", "not_a_list")
SECRET_NAME = "Very.Private.Name.2020.mkv"
DAY = timedelta(days=1)


def two_torrent_world(client: str) -> tuple[MockWorld, str, str]:
    w = MockWorld()
    bad = w.add_torrent(client, "Pack.S01.1080p-GRP", files=[("E01.mkv", 2_000_000_001), (SECRET_NAME, 3_000_000_002)])
    good = w.add_torrent(client, "Good.Movie.2021.1080p-GRP.mkv", size=4_000_000_003)
    return w, bad, good


# ------------------------------------------------------------------------------------------- adapters
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("fault", SIZE_FAULTS)
def test_bad_size_is_unknown_on_that_file_only(client: str, fault: str, caplog: pytest.LogCaptureFixture) -> None:
    w, bad, good = two_torrent_world(client)
    w.break_file_list(client, bad, fault, index=1)  # type: ignore[arg-type]
    with start_mocks(w, kinds=(client,)) as m, caplog.at_level(logging.WARNING):
        ad = make_client(m, client)
        assert {t.hash for t in ad.list_torrents()} == {bad, good}  # listing unaffected
        got = ad.fetch_files([bad, good])
    assert got[bad].files == ("Pack.S01.1080p-GRP/E01.mkv", f"Pack.S01.1080p-GRP/{SECRET_NAME}")
    assert got[bad].sizes == (2_000_000_001, None) and got[bad].problem is None
    assert got[good].sizes == (4_000_000_003,) and got[good].problem is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and bad in warnings[0] and "file 2" in warnings[0]
    assert SECRET_NAME not in caplog.text


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("fault", LIST_FAULTS)
def test_unusable_list_is_a_problem_on_that_torrent_only(
    client: str, fault: str, caplog: pytest.LogCaptureFixture
) -> None:
    w, bad, good = two_torrent_world(client)
    w.break_file_list(client, bad, fault, index=1)  # type: ignore[arg-type]
    with start_mocks(w, kinds=(client,)) as m, caplog.at_level(logging.WARNING):
        got = make_client(m, client).fetch_files([bad, good])
    assert got[bad].files == () and got[bad].sizes == () and got[bad].problem
    assert ("file 2" in got[bad].problem) is (fault == "missing_name")
    assert got[good].files == ("Good.Movie.2021.1080p-GRP.mkv",) and got[good].problem is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and bad in warnings[0]
    assert SECRET_NAME not in caplog.text and SECRET_NAME not in got[bad].problem


@pytest.mark.parametrize("client", CLIENTS)
def test_break_files_control_endpoint(client: str) -> None:
    w, bad, _ = two_torrent_world(client)
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        r = m.control(client, "POST", "/break_files", json={"hash": bad, "fault": "missing_size", "index": 0})
        assert r.status_code == 200
        assert ad.fetch_files([bad])[bad].sizes == (None, 3_000_000_002)
        m.control(client, "POST", "/break_files", json={"hash": bad, "fault": None})
        assert ad.fetch_files([bad])[bad].sizes == (2_000_000_001, 3_000_000_002)
        assert m.control(client, "POST", "/break_files", json={"hash": "0" * 40}).status_code == 404


# --------------------------------------------------------------------------------- through the engine
POLICY_RULE = Rule(
    id=1,
    name="Default",
    is_default=True,
    priority=1000,
    tracker_patterns=(),
    min_seed_time=14 * DAY,
    min_ratio=1.0,
    seed_requirement=SeedRequirement.ANY,
    grace=timedelta(hours=96),
    action=RuleAction.REMOVE_WITH_DATA,
)


def run_engine(w: MockWorld, *, clean_cross_seeds: bool) -> tuple[dict, dict]:
    """Mocks -> real adapters -> snapshot (file lists applied as the runner does) -> detect + evaluate."""
    kinds = ("radarr", *w.clients)
    with start_mocks(w, kinds=kinds) as m:
        arr = make_arr(m, "radarr").snapshot()
        clients = []
        for name in w.clients:
            ad = make_client(m, name, id=CLIENT_IDS[name])
            ts = ad.list_torrents()
            got = ad.fetch_files([t.hash for t in ts])
            ts = [
                dataclasses.replace(t, files=got[t.hash].files, file_sizes=got[t.hash].sizes)
                if got[t.hash].problem is None
                else dataclasses.replace(t, files=(), file_sizes=(), file_list_problem=got[t.hash].problem)
                for t in ts
            ]
            clients.append(ClientSnapshot(CLIENT_IDS[name], ad.kind, name, w.anchor, tuple(ts)))
    snap = ScanSnapshot(
        arr=(arr,),
        clients=tuple(clients),
        cross_seeds=CrossSeedInput(file_lists_complete=True) if clean_cross_seeds else None,
    )
    policy = Policy(rules=(POLICY_RULE,), exclusions=(), clean_cross_seeds=clean_cross_seeds)
    assessments = engine.detect(snap, w.anchor)
    decisions = engine.evaluate(assessments, snap, policy, w.anchor)
    return {a.key[1]: a for a in assessments}, {d.assessment.key[1]: d for d in decisions}


def cross_seed_world(client: str) -> tuple[MockWorld, str, str]:
    """A (superseded 20 days ago, eligible) and its link-folder cross-seed X (eligible), both in ``client``."""
    w = MockWorld()
    _, a, _ = _single_movie(
        w, "Amber Coast", 2019, size=4_812_345_678, old_age=60 * DAY, new_age=20 * DAY, client=client
    )
    x = w.add_cross_seed(
        client,
        a,
        tracker_host="tracker-b.example.net",
        save_path=link_dir("TrackerB", QBIT_LINK_DIR if client == "qbittorrent" else "/downloads/cross-seed/linkdir"),
        added_at=w.anchor - 59 * DAY,
        ratio=0.8,
    )
    return w, a, x


@pytest.mark.parametrize("client", CLIENTS)
def test_baseline_cross_seed_is_proven(client: str) -> None:
    w, _, x = cross_seed_world(client)
    found, _ = run_engine(w, clean_cross_seeds=True)
    assert found[x].superseded and found[x].reasons[0].code is ReasonCode.SUPERSEDED_CROSS_SEED


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("fault", SIZE_FAULTS)
def test_unknown_size_never_proves_a_cross_seed(client: str, fault: str) -> None:
    w, _, x = cross_seed_world(client)
    w.break_file_list(client, x, fault)  # type: ignore[arg-type]
    found, _ = run_engine(w, clean_cross_seeds=True)
    assert not found[x].superseded and found[x].reasons[0].code is ReasonCode.CROSS_SEED_UNMATCHED


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("layout", ["single_file", "multi_file"])
def test_unknown_size_on_the_parent_proves_nothing(client: str, layout: str) -> None:
    """A parent with any unknown file size proves no cross-seed: neither through that file nor through its listing
    name + total size (no fallback), for a single-file parent as for a multi-file one (movie + nfo)."""
    w = MockWorld()
    m = w.add_movie("Dust Signal", 2016)
    rel = "Dust.Signal.2016.1080p.BluRay-GRPA"
    files = [(f"{rel}.mkv", 7_777_777_777)] + ([(f"{rel}.nfo", 2_048)] if layout == "multi_file" else [])
    if layout == "single_file":
        a = w.add_torrent(client, f"{rel}.mkv", size=7_777_777_777, added_at=w.anchor - 60 * DAY)
    else:
        a = w.add_torrent(client, rel, files=files, added_at=w.anchor - 60 * DAY)
    w.grab("radarr", a, m, at=w.anchor - 60 * DAY)
    w.import_("radarr", a, m, at=w.anchor - 60 * DAY + DAY / 24)
    b = w.add_torrent(client, "Dust.Signal.2016.2160p.REMUX-GRPB", size=50_000_000_000, added_at=w.anchor - 20 * DAY)
    w.grab("radarr", b, m, at=w.anchor - 20 * DAY)
    w.import_("radarr", b, m, at=w.anchor - 20 * DAY + DAY / 24)
    save = link_dir("TrackerB", QBIT_LINK_DIR if client == "qbittorrent" else "/downloads/cross-seed/linkdir")
    name = "Dust Signal 2016" if layout == "multi_file" else None
    x = w.add_cross_seed(client, a, save_path=save, name=name, added_at=w.anchor - 59 * DAY, ratio=1.0)
    found, _ = run_engine(w, clean_cross_seeds=True)
    assert found[x].superseded  # baseline: proven while the parent's sizes are known
    w.break_file_list(client, a, "missing_size")
    found, _ = run_engine(w, clean_cross_seeds=True)
    assert not found[x].superseded


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("clean", [False, True], ids=["setting_off", "setting_on"])
def test_unknown_size_is_never_ignorable_boilerplate(client: str, clean: bool) -> None:
    """A (eligible) in another client; Y in ``client`` has a file with A's base name and an unknown size. Read as
    0 it would be skipped as a tiny file; unknown, it counts as possibly the same data, so A keeps its data."""
    other = "transmission" if client != "transmission" else "deluge"
    w = MockWorld()
    _, a, _ = _single_movie(
        w, "Brass Field", 2018, size=5_123_456_789, old_age=60 * DAY, new_age=20 * DAY, client=other
    )
    a_file = w.torrent(other, a).files[0].path
    y = w.add_torrent(client, "Unrelated.Name.Pack", files=[(a_file, 5_123_456_789), ("other.mkv", 2_000_000_000)])
    w.break_file_list(client, y, "missing_size", index=0)
    _, decided = run_engine(w, clean_cross_seeds=clean)
    d = decided[a]
    assert (CLIENT_IDS[client], y) in d.shares_data_with_other_clients and not d.delete_data


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("fault", LIST_FAULTS)
def test_unusable_list_never_deletes_its_own_data(client: str, fault: str) -> None:
    w = MockWorld()
    _, a, _ = _single_movie(
        w, "Cinder Lake", 2017, size=3_987_654_321, old_age=60 * DAY, new_age=20 * DAY, client=client
    )
    w.break_file_list(client, a, fault)  # type: ignore[arg-type]
    found, decided = run_engine(w, clean_cross_seeds=False)
    assert found[a].superseded  # detection is unchanged: the arr history decides
    d = decided[a]
    assert not d.delete_data and ReasonCode.FILE_LIST_UNUSABLE in {r.code for r in d.reasons}


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("fault", LIST_FAULTS)
def test_unusable_list_cross_seed_is_kept_with_a_reason(client: str, fault: str) -> None:
    w, _, x = cross_seed_world(client)
    w.break_file_list(client, x, fault)  # type: ignore[arg-type]
    found, _ = run_engine(w, clean_cross_seeds=True)
    assert not found[x].superseded
    assert {r.code for r in found[x].reasons} & {ReasonCode.FILE_LIST_UNUSABLE, ReasonCode.CROSS_SEED_UNMATCHED}


@pytest.mark.parametrize("client", CLIENTS)
def test_magnet_at_the_same_path_keeps_the_data(client: str) -> None:
    """A magnet without metadata (size and files unknown) that points at the candidate's data protects it."""
    w = MockWorld()
    _, a, _ = _single_movie(
        w, "Fable Vale", 2016, size=3_111_222_333, old_age=60 * DAY, new_age=20 * DAY, client=client
    )
    original = w.torrent(client, a)
    _, before = run_engine(w, clean_cross_seeds=False)
    assert before[a].delete_data
    x = w.add_magnet(client, original.name, save_path=original.save_path, added_at=w.anchor)
    _, decided = run_engine(w, clean_cross_seeds=False)
    assert not decided[a].delete_data and x in decided[a].shares_data_with


@pytest.mark.xfail(
    reason="the engine compares total size 0 as a different size instead of an unknown one", strict=False
)
@pytest.mark.parametrize("client", CLIENTS)
def test_magnet_with_the_same_name_in_another_client_keeps_the_data(client: str) -> None:
    other = "transmission" if client != "transmission" else "deluge"
    w = MockWorld()
    _, a, _ = _single_movie(
        w, "Gravel Tide", 2016, size=3_222_333_444, old_age=60 * DAY, new_age=20 * DAY, client=other
    )
    x = w.add_magnet(client, w.torrent(other, a).name, save_path="/elsewhere", added_at=w.anchor)
    _, decided = run_engine(w, clean_cross_seeds=False)
    assert (CLIENT_IDS[client], x) in decided[a].shares_data_with_other_clients and not decided[a].delete_data
