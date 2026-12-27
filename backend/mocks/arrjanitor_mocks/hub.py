"""Shared state of a set of running mocks: the world, recorded calls, faults, sessions, request log."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .world import FileFault, MockWorld

FaultMode = Literal[
    "auth",
    "http500",
    "timeout",
    "bad_json",
    "slow",  # answer normally after delay_s (latency injection; the sleep is outside the world lock)
    # Sonarr/Radarr history only (answered normally, but the data changes):
    "shuffle_ties",  # same-date records come back in a random order on every request (unstable SQL sort)
    "insert_history",  # before answering, append one new grabbed record dated after the newest
    "delete_history",  # before answering, delete the oldest record (housekeeping while paging)
]


class Fault(BaseModel):
    mode: FaultMode | None = None
    paths: list[str] = []  # URL path prefixes (after any URL base) or JSON-RPC method names; [] = all
    count: int | None = None  # apply this many times, then clear; None = until changed
    after: int = 0  # let this many matching requests through first (e.g. fail only page 2 of a listing)
    delay_s: float = 3.0  # for "timeout"


class Advance(BaseModel):
    """Body of POST /__mock__/advance: how much time passes (summed)."""

    days: float = 0
    hours: float = 0
    seconds_: float = Field(0, alias="seconds")

    def total_seconds(self) -> float:
        return self.days * 86400 + self.hours * 3600 + self.seconds_


class BreakFiles(BaseModel):
    """Body of POST /__mock__/break_files on a download-client mock (see MockWorld.break_file_list)."""

    hash: str
    fault: FileFault | None = None
    index: int = 0


@dataclass
class MockHub:
    world: MockWorld
    initial: str = ""
    lock: threading.RLock = field(default_factory=threading.RLock)
    calls: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    requests: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    faults: dict[str, Fault] = field(default_factory=dict)
    sessions: dict[str, set[str]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)  # e.g. failed qBittorrent logins per mock
    stopping: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        if not self.initial:
            self.initial = self.world.model_dump_json()

    def set_world(self, world: MockWorld, *, clear_records: bool = False) -> None:
        with self.lock:
            self.world = world
            self.initial = world.model_dump_json()
            self.sessions.clear()
            self.counters.clear()
            if clear_records:
                self.calls.clear()
                self.requests.clear()
                self.faults.clear()

    def reset(self) -> None:
        with self.lock:
            self.world = MockWorld.model_validate_json(self.initial)
            self.calls.clear()
            self.requests.clear()
            self.faults.clear()
            self.sessions.clear()
            self.counters.clear()

    def advance(self, seconds: float) -> None:
        """Let time pass in the shared world (MockWorld.advance); recorded calls, sessions and faults stay."""
        with self.lock:
            self.world.advance(seconds=seconds)

    def record_call(self, name: str, method: str, params: Any) -> None:
        with self.lock:
            self.calls.setdefault(name, []).append({"method": method, "params": params})

    def log_request(self, name: str, entry: dict[str, Any]) -> None:
        with self.lock:
            self.requests.setdefault(name, []).append(entry)

    def take_fault(self, name: str, key: str) -> Fault | None:
        """Return the active fault for ``key`` (path or RPC method) and consume one use of it."""
        with self.lock:
            f = self.faults.get(name)
            if f is None or f.mode is None:
                return None
            if f.paths and not any(key == p or key.startswith(p) for p in f.paths):
                return None
            if f.after > 0:
                f.after -= 1
                return None
            if f.count is not None:
                f.count -= 1
                if f.count <= 0:
                    self.faults.pop(name, None)
            return f

    def sleep(self, seconds: float) -> None:
        self.stopping.wait(seconds)


def generic_fault_response(hub: MockHub, fault: Fault) -> Response | None:
    """http500 / bad_json / timeout handling common to every mock ("auth" is mock-specific)."""
    if fault.mode == "http500":
        return Response("Internal Server Error", status_code=500, media_type="text/plain")
    if fault.mode == "bad_json":
        return Response('{"records": [{"id": 1,', status_code=200, media_type="application/json")
    if fault.mode == "timeout":
        hub.sleep(fault.delay_s)
        return late_response()
    if fault.mode == "slow":
        hub.sleep(fault.delay_s)
    return None


def late_response() -> Response:
    """Answer sent after a "timeout" fault's delay. The request is NOT processed, so a late request can
    never mutate the world of a later test."""
    return Response("mock timeout", status_code=504, media_type="text/plain")


def install_control(app: FastAPI, hub: MockHub, name: str) -> None:
    """Unauthenticated control API (SPEC section 9), always at the root (ignores the URL base)."""

    @app.get("/__mock__/world")
    def get_world() -> JSONResponse:
        with hub.lock:
            return JSONResponse(hub.world.model_dump(mode="json"))

    @app.put("/__mock__/world")
    async def put_world(request: Request) -> JSONResponse:
        world = MockWorld.model_validate_json(await request.body())
        hub.set_world(world)
        return JSONResponse({"ok": True})

    @app.get("/__mock__/calls")
    def get_calls() -> JSONResponse:
        with hub.lock:
            return JSONResponse(list(hub.calls.get(name, [])))

    @app.get("/__mock__/requests")
    def get_requests() -> JSONResponse:
        with hub.lock:
            return JSONResponse(list(hub.requests.get(name, [])))

    @app.post("/__mock__/advance")
    def advance(step: Advance) -> JSONResponse:
        hub.advance(step.total_seconds())
        return JSONResponse({"ok": True, "anchor": hub.world.anchor.isoformat()})

    @app.post("/__mock__/break_files")
    def break_files(req: BreakFiles) -> JSONResponse:
        with hub.lock:
            if name not in hub.world.clients:
                return JSONResponse({"ok": False, "error": f"{name} is not a download client"}, status_code=404)
            try:
                hub.world.break_file_list(name, req.hash, req.fault, index=req.index)
            except (KeyError, IndexError) as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
        return JSONResponse({"ok": True})

    @app.post("/__mock__/reset")
    def reset() -> JSONResponse:
        hub.reset()
        return JSONResponse({"ok": True})

    @app.put("/__mock__/faults")
    def put_faults(fault: Fault) -> JSONResponse:
        with hub.lock:
            if fault.mode is None:
                hub.faults.pop(name, None)
            else:
                hub.faults[name] = fault
        return JSONResponse({"ok": True})

    @app.post("/__mock__/expire_sessions")
    def expire_sessions() -> JSONResponse:
        with hub.lock:
            hub.sessions.pop(name, None)
        return JSONResponse({"ok": True})


def strip_url_base(path: str, url_base: str) -> str | None:
    """Return the path below ``url_base`` or None if the request is outside it."""
    if not url_base:
        return path
    if path == url_base or path.startswith(url_base + "/"):
        return path[len(url_base) :] or "/"
    return None
