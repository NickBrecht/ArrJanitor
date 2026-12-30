"""End-to-end harness: real backend process + localhost mock servers, driven only via the REST API.

Pieces:
- ``BackendProcess``: ``python -m arrjanitor`` in a subprocess with a temp config dir, 127.0.0.1 and a free port,
  scheduler off. Its log is kept so tests can assert that no secret was ever written.
- ``Api``: httpx client for ``/api/v1``. ``bootstrap()`` does first-run setup with a session (exercising CSRF),
  regenerates the API key and from then on authenticates with ``X-Api-Key`` like an external client.
- ``Stack``: one backend + one ``start_mocks(world)`` context (SPEC section 9), with helpers to register the
  mocked services through the API, run scans and read what write calls each mock received.

No socket is opened to anything but 127.0.0.1 (SPEC section 10).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ADMIN = {"username": "admin", "password": "e2e correct horse"}
LOOPBACK = "127.0.0.1"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((LOOPBACK, 0))
        return s.getsockname()[1]


class PortTaken(RuntimeError):
    pass


class BackendProcess:
    """The real server, started the way the container starts it (minus the entrypoint)."""

    def __init__(
        self,
        config_dir: Path,
        *,
        port: int | None = None,
        extra_env: dict[str, str] | None = None,
        umask: int = 0o022,  # what the container's default UMASK gives the process before the app changes it
    ):
        self.config_dir = config_dir
        self.port = port or free_port()
        self.base_url = f"http://{LOOPBACK}:{self.port}"
        self.log_path = config_dir.parent / f"backend-{self.port}.log"
        self.extra_env = extra_env or {}
        self.umask = umask
        self.proc: subprocess.Popen[bytes] | None = None
        self.known = port is not None  # someone may use the address already

    def start(self, timeout: float = 30.0) -> BackendProcess:
        """Another process of the machine may take the free port before the server does; then with another port, or,
        when the address is known already (a restart), once more with the same one."""
        for _ in range(5):
            try:
                return self._start(timeout)
            except PortTaken:
                if not self.known:
                    self.port = free_port()
                    self.base_url = f"http://{LOOPBACK}:{self.port}"
                time.sleep(0.5)
        return self._start(timeout)

    def _start(self, timeout: float) -> BackendProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ARRJANITOR_")}
        env.update(
            {
                "ARRJANITOR_CONFIG_DIR": str(self.config_dir),
                "ARRJANITOR_HOST": LOOPBACK,
                "ARRJANITOR_PORT": str(self.port),
                "ARRJANITOR_LOG_LEVEL": "info",
                "ARRJANITOR_SCHEDULER": "false",
                "PYTHONUNBUFFERED": "1",
            }
        )
        env.update(self.extra_env)
        self.log_file = self.log_path.open("ab")
        self.proc = subprocess.Popen(  # noqa: S603 - fixed argv, our own interpreter and package
            [sys.executable, "-m", "arrjanitor"],
            env=env,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
            umask=self.umask,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.log_file.close()
                error = PortTaken if "address already in use" in self.log_text()[-3000:] else RuntimeError
                raise error(f"backend exited with {self.proc.returncode}:\n{self.log_text()}")
            try:
                if httpx.get(f"{self.base_url}/api/v1/health", timeout=1).status_code == 200:
                    self.known = True
                    return self
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        self.stop()
        raise RuntimeError(f"backend did not become healthy in {timeout}s:\n{self.log_text()}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        if getattr(self, "log_file", None):
            self.log_file.close()

    def kill(self) -> None:
        """Like a power cut: no shutdown code runs."""
        assert self.proc is not None
        self.proc.kill()
        self.proc.wait(10)
        self.log_file.close()

    def setup_token(self) -> str:
        """The one-time setup token (SPEC 8.2): ``<config>/setup-token``, cross-checked with the log line."""
        token = (self.config_dir / "setup-token").read_text().strip()
        assert token, "empty setup-token file"
        assert f"Setup token: {token}" in self.log_text(), "setup token not logged once at start"
        return token

    def log_text(self) -> str:
        texts = [self.log_path.read_text(errors="replace") if self.log_path.exists() else ""]
        app_log = self.config_dir / "logs" / "arrjanitor.log"
        if app_log.exists():
            texts.append(app_log.read_text(errors="replace"))
        return "\n".join(texts)


class ApiError(AssertionError):
    pass


class Api:
    def __init__(self, base_url: str):
        self.http = httpx.Client(base_url=f"{base_url}/api/v1", timeout=30)
        self.api_key: str | None = None

    def close(self) -> None:
        self.http.close()

    def request(self, method: str, path: str, *, expect: int | Iterable[int] | None = None, **kw: Any) -> Any:
        headers = kw.pop("headers", {})
        if self.api_key:
            headers.setdefault("X-Api-Key", self.api_key)
        r = self.http.request(method, path, headers=headers, **kw)
        ok = {expect} if isinstance(expect, int) else set(expect) if expect else None
        if (ok is None and r.status_code >= 400) or (ok is not None and r.status_code not in ok):
            raise ApiError(f"{method} {path} -> {r.status_code}: {r.text[:2000]}")
        return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else None

    def get(self, path: str, **kw: Any) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return self.request("POST", path, json=json, **kw)

    def patch(self, path: str, json: Any = None, **kw: Any) -> Any:
        return self.request("PATCH", path, json=json, **kw)

    def bootstrap(self, setup_token: str) -> str:
        """First-run setup as a browser would (setup token + session + CSRF), then switch to an API key."""
        state = self.get("/auth/state")
        assert state["setup_required"] is True, state
        session = self.post("/auth/setup", {**ADMIN, "setup_token": setup_token}, expect=201)
        csrf = session["csrf_token"]
        # Cookie-authenticated writes without the CSRF header must be refused.
        self.post("/settings/api-key/regenerate", expect=403)
        key = self.post("/settings/api-key/regenerate", headers={"X-CSRF-Token": csrf})["api_key"]
        self.http.cookies.clear()  # from here on: API key only, no session
        self.api_key = key
        assert self.get("/settings")["api_key"] == "********"
        return key

    def page(self, path: str, **params: Any) -> list[dict[str, Any]]:
        params.setdefault("page_size", 500)
        return self.get(path, params=params)["items"]


@dataclass
class Stack:
    """A running backend + mocks. ``ids`` maps mock names (e.g. "sonarr", "deluge") to API object ids."""

    api: Api
    backend: BackendProcess
    mocks: Any  # the object yielded by arrjanitor_mocks.start_mocks
    world: Any
    kinds: tuple[str, ...]
    ids: dict[str, int] = field(default_factory=dict)

    # -------------------------------------------------------------------------------- setup via API
    def register_all(self, path_mappings: dict[str, list[dict[str, str]]] | None = None) -> None:
        """Register every instance, client and media server of the world. ``path_mappings``: Plex name ->
        ``[{"server_prefix", "arr_prefix"}]``."""
        for name, inst in self.world.instances.items():
            body = {"name": name, "kind": inst.kind, "url": self.mocks.url(name), "api_key": inst.api_key}
            self.ids[name] = self.api.post("/instances", body, expect=201)["id"]
            assert self.api.post(f"/instances/{self.ids[name]}/test")["ok"] is True, name
        for name, c in self.world.clients.items():
            body = {
                "name": name,
                "kind": c.kind,
                "url": self.mocks.url(name),
                "username": c.username,
                "password": c.password,
            }
            self.ids[name] = self.api.post("/download-clients", body, expect=201)["id"]
            assert self.api.post(f"/download-clients/{self.ids[name]}/test")["ok"] is True, name
        for srv in getattr(self.world, "plex", []):
            body = {
                "name": srv.name,
                "kind": "plex",
                "url": self.mocks.url(srv.name),
                "token": srv.token,
                "path_mappings": (path_mappings or {}).get(srv.name, []),
            }
            self.ids[srv.name] = self.api.post("/media-servers", body, expect=201)["id"]
            res = self.api.post(f"/media-servers/{self.ids[srv.name]}/test")
            assert res["ok"] is True, (srv.name, res)

    def settings(self, **patch: Any) -> dict[str, Any]:
        return self.api.patch("/settings", patch)

    def default_rule(self) -> dict[str, Any]:
        return next(r for r in self.api.get("/rules") if r["is_default"])

    # ---------------------------------------------------------------------------------------- runs
    def wait_run(self, run_id: int, timeout: float = 240.0) -> dict[str, Any]:
        """Runs that act list every client again (SPEC 4.6 L4): 5 s apart, 30 s while a known torrent is missing, up
        to 4 lists, then confirm each removal. Hence the long default."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.api.get(f"/runs/{run_id}")
            if run["status"] != "running":
                return run
            time.sleep(0.1)
        raise AssertionError(f"run {run_id} still running after {timeout}s")

    def scan(self, *, dry_run: bool = False, expect_status: str | set[str] = "succeeded") -> dict[str, Any]:
        run = self.wait_run(self.api.post("/runs", {"dry_run": dry_run}, expect=202)["id"])
        allowed = {expect_status} if isinstance(expect_status, str) else expect_status
        assert run["status"] in allowed, run
        return run

    def wait_apply(self, run_id: int | None) -> dict[str, Any]:
        assert run_id is not None, "approve did not start an apply run"
        return self.wait_run(run_id)

    # ----------------------------------------------------------------------------------- reading
    def torrents(self) -> dict[str, dict[str, Any]]:
        return {t["hash"]: t for t in self.api.page("/torrents")}

    def candidates(self) -> dict[str, dict[str, Any]]:
        return {c["hash"]: c for c in self.api.page("/candidates")}

    def audit(self, **params: Any) -> list[dict[str, Any]]:
        return self.api.page("/audit", **params)

    def calls(self, kind: str) -> list[dict[str, Any]]:
        return list(self.mocks.calls(kind))

    def writes(self) -> dict[str, list[dict[str, Any]]]:
        """Every write call any mock received. Mocks record only mutating calls (SPEC 9); anything recorded that
        is not a known read method counts as a write, so an unknown new write method cannot slip through."""
        out: dict[str, list[dict[str, Any]]] = {}
        for k in self.kinds:
            calls = [c for c in self.calls(k) if c.get("method") not in _READ_METHODS]
            if calls:
                out[k] = calls
        return out


