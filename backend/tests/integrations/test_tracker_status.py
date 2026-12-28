"""Tracker states and messages (SPEC 5.7 U1) as each client reports them, cleaned before they leave the adapter."""

from __future__ import annotations

import logging

import pytest

from arrjanitor.contracts.models import TrackerState, TrackerStatus
from arrjanitor_mocks import MockWorld, scenario_path, start_mocks
from arrjanitor_mocks.safety_scenarios import OTHER_RESULTS, UNREGISTERED_WORDINGS
from arrjanitor_mocks.world import fake_passkey_fragments

from .conftest import make_client

CLIENTS = ("deluge", "qbittorrent", "transmission")
HOST_A, HOST_B = "tracker-a.example.org", "tracker-b.example.net"
KEY = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
S = TrackerState


def one(client: str, status: str, *, hosts: tuple[str, ...] = (HOST_A,), index: int = 0) -> tuple[MockWorld, str]:
    w = MockWorld()
    h = w.add_torrent(client, "Title.2020-GRP.mkv", trackers=[f"https://{x}/{KEY}/announce" for x in hosts])
    w.set_tracker_status(client, h, status, index=index)
    return w, h


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize(
    ("raw", "state", "message"),
    [
        ("Announce OK", S.WORKING, ""),
        ("Announce Sent", S.UPDATING, ""),
        ("", S.NOT_CONTACTED, ""),
        ("Error: Unregistered torrent", S.ERROR, "Unregistered torrent"),
        ("Error: Trumped: superior source, see comps: https://x.example/1?k=2", S.ERROR, None),
        ("Error: skipping tracker announce (unreachable)", S.ERROR, "skipping tracker announce (unreachable)"),
    ],
)
def test_states_and_messages(client: str, raw: str, state: TrackerState, message: str | None) -> None:
    w, h = one(client, raw)
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        report = ad.fetch_trackers([h])[h]
        (info,) = ad.list_torrents()
    if client == "transmission" and raw == "Announce Sent":
        state = S.WORKING  # the previous result stays visible while an announce runs
    message = "Trumped: superior source, see comps: <url>" if message is None else message
    assert report.count == 1 and report.status == (TrackerStatus(HOST_A, state, message),)
    if client == "qbittorrent":
        assert info.tracker_status is None and info.tracker_count == 1
    else:
        assert (info.tracker_status, info.tracker_count) == (report.status, 1)


@pytest.mark.parametrize("client", CLIENTS)
def test_two_trackers(client: str) -> None:
    w, h = one(client, "Error: Unregistered torrent", hosts=(HOST_A, HOST_B), index=1)
    with start_mocks(w, kinds=(client,)) as m:
        report = make_client(m, client).fetch_trackers([h])[h]
    assert report.count == 2
    rejected = "Unregistered torrent"
    if client == "deluge":  # one text, and Deluge does not say whose
        assert report.status == (TrackerStatus(None, S.ERROR, rejected),)
    else:
        assert report.status == (TrackerStatus(HOST_A, S.WORKING), TrackerStatus(HOST_B, S.ERROR, rejected))


@pytest.mark.parametrize("client", CLIENTS)
def test_no_tracker_and_unknown_hash(client: str) -> None:
    w, h = one(client, "Announce OK", hosts=())
    with start_mocks(w, kinds=(client,)) as m:
        got = make_client(m, client).fetch_trackers([h, "1" * 40])
    assert set(got) == {h} and got[h].status == () and got[h].count == 0


@pytest.mark.parametrize("client", CLIENTS)
def test_nothing_secret_leaves_the_adapter(client: str, caplog: pytest.LogCaptureFixture) -> None:
    raw = f"Error: bad request https://{HOST_A}/{KEY}/announce?passkey={KEY} passkey {KEY} from 203.0.113.9"
    w, h = one(client, raw)
    secrets = {KEY, "203.0.113.9", *fake_passkey_fragments(w)}
    with caplog.at_level(logging.DEBUG), start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        seen = repr(ad.fetch_trackers([h])) + repr(ad.list_torrents()) + repr(ad.test_connection())
        m.set_fault(client, "http500")
        with pytest.raises(Exception) as err:  # noqa: PT011 - whatever it is, it must not carry the text
            ad.fetch_trackers([h])
    assert "bad request" in seen
    for s in secrets:
        assert s not in seen and s not in str(err.value) and s not in caplog.text


