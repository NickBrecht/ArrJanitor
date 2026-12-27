"""Every test_connection failure says what to check, and never echoes a secret."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from arrjanitor.contracts.models import ClientKind, DownloadClientConfig, MediaServerConfig, MediaServerKind
from arrjanitor.integrations.clients import DelugeAdapter, QBittorrentAdapter, TransmissionAdapter
from arrjanitor.integrations.media import PlexClient
from arrjanitor_mocks import MockWorld, start_mocks

from .conftest import FAST, make_arr, make_client, no_sleep

SECRET = "s3cret-VALUE-123"


def check(result: Any, *needles: str) -> str:
    assert not result.ok, result.message
    for n in needles:
        assert n in result.message, (n, result.message)
    assert SECRET not in result.message
    return result.message


# ---------------------------------------------------------------------------------------------- arr
def test_arr_wrong_api_key(mocks) -> None:
    check(make_arr(mocks, "sonarr", api_key=SECRET).test_connection(), "API key rejected", "Settings > General", "401")
    check(make_arr(mocks, "radarr", api_key=SECRET).test_connection(), "Radarr > Settings", "401")


def test_arr_missing_url_base(world) -> None:  # noqa: ANN001
    with start_mocks(world, kinds=("sonarr",), url_bases={"sonarr": "/sonarr"}) as m:
        base = m.url("sonarr").rsplit("/sonarr", 1)[0]
        msg = check(make_arr(m, "sonarr", url=base, api_key=SECRET).test_connection(), "URL Base", "/sonarr")
    assert "no Sonarr API at this URL" in msg


def test_arr_extra_url_base_gets_html(mocks) -> None:
    check(
        make_arr(mocks, "sonarr", url=mocks.url("sonarr") + "/sonarr").test_connection(),
        "no Sonarr API",
        "HTML",
    )


def test_arr_pointed_at_other_app(mocks) -> None:
    key = mocks.credentials("radarr")["api_key"]
    check(make_arr(mocks, "sonarr", url=mocks.url("radarr"), api_key=key).test_connection(), "this URL is Radarr")
    check(make_arr(mocks, "sonarr", url=mocks.url("deluge")).test_connection(), "no Sonarr API", "8989")


def test_arr_version_too_old() -> None:
    w = MockWorld()
    w.add_instance("radarr", "radarr").version = "4.7.5.7809"
    with start_mocks(w, kinds=("radarr",)) as m:
        check(make_arr(m, "radarr").test_connection(), "Radarr 4.7.5.7809 is too old", "Radarr 5 or newer")


def test_arr_newer_major_accepted() -> None:
    w = MockWorld()
    w.add_instance("sonarr", "sonarr").version = "5.0.0.1"
    with start_mocks(w, kinds=("sonarr",)) as m:
        assert make_arr(m, "sonarr").test_connection().ok


def test_arr_refused_on_localhost_explains_docker(mocks) -> None:
    msg = check(make_arr(mocks, "sonarr", url="http://127.0.0.1:9").test_connection(), "cannot connect", "Docker")
    assert "connection refused" in msg


def test_arr_timeout(mocks) -> None:
    mocks.set_fault("sonarr", "timeout", ["/api/v3/system/status"], delay_s=1.0)
    check(make_arr(mocks, "sonarr", timeout_s=0.2).test_connection(), "did not answer within 0.2 s", "timeout")


# ------------------------------------------------------------------------------------------- deluge
def test_deluge_wrong_password(mocks) -> None:
    check(make_client(mocks, "deluge", password=SECRET).test_connection(), "Web UI password rejected")


def test_deluge_wrong_url(mocks) -> None:
    check(make_client(mocks, "deluge", url=mocks.url("sonarr")).test_connection(), "no Deluge Web UI", "58846")


def test_deluge_label_plugin_missing_is_a_note(world) -> None:  # noqa: ANN001
    world.clients["deluge"].plugins = ["Scheduler"]
    with start_mocks(world, kinds=("deluge",)) as m:
        r = make_client(m, "deluge").test_connection()
    assert r.ok and "Label plugin is not enabled" in r.message


def deluge_transport(handler: Any) -> httpx.MockTransport:
    def respond(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        result, error = handler(body["method"])
        return httpx.Response(200, json={"result": result, "error": error, "id": body["id"]})

    return httpx.MockTransport(respond)


def deluge(handler: Any) -> DelugeAdapter:
    cfg = DownloadClientConfig(id=1, name="d", kind=ClientKind.DELUGE, url="http://127.0.0.1:1", password=SECRET)
    return DelugeAdapter(cfg, transport=deluge_transport(handler), retry=FAST, sleep=no_sleep)


def test_deluge_daemon_not_connected() -> None:
    answers = {
        "auth.login": True,
        "web.connected": False,
        "web.get_hosts": [["h1", "127.0.0.1", 58846, "localclient"]],
        "web.get_host_status": ["h1", "Offline", ""],
    }
    r = deluge(lambda m: (answers[m], None)).test_connection()
    check(r, "not connected to a daemon", "deluged running", "Connection Manager")


def test_deluge_no_daemon_configured() -> None:
    answers = {"auth.login": True, "web.connected": False, "web.get_hosts": []}
    check(deluge(lambda m: (answers[m], None)).test_connection(), "no daemon configured", "Connection Manager")


def test_deluge_1x() -> None:
    def h(m: str) -> tuple[Any, Any]:
        if m == "daemon.get_version":
            return None, {"message": "Unknown method", "code": 2}
        return {"auth.login": True, "web.connected": True}[m], None

    check(deluge(h).test_connection(), "Deluge 1.x is not supported")


# -------------------------------------------------------------------------------------- qbittorrent
def test_qbittorrent_wrong_password(mocks) -> None:
    check(make_client(mocks, "qbittorrent", password=SECRET).test_connection(), "username or password rejected")


def test_qbittorrent_banned(mocks) -> None:
    for _ in range(5):
        make_client(mocks, "qbittorrent", password=SECRET).test_connection()
    check(make_client(mocks, "qbittorrent").test_connection(), "banned this IP", "restart qBittorrent")


def test_qbittorrent_wrong_url_base(mocks) -> None:
    check(
        make_client(mocks, "qbittorrent", url=mocks.url("qbittorrent") + "/qbt").test_connection(),
        "no qBittorrent Web API",
        "404",
    )


def test_qbittorrent_401_without_qbit_answer(mocks) -> None:
    check(make_client(mocks, "qbittorrent", url=mocks.url("sonarr")).test_connection(), "Host header validation")


def test_qbittorrent_not_qbittorrent_body() -> None:
    cfg = DownloadClientConfig(
        id=1, name="q", kind=ClientKind.QBITTORRENT, url="http://127.0.0.1:1", username="u", password=SECRET
    )
    t = httpx.MockTransport(lambda r: httpx.Response(200, text="Welcome to nginx"))
    check(QBittorrentAdapter(cfg, transport=t, retry=FAST).test_connection(), "no qBittorrent Web API")


# ------------------------------------------------------------------------------------- transmission
def test_transmission_wrong_password(mocks) -> None:
    check(make_client(mocks, "transmission", password=SECRET).test_connection(), "rpc-username", "401")


def test_transmission_whitelist() -> None:
    cfg = DownloadClientConfig(id=1, name="t", kind=ClientKind.TRANSMISSION, url="http://127.0.0.1:1", password=SECRET)
    t = httpx.MockTransport(lambda r: httpx.Response(403, text="<h1>403: Forbidden</h1>"))
    check(TransmissionAdapter(cfg, transport=t, retry=FAST).test_connection(), "rpc-whitelist", "403")


def test_transmission_wrong_url(mocks) -> None:
    check(make_client(mocks, "transmission", url=mocks.url("sonarr")).test_connection(), "no Transmission RPC", "9091")


# --------------------------------------------------------------------------------------------- plex
def plex(m, url: str | None = None, token: str | None = None) -> PlexClient:  # noqa: ANN001
    tok = token or m.credentials("plex")["token"]
    return PlexClient(MediaServerConfig(1, "plex", MediaServerKind.PLEX, url or m.url("plex"), tok), retry=FAST)


def test_plex_wrong_token(mocks, world) -> None:  # noqa: ANN001
    world.add_plex()
    mocks.load(world)
    check(plex(mocks, token=SECRET).test_connection(), "Plex token rejected", "X-Plex-Token", "401")


def test_plex_wrong_url(mocks, world) -> None:  # noqa: ANN001
    world.add_plex()
    mocks.load(world)
    check(plex(mocks, url=mocks.url("sonarr")).test_connection(), "no Plex Media Server", "32400")


@pytest.mark.parametrize("name", ["sonarr", "deluge", "qbittorrent", "transmission"])
def test_unreachable_names_the_usual_port(name: str, mocks) -> None:  # noqa: ANN001
    c = (
        make_arr(mocks, name, url="http://127.0.0.1:9")
        if name == "sonarr"
        else make_client(mocks, name, url="http://127.0.0.1:9")
    )
    msg = check(c.test_connection(), "cannot connect", "usually")
    assert "127.0.0.1:9" in msg