# Read-only RPC methods that a mock might (wrongly) record; never counted as writes.
_READ_METHODS = {
    "auth.login",
    "auth.check_session",
    "web.connected",
    "web.get_hosts",
    "web.connect",
    "daemon.get_version",
    "core.get_torrents_status",
    "core.get_enabled_plugins",
    "label.get_labels",
    "session-get",
    "torrent-get",
}


def remove_calls(stack: Stack, kind: str = "deluge") -> list[tuple[str, bool]]:
    """(hash, delete_data) for every remove call a client mock received, normalized across kinds."""
    out: list[tuple[str, bool]] = []
    for c in stack.calls(kind):
        m, p = c.get("method"), c.get("params")
        if kind == "deluge" and m == "core.remove_torrent":
            out.append((str(p[0]).lower(), bool(p[1])))
        elif kind == "qbittorrent" and m == "torrents/delete":
            for h in str(p.get("hashes", "")).split("|"):
                out.append((h.lower(), str(p.get("deleteFiles", "false")).lower() == "true"))
        elif kind == "transmission" and m == "torrent-remove":
            for h in p.get("ids", []):
                out.append((str(h).lower(), bool(p.get("delete-local-data", False))))
    return out


# ------------------------------------------------------------------------------------------------- moving clock

CLOCK_DIR = Path(__file__).parent / "clock"


class Clock:
    """The server's wall clock (see clock/sitecustomize.py). The mocks and the test keep the real time."""

    def __init__(self, path: Path):
        self.path = path
        self.offset(0)

    def offset(self, seconds: float) -> None:
        tmp = self.path.with_suffix(".new")
        tmp.write_text(repr(float(seconds)))
        tmp.replace(self.path)  # the server never reads half a number

    def now(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=float(self.path.read_text()))

    def set(self, when: datetime) -> None:
        self.offset((when - datetime.now(UTC)).total_seconds())

    def forward(self, delta: timedelta) -> None:
        self.offset(float(self.path.read_text()) + delta.total_seconds())

    def env(self) -> dict[str, str]:
        path = os.pathsep.join(x for x in (str(CLOCK_DIR), os.environ.get("PYTHONPATH", "")) if x)
        return {"AJ_E2E_CLOCK": str(self.path), "PYTHONPATH": path}
