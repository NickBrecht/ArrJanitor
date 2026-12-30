"""Run mocks on 127.0.0.1 (uvicorn in daemon threads). Python API fixed by SPEC section 9."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI

from .arr_app import create_arr_app
from .deluge_app import create_deluge_app
from .hub import Fault, MockHub
from .plex_app import create_plex_app
from .prowlarr_app import create_prowlarr_app
from .qbittorrent_app import create_qbittorrent_app
from .transmission_app import create_transmission_app
from .world import MockWorld

HOST = "127.0.0.1"  # default bind address; only the CLI --host (inside a container network) changes it
DEFAULT_PORTS = {
    "sonarr": 18989,
    "radarr": 17878,
    "deluge": 18112,
    "qbittorrent": 18080,
    "transmission": 19091,
    "plex": 32401,
    "prowlarr": 19696,
}
ALL_KINDS = ("sonarr", "radarr", "deluge", "qbittorrent", "transmission", "plex", "prowlarr")


def create_app(hub: MockHub, name: str, *, url_base: str = "") -> FastAPI:
    w = hub.world
    if name == "prowlarr":
        return create_prowlarr_app(hub, name, url_base=("/" + url_base.strip("/")) if url_base.strip("/") else "")
    plex_names = {p.name for p in w.plex}
    kind = "plex" if name in plex_names else w.instances[name].kind if name in w.instances else w.clients[name].kind
    url_base = ("/" + url_base.strip("/")) if url_base.strip("/") else ""
    if kind in ("sonarr", "radarr"):
        return create_arr_app(hub, name, url_base=url_base)
    if kind == "deluge":
        return create_deluge_app(hub, name, url_base=url_base)
    if kind == "qbittorrent":
        return create_qbittorrent_app(hub, name, url_base=url_base)
    if kind == "plex":
        return create_plex_app(hub, name, url_base=url_base)
    return create_transmission_app(hub, name, url_base=url_base)


class _Server:
    def __init__(self, app: FastAPI, port: int, host: str = HOST) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # accepted sockets inherit TCP_NODELAY on Linux: avoids 40 ms Nagle/delayed-ACK stalls per request
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.bind((host, port))
        self.port = self.sock.getsockname()[1]
        config = uvicorn.Config(
            app, log_level="warning", access_log=False, lifespan="off", timeout_graceful_shutdown=0.2
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True, name=f"mock-{self.port}"
        )

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("mock server failed to start")
            time.sleep(0.01)

    def stop(self) -> None:
        self.server.should_exit = True
        self.server.force_exit = True
        self.thread.join(timeout=5)
        self.sock.close()


class RunningMocks:
    """Handle returned by start_mocks."""

    def __init__(
        self, hub: MockHub, servers: dict[str, _Server], url_bases: Mapping[str, str], host: str = HOST
    ) -> None:
        self.host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host  # noqa: S104 - address to connect to
        self.hub = hub
        self._servers = servers
        self._url_bases = dict(url_bases)

    @property
    def names(self) -> list[str]:
        return list(self._servers)

    @property
    def world(self) -> MockWorld:
        return self.hub.world

    def port(self, name: str) -> int:
        return self._servers[name].port

    def url(self, name: str) -> str:
        base = self._url_bases.get(name, "").strip("/")
        return f"http://{self.host}:{self.port(name)}" + (f"/{base}" if base else "")

    def control_url(self, name: str) -> str:
        return f"http://{self.host}:{self.port(name)}/__mock__"

    def credentials(self, name: str) -> dict[str, str]:
        w = self.hub.world
        if name in w.instances:
            return {"api_key": w.instances[name].api_key}
        if name == "prowlarr" and w.prowlarr is not None:
            return {"api_key": w.prowlarr.api_key}
        for p in w.plex:
            if p.name == name:
                return {"token": p.token}
        c = w.clients[name]
        out = {"password": c.password}
        if c.username is not None and c.kind != "deluge":
            out = {"username": c.username, **out}
        return out

    def calls(self, name: str) -> list[dict[str, Any]]:
        with self.hub.lock:
            return [dict(x) for x in self.hub.calls.get(name, [])]

    def requests(self, name: str) -> list[dict[str, Any]]:
        with self.hub.lock:
            return [dict(x) for x in self.hub.requests.get(name, [])]

    def file_requests(self, name: str) -> list[dict[str, Any]]:
        """Requests to download-client mock ``name`` that asked for per-torrent file lists (SPEC 4.4: listing must
        make none). Deluge: get_torrents_status with "files"; Transmission: torrent-get with "files"; qBittorrent:
        /api/v2/torrents/files."""
        out = []
        for r in self.requests(name):
            if r.get("rpc") in ("core.get_torrents_status", "torrent-get"):
                if "files" in (r.get("keys") or r.get("fields") or []):
                    out.append(r)
            elif str(r.get("path", "")).endswith("/api/v2/torrents/files"):
                out.append(r)
        return out

    def set_world(self, world: MockWorld) -> None:
        """Replace the state of all mocks (recorded calls are kept; use load() for a clean slate)."""
        self.hub.set_world(world)

    def load(self, world: MockWorld) -> None:
        """Replace the world and clear calls, request log, faults and sessions (reuse running servers)."""
        self.hub.set_world(world, clear_records=True)

    def reset(self) -> None:
        self.hub.reset()

    def advance(self, **delta: float) -> None:
        """Let time pass in every mock (``days=5``): dates move into the past, seeding torrents gain seed time."""
        self.hub.advance(timedelta(**delta).total_seconds())

    def set_fault(
        self,
        name: str,
        mode: str | None,
        paths: Sequence[str] = (),
        *,
        count: int | None = None,
        delay_s: float = 3.0,
        after: int = 0,
    ) -> None:
        with self.hub.lock:
            if mode is None:
                self.hub.faults.pop(name, None)
            else:
                self.hub.faults[name] = Fault(mode=mode, paths=list(paths), count=count, delay_s=delay_s, after=after)

    def expire_sessions(self, name: str) -> None:
        with self.hub.lock:
            self.hub.sessions.pop(name, None)

    def control(self, name: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Call a mock's HTTP control API (what the e2e tests do from outside)."""
        with httpx.Client(base_url=self.control_url(name), trust_env=False) as c:
            return c.request(method, path, **kwargs)

    def stop(self) -> None:
        self.hub.stopping.set()
        for s in self._servers.values():  # signal all first, then join: shutdowns overlap
            s.server.should_exit = True
            s.server.force_exit = True  # do not wait for idle keep-alive connections
        for s in self._servers.values():
            s.stop()