@pytest.mark.parametrize("client", CLIENTS)
def test_failed_request_raises_for_the_whole_call(client: str) -> None:
    w, h = one(client, "Announce OK")
    h2 = w.add_torrent(client, "Other.2021-GRP.mkv")
    with start_mocks(w, kinds=(client,)) as m:
        ad = make_client(m, client)
        ad.list_torrents()
        m.set_fault(client, "bad_json", after=1 if client == "qbittorrent" else 0)
        with pytest.raises(Exception, match="invalid JSON"):
            ad.fetch_trackers([h, h2])


def test_deluge_still_one_listing_call_without_files() -> None:
    w = MockWorld.from_file(scenario_path("unregistered_wordings"))
    with start_mocks(w, kinds=("deluge",)) as m:
        infos = {t.hash: t for t in make_client(m, "deluge").list_torrents()}
        calls = [r for r in m.requests("deluge") if r["rpc"] == "core.get_torrents_status"]
    assert len(calls) == 1 and "files" not in calls[0]["keys"]
    for role, raw in {**UNREGISTERED_WORDINGS, **OTHER_RESULTS}.items():
        t = infos[w.roles[role]]
        (status,) = t.tracker_status
        assert t.tracker_count == 1 and status.host == HOST_B
        assert (status.state is S.ERROR) == raw.startswith("Error: ") and "example" not in status.message
    both = infos[w.roles["two_trackers_one_unregistered"]]
    assert both.tracker_count == 2 and both.tracker_status[0].host is None


# ---------------------------------------------------------------------- qBittorrent: which torrents need a look
def test_qbittorrent_error_flags_limit_what_must_be_fetched() -> None:
    w, bad = one("qbittorrent", "Error: Unregistered torrent")
    good = w.add_torrent("qbittorrent", "Fine.2021-GRP.mkv")
    w.clients["qbittorrent"].webapi_version = "2.13.1"
    with start_mocks(w, kinds=("qbittorrent",)) as m:
        infos = {t.hash: t for t in make_client(m, "qbittorrent").list_torrents()}
        assert not [r for r in m.requests("qbittorrent") if r["path"].endswith("/torrents/trackers")]
    assert infos[bad].tracker_status is None
    assert infos[good].tracker_status == () and infos[good].tracker_count == 1


def test_older_qbittorrent_cannot_tell_so_every_torrent_is_open() -> None:
    """Its "tracker" field names the last tracker that ever worked, also after that one removed the torrent."""
    w, _ = one("qbittorrent", "Error: Unregistered torrent")
    w.add_torrent("qbittorrent", "Fine.2021-GRP.mkv")
    with start_mocks(w, kinds=("qbittorrent",)) as m:
        assert [t.tracker_status for t in make_client(m, "qbittorrent").list_torrents()] == [None, None]


def test_transmission_backup_tracker_was_not_asked() -> None:
    from arrjanitor.integrations.clients.transmission import _tracker_report

    report = _tracker_report(
        {
            "trackerStats": [
                {
                    "announce": f"https://{HOST_A}/x",
                    "hasAnnounced": True,
                    "lastAnnounceSucceeded": False,
                    "lastAnnounceResult": "Unregistered torrent",
                },
                {
                    "announce": f"https://{HOST_B}/x",
                    "isBackup": True,
                    "hasAnnounced": True,
                    "lastAnnounceResult": "Unregistered torrent",
                },
                "junk",
            ]
        }
    )
    assert [s.state for s in report.status] == [S.ERROR, S.NOT_CONTACTED, S.UNKNOWN] and report.count == 3
    assert report.status[1].message == ""
