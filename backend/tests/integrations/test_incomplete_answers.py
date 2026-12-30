"""A client or arr that answers with less than everything must fail the read, never pass as a smaller library."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from arrjanitor.contracts.errors import AuthenticationError, ProtocolError, ServiceUnreachableError
from arrjanitor.contracts.models import ClientKind, DownloadClientConfig, TorrentState
from arrjanitor.integrations.clients import QBittorrentAdapter
from arrjanitor_mocks import MockWorld, scenario_path, start_mocks
from arrjanitor_mocks.safety_scenarios import SAFETY_SCENARIOS
from arrjanitor_mocks.world import DaemonHost, LateTorrent

from .conftest import FAST, make_arr, make_client

CLIENTS = ("deluge", "qbittorrent", "transmission")


def world_with(client: str, n: int = 3) -> MockWorld:
    w = MockWorld()
    for i in range(n):
        w.add_torrent(client, f"Title.{i}.2020-GRP.mkv")
    return w


# ------------------------------------------------------------------------------------------ listings
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("fault", ["malformed_row", "missing_hash", "missing_save_path"])
def test_unusable_row_fails_the_whole_listing(client: str, fault: str) -> None:
    w = world_with(client)
    w.clients[client].list_fault = fault  # type: ignore[assignment]
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        with pytest.raises(ProtocolError, match="torrent list unusable"):
            ad.list_torrents()
        m.world.clients[client].list_fault = None
        assert len(ad.list_torrents()) == 3


@pytest.mark.parametrize("fault", ["malformed_row", "missing_hash", "missing_save_path"])
def test_qbittorrent_info_fallback_is_as_strict(fault: str) -> None:
    w = world_with("qbittorrent")
    w.clients["qbittorrent"].list_fault = fault  # type: ignore[assignment]
    with start_mocks(w, kinds=("qbittorrent",)) as m:
        rows = httpx.Client(base_url=m.url("qbittorrent"), trust_env=False)
        rows.post("/api/v2/auth/login", data=m.credentials("qbittorrent"))
        info = rows.get("/api/v2/torrents/info").json()
    with pytest.raises(ProtocolError, match="torrent list unusable"):
        qbit({"/api/v2/torrents/info": info}).list_torrents()


@pytest.mark.parametrize("client", CLIENTS)
def test_empty_and_growing_listings_are_reported_as_they_are(client: str) -> None:
    """Neither is recognisable from one answer; the adapter reports what it got."""
    w = world_with(client)
    w.clients[client].load_steps = [0, 1, 2]
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        assert [len(ad.list_torrents()) for _ in range(5)] == [0, 1, 2, 3, 3]


def qbit(answers: dict[str, Any]) -> QBittorrentAdapter:
    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.")
        if req.url.path in answers:
            return httpx.Response(200, json=answers[req.url.path])
        return httpx.Response(404)

    cfg = DownloadClientConfig(
        id=1, name="q", kind=ClientKind.QBITTORRENT, url="http://127.0.0.1:1", username="u", password="pw"
    )
    return QBittorrentAdapter(cfg, transport=httpx.MockTransport(respond), retry=FAST)


ROW = {"name": "a.mkv", "save_path": "/d", "state": "stalledUP", "size": 5, "progress": 1}
H = "ab" * 20


@pytest.mark.parametrize(
    ("maindata", "message"),
    [
        ({"rid": 1, "torrents": {H: ROW}, "trackers": {}}, "partial"),
        ({"rid": 1, "full_update": True, "torrents": {H: ROW}, "trackers": []}, "tracker map"),
        ({"rid": 1, "full_update": True, "torrents": {H: ROW}, "trackers": {"https://t.example/a": H}}, "tracker map"),
    ],
)
def test_qbittorrent_partial_maindata(maindata: dict[str, Any], message: str) -> None:
    with pytest.raises(ProtocolError, match=message):
        qbit({"/api/v2/sync/maindata": maindata}).list_torrents()


def test_qbittorrent_per_torrent_tracker_answer_must_be_a_list() -> None:
    ad = qbit(
        {"/api/v2/sync/maindata": {"full_update": True, "torrents": {H: ROW}}, "/api/v2/torrents/trackers": {"x": 1}}
    )
    with pytest.raises(ProtocolError, match="tracker list"):
        ad.list_torrents()


@pytest.mark.parametrize("client", CLIENTS)
def test_magnets_and_busy_torrents_are_normal_rows(client: str, caplog: pytest.LogCaptureFixture) -> None:
    w = MockWorld.from_file(scenario_path("safety_unfinished_torrents"))
    role = {r.removeprefix(f"{client}_"): h for r, h in w.roles.items() if r.startswith(f"{client}_")}
    with caplog.at_level("WARNING"), start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        ts = {t.hash: t for t in ad.list_torrents()}
        files = ad.fetch_files(list(ts))
    assert len(ts) == len(w.clients[client].torrents) and set(files) == set(ts)
    for r in ("magnet_hash_only", "magnet_named", "magnet_paused"):
        t = ts[role[r]]
        assert t.size_bytes == 0 and not t.is_complete and t.save_path == "/downloads/complete"
        assert t.content_path == f"/downloads/complete/{t.name}"
        assert files[t.hash].files == () and "no files yet" in (files[t.hash].problem or "")
    assert ts[role["magnet_hash_only"]].name == role["magnet_hash_only"]
    assert ts[role["checking"]].state is TorrentState.CHECKING and not ts[role["checking"]].is_complete
    assert ts[role["error"]].state is TorrentState.ERROR and not ts[role["error"]].is_complete
    if client != "transmission":  # it has no such state
        assert ts[role["moving"]].state is TorrentState.CHECKING and not ts[role["moving"]].is_complete
    # deselected files: the full size where the client still tells it
    assert ts[role["all_files_skipped"]].size_bytes == 1_000_000_000
    assert all(files[role[r]].problem is None for r in ("checking", "moving", "error", "all_files_skipped"))
    assert not [r for r in caplog.records if r.name.startswith("arrjanitor")]


def test_qbittorrent_metadata_row_as_in_its_source() -> None:
    """size 0, total_size -1, no content path, save path set, every state such a torrent can be in."""
    for state in ("metaDL", "forcedMetaDL", "stoppedDL", "pausedDL", "queuedDL", "error", "checkingResumeData"):
        row = {**ROW, "name": H, "size": 0, "total_size": -1, "content_path": "", "state": state, "progress": 0}
        (t,) = qbit(
            {"/api/v2/sync/maindata": {"full_update": True, "torrents": {H: row}, "trackers": {}}}
        ).list_torrents()
        assert (t.name, t.size_bytes, t.content_path, t.is_complete) == (H, 0, f"/d/{H}", False)


@pytest.mark.parametrize("field", ["name", "save_path", "state", "size"])
@pytest.mark.parametrize("bad", [None, "", True, []], ids=repr)
def test_rows_no_healthy_client_sends_still_fail(field: str, bad: object) -> None:
    row = {**ROW, field: bad}
    with pytest.raises(ProtocolError, match="torrent list unusable"):
        qbit({"/api/v2/sync/maindata": {"full_update": True, "torrents": {H: row}, "trackers": {}}}).list_torrents()


# ------------------------------------------------------------------------------------- Deluge daemons
HOSTS = [DaemonHost(id="a" * 32, port=58846), DaemonHost(id="b" * 32, port=58847)]


def test_deluge_refuses_to_choose_between_daemons() -> None:
    w = world_with("deluge")
    w.clients["deluge"].hosts = [h.model_copy() for h in HOSTS]
    with start_mocks(w, kinds=("deluge",)) as m:
        ad = make_client(m, "deluge")
        with pytest.raises(ServiceUnreachableError, match="connect the right one"):
            ad.list_torrents()
        test = ad.test_connection()
        assert not test.ok and "Connection Manager" in test.message and "2 configured" in test.message
        assert not m.world.clients["deluge"].daemon_connected
        assert "web.connect" not in [r["rpc"] for r in m.requests("deluge")]


def test_deluge_identity_follows_the_connected_daemon() -> None:
    w = world_with("deluge")
    c = w.clients["deluge"]
    c.hosts, c.daemon_connected, c.connected_host = [h.model_copy() for h in HOSTS], True, "a" * 32
    with start_mocks(w, kinds=("deluge",)) as m:
        ad = make_client(m, "deluge")
        assert len(ad.list_torrents()) == 3  # already connected: several hosts are fine
        assert ad.daemon_identity() == "127.0.0.1:58846"
        m.world.clients["deluge"].connected_host = "b" * 32
        assert ad.daemon_identity() == "127.0.0.1:58847"


def test_deluge_identity_is_unknown_rather_than_guessed() -> None:
    w = world_with("deluge")
    with start_mocks(w, kinds=("deluge",)) as m:
        ad = make_client(m, "deluge")
        assert ad.daemon_identity() == "127.0.0.1:58846"  # single host: connected by us
        m.set_fault("deluge", "http500", ["web.get_host_status"])
        assert ad.daemon_identity() is None


# --------------------------------------------------------------------------------------- arr queue
def queue_world(n: int, fault: str | None) -> MockWorld:
    w = MockWorld()
    mid = w.add_movie("Paper Lanterns", 2019)
    for i in range(n):
        w.queue("radarr", f"{i + 1:040x}", mid)
    w.instances["radarr"].queue_fault = fault  # type: ignore[assignment]
    return w


@pytest.mark.parametrize("n", [3, 501])
@pytest.mark.parametrize("fault", ["short_page", "changes_always"])
def test_incomplete_queue_fails_after_one_retry(n: int, fault: str) -> None:
    if n == 3 and fault == "changes_always":
        pytest.skip("one page cannot change between pages")
    with start_mocks(queue_world(n, fault), kinds=("radarr",)) as m:
        with pytest.raises(ProtocolError, match="could not read the whole queue"):
            make_arr(m, "radarr").fetch_queue_download_ids()
        first_pages = [r for r in m.requests("radarr") if r["path"] == "/api/v3/queue"]
        assert len(first_pages) == (2 if n == 3 else 4)  # two passes


def test_queue_that_changes_once_is_read_again() -> None:
    with start_mocks(queue_world(501, "changes_once"), kinds=("radarr",)) as m:
        assert len(make_arr(m, "radarr").fetch_queue_download_ids()) == 501


def test_empty_queue_is_complete() -> None:
    with start_mocks(queue_world(0, None), kinds=("radarr",)) as m:
        assert make_arr(m, "radarr").fetch_queue_download_ids() == frozenset()


# --------------------------------------------------------------------------------- qBittorrent 5.2 login
def test_login_204_without_body() -> None:
    w = world_with("qbittorrent")
    w.clients["qbittorrent"].login_204 = True
    with start_mocks(w, kinds=("qbittorrent",)) as m:
        assert make_client(m, "qbittorrent").test_connection().ok
        assert len(make_client(m, "qbittorrent").list_torrents()) == 3
        with pytest.raises(AuthenticationError, match="username or password rejected"):
            make_client(m, "qbittorrent", password="wrong").list_torrents()


def test_204_login_that_opens_no_session_is_still_a_failure() -> None:
    cfg = DownloadClientConfig(
        id=1, name="q", kind=ClientKind.QBITTORRENT, url="http://127.0.0.1:1", username="u", password="pw"
    )
    t = httpx.MockTransport(lambda r: httpx.Response(204 if r.url.path.endswith("/login") else 403))
    with pytest.raises(AuthenticationError):
        QBittorrentAdapter(cfg, transport=t, retry=FAST).list_torrents()


# ---------------------------------------------------------------------------------- mocks and scenarios
@pytest.mark.parametrize("client", CLIENTS)
def test_mock_ignored_removal_and_late_torrent(client: str) -> None:
    w = world_with(client)
    c = w.clients[client]
    late = c.torrents.pop()
    c.late_torrents = [LateTorrent(after_listings=1, torrent=late)]
    c.ignore_removals = True
    first = c.torrents[0].hash
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        assert late.hash not in {t.hash for t in ad.list_torrents()}
        ad.remove(first, delete_data=True)
        assert {first, late.hash} <= {t.hash for t in ad.list_torrents()}


@pytest.mark.parametrize("name", sorted(SAFETY_SCENARIOS))
def test_safety_scenarios_through_the_adapters(name: str) -> None:
    w = MockWorld.from_file(scenario_path(name))
    assert w.roles and w.notes
    with start_mocks(w, kinds=("radarr", "deluge")) as m:
        ad, arr = make_client(m, "deluge"), make_arr(m, "radarr")
        if name in ("safety_malformed_row", "safety_two_deluge_hosts"):
            with pytest.raises((ProtocolError, ServiceUnreachableError)):
                ad.list_torrents()
            return
        if name == "safety_short_queue_page":
            with pytest.raises(ProtocolError):
                arr.snapshot()
            m.world.instances["radarr"].queue_fault = None
            assert w.roles["original"] in arr.snapshot().queue_download_ids
            return
        counts = [len(ad.list_torrents()) for _ in range(3)]
    expected = {
        "safety_empty_list": [0, 0, 0],
        "safety_half_loaded_list": [2, 4, 7],
        "safety_unfinished_torrents": [14, 14, 14],
        "safety_row_missing_once": [6, 7, 7],
        "safety_cross_seed_added_late": [6, 7, 7],
        "safety_removal_ignored": [6, 6, 6],
        "prowlarr_second_opinion": [21, 21, 21],
        "unregistered_wordings": [18, 18, 18],
        "unregistered_whole_tracker": [19, 19, 19],
    }
    assert counts == expected[name]