def _start(
    world: MockWorld,
    names: Sequence[str] | None,
    kinds: Sequence[str] | None,
    ports: Mapping[str, int] | None,
    url_bases: Mapping[str, str] | None,
    host: str = HOST,
) -> RunningMocks:
    hub = MockHub(world=world)
    wanted_kinds = set(kinds) if kinds is not None else set(ALL_KINDS)
    # entries may also be instance/client names from the world ("sonarr-anime"): map them to their kind
    by_name = {n: s.kind for n, s in world.instances.items()} | {n: c.kind for n, c in world.clients.items()}
    by_name |= {p.name: "plex" for p in world.plex}
    wanted_kinds = {by_name.get(k, k) if k not in ALL_KINDS else k for k in wanted_kinds}
    unknown = wanted_kinds - set(ALL_KINDS)
    if unknown:
        raise ValueError(f"unknown mock kinds {sorted(unknown)}")
    if names is None:
        for k in wanted_kinds:  # make sure every requested default mock exists, even with an empty world
            if k in ("sonarr", "radarr"):
                if not any(s.kind == k for s in world.instances.values()):
                    world.add_instance(k, k)  # type: ignore[arg-type]
            elif k == "prowlarr":
                world.add_prowlarr()
            elif k == "plex":
                if not world.plex:
                    world.add_plex()
            elif not any(c.kind == k for c in world.clients.values()):
                world.add_client(k, k)  # type: ignore[arg-type]
        names = [n for n, s in world.instances.items() if s.kind in wanted_kinds]
        names += [n for n, c in world.clients.items() if c.kind in wanted_kinds]
        names += [p.name for p in world.plex if "plex" in wanted_kinds]
        names += ["prowlarr"] if "prowlarr" in wanted_kinds else []
        hub.initial = world.model_dump_json()
    servers: dict[str, _Server] = {}
    try:
        for n in names:
            app = create_app(hub, n, url_base=(url_bases or {}).get(n, ""))
            s = _Server(app, (ports or {}).get(n, 0), host)
            s.start()
            servers[n] = s
    except BaseException:
        for s in servers.values():
            s.stop()
        raise
    return RunningMocks(hub, servers, url_bases or {}, host)


@contextmanager
def start_mocks(
    world: MockWorld | None = None,
    kinds: Sequence[str] | None = None,
    *,
    names: Sequence[str] | None = None,
    ports: Mapping[str, int] | None = None,
    url_bases: Mapping[str, str] | None = None,
) -> Iterator[RunningMocks]:
    """Start one mock per instance/client in ``world`` whose kind is in ``kinds`` (default: all five),
    on ephemeral 127.0.0.1 ports unless ``ports`` maps a name to a port. ``url_bases`` maps a name to a URL
    base such as "/sonarr" (requests outside it get 404, like a reverse-proxied app)."""
    running = _start(world if world is not None else MockWorld(), names, kinds, ports, url_bases)
    try:
        yield running
    finally:
        running.stop()


def run_forever(
    world: MockWorld,
    *,
    kinds: Sequence[str] | None = None,
    ports: Mapping[str, int] | None = None,
    url_bases: Mapping[str, str] | None = None,
    host: str = HOST,
) -> RunningMocks:
    """Start mocks without a context manager (CLI); call .stop() when done. ``host`` is the bind address."""
    return _start(world, None, kinds, ports, url_bases, host)
