"""Mock self-tests: control API, auth, paging and validation behave like the real services."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from arrjanitor_mocks import CREDENTIALS, MockWorld, start_mocks


def test_credentials_fixed(mocks) -> None:
    assert mocks.credentials("sonarr") == {"api_key": "mock-sonarr-key"}
    assert mocks.credentials("radarr") == {"api_key": "mock-radarr-key"}
    assert mocks.credentials("deluge") == {"password": "mock-deluge"}
    assert mocks.credentials("qbittorrent") == {"username": "admin", "password": "mock-qbit"}
    assert mocks.credentials("transmission") == {"username": "mock", "password": "mock-transmission"}
    assert all(mocks.url(n).startswith("http://127.0.0.1:") for n in mocks.names)
    assert CREDENTIALS["sonarr"]["api_key"] == "mock-sonarr-key"


def test_arr_auth(mocks) -> None:
    url = mocks.url("sonarr") + "/api/v3/system/status"
    assert httpx.get(url, trust_env=False).status_code == 401
    assert httpx.get(url, headers={"X-Api-Key": "x"}, trust_env=False).status_code == 401
    assert httpx.get(url, headers={"X-Api-Key": "mock-sonarr-key"}, trust_env=False).json()["appName"] == "Sonarr"
    assert httpx.get(url, params={"apikey": "mock-sonarr-key"}, trust_env=False).status_code == 200  # like real
    logged = mocks.requests("sonarr")[-1]
    assert logged["query"]["apikey"] == "***"


def test_arr_history_paging_and_validation(mocks) -> None:
    h = {"X-Api-Key": "mock-radarr-key"}
    url = mocks.url("radarr") + "/api/v3/history"
    d = httpx.get(url, headers=h, trust_env=False).json()
    assert (d["page"], d["pageSize"], d["sortKey"], d["sortDirection"]) == (1, 10, "date", "descending")
    assert d["totalRecords"] == 3 and len(d["records"]) == 3
    assert set(d) == {"page", "pageSize", "sortKey", "sortDirection", "totalRecords", "records"}
    p2 = httpx.get(url, headers=h, params={"page": 2, "pageSize": 2}, trust_env=False).json()
    assert len(p2["records"]) == 1
    asc = httpx.get(url, headers=h, params={"sortDirection": "ascending", "pageSize": 50}, trust_env=False).json()
    dates = [r["date"] for r in asc["records"]]
    assert dates == sorted(dates)
    grabs = httpx.get(url, headers=h, params=[("eventType", "1")], trust_env=False).json()
    assert {r["eventType"] for r in grabs["records"]} == {"grabbed"}
    assert httpx.get(url, headers=h, params={"page": "x"}, trust_env=False).status_code == 400
    assert httpx.get(url, headers=h, params={"sortKey": "bogus"}, trust_env=False).status_code == 400
    sonarr = {"X-Api-Key": "mock-sonarr-key"}
    assert httpx.get(mocks.url("sonarr") + "/api/v3/episode", headers=sonarr, trust_env=False).status_code == 400
    r = httpx.get(mocks.url("sonarr") + "/api/v3/episode", headers=sonarr, params={"seriesId": 999}, trust_env=False)
    assert r.status_code == 404


def test_arr_record_shape(mocks) -> None:
    d = httpx.get(
        mocks.url("sonarr") + "/api/v3/history",
        headers={"X-Api-Key": "mock-sonarr-key"},
        params={"pageSize": 100},
        trust_env=False,
    ).json()
    imp = next(r for r in d["records"] if r["eventType"] == "downloadFolderImported")
    assert imp["downloadId"] == imp["downloadId"].upper()
    assert all(isinstance(v, str) for v in imp["data"].values())  # real arrs send every data value as a string
    assert imp["date"].endswith("Z") and "." not in imp["date"]


def test_control_api_over_http(mocks) -> None:
    h = mocks.world.clients["deluge"].torrents[0].hash
    assert mocks.control("deluge", "PUT", "/faults", json={"mode": "http500", "paths": ["/json"]}).status_code == 200
    r = httpx.post(
        mocks.url("deluge") + "/json", json={"method": "auth.login", "params": ["x"], "id": 1}, trust_env=False
    )
    assert r.status_code == 500
    mocks.control("deluge", "PUT", "/faults", json={"mode": None})
    c = httpx.Client(trust_env=False, base_url=mocks.url("deluge"))
    assert c.post("/json", json={"method": "auth.login", "params": ["mock-deluge"], "id": 1}).json()["result"]
    c.post("/json", json={"method": "web.connect", "params": ["c4f1d2e3b4a5968778695a4b3c2d1e0f"], "id": 2})
    c.post("/json", json={"method": "core.remove_torrent", "params": [h, True], "id": 3})
    assert mocks.control("deluge", "GET", "/calls").json() == [{"method": "core.remove_torrent", "params": [h, True]}]
    world = mocks.control("deluge", "GET", "/world").json()
    assert h not in {t["hash"] for t in world["clients"]["deluge"]["torrents"]}
    mocks.control("deluge", "POST", "/reset")
    assert mocks.calls("deluge") == []
    assert h in {t.hash for t in mocks.world.clients["deluge"].torrents}  # reset restores the loaded world
    empty = MockWorld()
    empty.add_client("deluge", "deluge")
    empty.add_instance("sonarr", "sonarr")
    empty.add_instance("radarr", "radarr")
    empty.add_client("qbittorrent", "qbittorrent")
    empty.add_client("transmission", "transmission")
    assert mocks.control("radarr", "PUT", "/world", content=empty.model_dump_json()).status_code == 200
    assert mocks.world.clients["deluge"].torrents == []  # shared by all mocks


def test_fault_count_and_paths(mocks) -> None:
    mocks.set_fault("radarr", "http500", ["/api/v3/movie"], count=1)
    h = {"X-Api-Key": "mock-radarr-key"}
    assert httpx.get(mocks.url("radarr") + "/api/v3/system/status", headers=h, trust_env=False).status_code == 200
    assert httpx.get(mocks.url("radarr") + "/api/v3/movie", headers=h, trust_env=False).status_code == 500
    assert httpx.get(mocks.url("radarr") + "/api/v3/movie", headers=h, trust_env=False).status_code == 200


def test_unknown_mock_kind_rejected() -> None:
    with pytest.raises(ValueError), start_mocks(MockWorld(), kinds=("sabnzbd",)):
        pass


def test_second_instance_of_a_kind() -> None:
    w = MockWorld()
    w.add_instance("sonarr-anime", "sonarr")
    w.add_series("Anime", instance="sonarr-anime")
    with start_mocks(w, kinds=("sonarr",)) as m:
        assert set(m.names) == {"sonarr-anime"}
        assert m.credentials("sonarr-anime") == {"api_key": "mock-sonarr-anime-key"}


def test_cli_starts_and_stops(tmp_path: Path) -> None:
    backend = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": f"{backend / 'mocks'}{os.pathsep}{backend / 'src'}"}
    proc = subprocess.Popen(  # noqa: S603 - our own module, fixed args
        [
            sys.executable,
            "-m",
            "arrjanitor_mocks",
            "--scenario",
            "d1_movie_upgrade",
            "--ports",
            "ephemeral",
            "--kinds",
            "radarr,deluge",
        ],
        cwd=backend,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        lines = [proc.stdout.readline() for _ in range(3)]  # type: ignore[union-attr]
        assert lines[0].startswith("radarr") and "api_key=mock-radarr-key" in lines[0]
        assert lines[1].startswith("deluge") and "password=mock-deluge" in lines[1]
        url = lines[0].split()[1]
        assert url.startswith("http://127.0.0.1:")
        r = httpx.get(url + "/api/v3/movie", headers={"X-Api-Key": "mock-radarr-key"}, trust_env=False)
        assert r.status_code == 200 and r.json()[0]["title"] == "Paper Lanterns"
    finally:
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=10) == 0


def test_cli_builtin_demo_and_host_option() -> None:
    """``--scenario demo`` builds the demo world; ``--host`` changes the bind address (127.0.0.2 is loopback)."""
    backend = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": f"{backend / 'mocks'}{os.pathsep}{backend / 'src'}"}
    proc = subprocess.Popen(  # noqa: S603 - our own module, fixed args
        [sys.executable, "-m", "arrjanitor_mocks", "--scenario", "demo", "--ports", "ephemeral"]
        + ["--kinds", "sonarr", "--host", "127.0.0.2"],
        cwd=backend,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline()  # type: ignore[union-attr]
        url = line.split()[1]
        assert url.startswith("http://127.0.0.2:")
        r = httpx.get(url + "/api/v3/series", headers={"X-Api-Key": "mock-sonarr-key"}, trust_env=False)
        assert r.status_code == 200 and len(r.json()) >= 10
    finally:
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=20) == 0
    assert "127.0.0.2" in proc.stderr.read()  # type: ignore[union-attr]
