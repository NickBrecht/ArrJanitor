"""E2E: structured log events (SPEC 11.1). Two questions: what leaves the machine, and can a receiver that is dead, slow
or insane disturb a removal. The receivers keep raw bytes, and the secrets are looked for in those."""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from arrjanitor.contracts.events import PRIVATE_FIELDS, PUBLIC_FIELDS, EventName

from .harness import ADMIN, Stack
from .log_servers import Tcp, Udp, event, free_port
from .safety import (
    DAY,
    LONE,
    announce,
    approve,
    base,
    cand,
    company,
    confirm,
    lone,
    movie,
    preview,
    removes,
    settle,
    start,
    turn_on,
    unseeded,
)
from .second_opinion import ask, open_defect

PROTOCOLS = ("gelf_udp", "gelf_tcp", "syslog_udp", "syslog_tcp")
PASSKEY = announce("x")[0].split("/")[3]
bombed = pytest.mark.parametrize("backend_env", ["logbomb"], indirect=True)
STANDARD = {"event", "message", "level", "app", "app_version", "ts", "timestamp", "logger"}


@contextlib.contextmanager
def receiver(protocol: str, how: str = "collect", port: int = 0) -> Iterator[Udp | Tcp]:
    r = Udp(port) if protocol.endswith("udp") else Tcp(how, port)
    try:
        yield r
    finally:
        r.close()


def send_to(s: Stack, protocol: str, port: int, **kw: Any) -> dict[str, Any]:
    body = {"enabled": True, "protocol": protocol, "host": "127.0.0.1", "port": port, **kw}
    out = ask(s, "PATCH", "/logging", body)
    assert out["remote"]["enabled"] is True and out["remote"]["port"] == port, out
    return out


def drained(s: Stack, r: Udp | Tcp, timeout: float = 15) -> list[bytes]:
    """Everything the server had to send has arrived."""
    end = time.monotonic() + timeout
    seen = -1
    while time.monotonic() < end:
        st = s.api.get("/logging")["status"]
        if st and st["queued"] == 0 and len(r.frames()) == seen:
            return r.frames()
        seen = len(r.frames())
        time.sleep(0.5)
    pytest.fail(f"still not sent: {s.api.get('/logging')}")


def library(mocks_mod: Any) -> tuple[Any, str]:
    """Something for every kind of event: ready, waiting, unregistered (its tracker's message holds a passkey)."""
    w = base(mocks_mod)
    movie(w, "Birch Harbor")
    unseeded(w, "Cedar Point", new=22 * DAY)
    dead = lone(w, "dead", name="Vanished.Harbor.2018.1080p.BluRay-GRP.mkv")
    w.set_tracker_status("deluge", dead, f"Error: {announce(LONE)[0]}: torrent not registered with this tracker")
    w.roles["dead"] = dead
    return w, dead


def private(s: Stack) -> set[str]:
    """What the owner has: names, titles, file names and hashes, as they could appear in any text."""
    out: set[str] = set()
    for c in s.world.clients.values():
        for t in c.torrents:
            stem = re.sub(r"\.(mkv|tar)$", "", t.name)
            out |= {t.hash, t.name, stem, stem.replace(".", " "), quote(t.name)}
            out |= {f.path.rsplit("/", 1)[-1] for f in t.files}
    for arr in s.world.instances.values():
        out |= {m.title for m in getattr(arr, "movies", [])}
    return {x.casefold() for x in out if len(x) > 5}


def secrets(s: Stack) -> set[str]:
    out = {s.api.api_key, ADMIN["password"], quote(ADMIN["password"]), PASSKEY, "Wrong-Pass-4711"}
    out |= {i.api_key for i in s.world.instances.values()} | {c.password for c in s.world.clients.values()}
    out |= {
        (s.backend.config_dir / n).read_text().strip() for n in ("setup-token",) if (s.backend.config_dir / n).exists()
    }
    m = re.search(r"Setup token: (\S+)", s.backend.log_text())
    return {str(x).casefold() for x in out | ({m[1]} if m else set()) if x}


def found(needles: set[str], frames: list[bytes]) -> set[str]:
    text = "\n".join(
        f.decode("utf-8", "replace") + "\n" + f.decode("unicode_escape", "replace") for f in frames
    ).casefold()  # fmt: skip
    return {n for n in needles if n in text}


def a_day_of_use(s: Stack, dead: str) -> None:
    """Removals, decisions, failures, logins, a forced removal, changed settings."""
    settle(s)
    approve(s, dead)
    ids = [c["id"] for c in s.candidates().values() if c["status"] == "pending_approval"]
    s.api.post(f"/candidates/{ids[0]}/exclude", expect={200, 409})
    s.settings(mode="auto")
    s.scan()
    p = preview(s, next(h for h, c in s.candidates().items() if c["status"] == "waiting"))
    confirm(s, p["token"])
    s.mocks.set_fault("radarr", "auth")
    s.scan(expect_status="partial")
    s.mocks.set_fault("radarr", None)
    s.mocks.set_fault("deluge", "bad_json")
    s.scan(expect_status="partial")
    s.mocks.set_fault("deluge", None)
    s.api.post("/auth/login", {"username": ADMIN["username"], "password": "Wrong-Pass-4711"}, expect={401, 403})
    s.api.post("/auth/login", ADMIN, expect=200)
    s.api.http.cookies.clear()
    s.api.post("/exclusions", {"kind": "hash", "value": dead}, expect=201)
    s.scan(dry_run=True)


LINES = [  # what a bug could log: (logger, text)
    ("arrjanitor.services.runner", "removing Amber.Coast.2019 failed"),
    ("arrjanitor.integrations.arr", "GET http://127.0.0.1/api/v3/history?apikey=mock-radarr-key failed"),
    ("httpx", "headers {'X-Api-Key': 'mock-radarr-key'}"),
    ("arrjanitor.integrations.clients", f"announce {announce(LONE)[0]} for {{hash}}"),
    ("uvicorn.error", "http://owner:mock-deluge@127.0.0.1/json refused {name}"),
]


def bomb(s: Stack, tmp_path: Path, lines: list[dict[str, Any]]) -> None:
    f = tmp_path / "bomb"
    (tmp_path / "bomb.new").write_text(json.dumps(lines))
    (tmp_path / "bomb.new").rename(f)
    end = time.monotonic() + 60
    while f.exists():
        assert time.monotonic() < end, "the server did not log the lines"
        time.sleep(0.05)


def bug_lines(s: Stack) -> list[dict[str, Any]]:
    t = next(iter(s.world.clients.values())).torrents[0]
    return [
        {"logger": lg, "text": x.replace("{hash}", t.hash).replace("{name}", t.name), "how": how}
        for lg, x in LINES
        for how in ("message", "args", "stack", "exception")
    ]


# --------------------------------------------------------------------------------------------- what leaves the machine


@bombed
@pytest.mark.parametrize("names", [False, True])
@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_what_a_receiver_gets(stack, mocks_mod, tmp_path, protocol, names):
    w, dead = library(mocks_mod)
    s, r = start(stack, w, mode="manual")
    turn_on(s, r)
    with receiver(protocol) as got:
        send_to(s, protocol, got.port, include_names=names, min_level="debug")
        a_day_of_use(s, dead)
        bomb(s, tmp_path, bug_lines(s))
        frames = drained(s, got)
        frames += [x if isinstance(x, bytes) else b"" for x in ([got.raw()] if isinstance(got, Tcp) else got.got)]
        assert not found(secrets(s), frames), found(secrets(s), frames)
        events = [event(f, protocol) for f in got.frames()]
    kinds = {e["event"] for e in events}
    assert kinds <= {str(e) for e in EventName}, kinds
    want = {"run_started", "run_finished", "action", "user_decision", "candidate_status", "config_changed", "auth"}
    assert want | {"force", "log"} <= kinds, want - kinds
    assert all(e["app"] == "arrjanitor" and e["app_version"] for e in events)
    fields = {re.sub("^counts_.*", "counts", k) for e in events for k in e} - STANDARD  # a map is sent flat
    if names:
        assert fields <= PUBLIC_FIELDS | PRIVATE_FIELDS, fields - PUBLIC_FIELDS - PRIVATE_FIELDS
        assert dead in {e.get("torrent_hash") for e in events}, "the switch does something"
    else:
        assert fields <= PUBLIC_FIELDS, fields - PUBLIC_FIELDS
        assert not found(private(s), frames), found(private(s), frames)
    texts = {e["message"].casefold() for e in events}
    assert not [m for m in texts if any(p in m for p in private(s))], "the sentence is safe with or without names"
    removed = {e["activity_id"] for e in events if e["event"] == "action" and e.get("result") == "ok"}
    assert removed == {a["id"] for a in s.audit(event="action") if a["result"] == "ok"} and len(removed) == len(
        removes(s)
    )


def test_every_activity_entry_once(stack, mocks_mod):
    """Handed over after the commit, never twice, never one that is not in Activity."""
    w, dead = library(mocks_mod)
    s, r = start(stack, w, mode="manual")
    turn_on(s, r)
    with receiver("gelf_tcp") as got:
        send_to(s, "gelf_tcp", got.port, min_level="debug")
        first = max(a["id"] for a in s.audit())
        a_day_of_use(s, dead)
        drained(s, got)
        ids = [e["activity_id"] for e in (event(f, "gelf_tcp") for f in got.frames()) if e.get("activity_id")]
    known = {str(e) for e in EventName}
    want = {a["id"] for a in s.audit(include_dry_run="true") if a["id"] > first and a["event"] in known}
    assert len(ids) == len(set(ids)), "sent twice"
    assert want <= set(ids), [a for a in s.audit() if a["id"] in want - set(ids)][:5]
    assert set(ids) <= {a["id"] for a in s.audit(include_dry_run="true")}


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_the_local_log(tmp_path, mocks_mod, fmt):
    """One JSON object per line on request. The setup token is there once, for the owner, and no receiver gets it."""
    from .harness import Api, BackendProcess

    with receiver("gelf_tcp") as got:
        b = BackendProcess(tmp_path / "config", extra_env={"ARRJANITOR_LOG_FORMAT": fmt}).start()
        try:
            token = (b.config_dir / "setup-token").read_text().strip()
            api = Api(b.base_url)
            api.bootstrap(token)
            s = Stack(api=api, backend=b, mocks=None, world=mocks_mod.MockWorld(), kinds=())
            send_to(s, "gelf_tcp", got.port, min_level="debug", include_names=True)
            s.settings(max_actions_per_run=7)
            drained(s, got)
            api.close()
        finally:
            b.stop()
        out = [x for x in b.log_path.read_text().splitlines() if x.strip()]
        assert sum(token in x for x in out) == 1 and token.encode() not in got.raw()
    if fmt == "json":
        lines = [json.loads(x) for x in out]
        assert {"app_started", "config_changed"} <= {x.get("fields", {}).get("event") for x in lines}, out[:3]
    else:
        assert not any(x.startswith("{") for x in out)


# ----------------------------------------------------------------------------------- it cannot hurt a run (or anything)

BAD = {
    "tcp refused": ("gelf_tcp", None),
    "syslog refused": ("syslog_tcp", None),
    "accepts, never reads": ("gelf_tcp", "silent"),
    "syslog, never reads": ("syslog_tcp", "silent"),
    "connecting hangs": ("gelf_tcp", "full"),
    "resets": ("syslog_tcp", "reset"),
    "sends garbage": ("gelf_tcp", "garbage"),
    "garbage instead of tls": ("syslog_tcp", "garbage tls"),
    "udp, nobody there": ("gelf_udp", None),
    "syslog udp, nobody there": ("syslog_udp", None),
}


@bombed
@pytest.mark.parametrize("how", BAD)
def test_a_bad_receiver_never_disturbs_a_removal(stack, mocks_mod, tmp_path, how):
    protocol, kind = BAD[how]
    w = base(mocks_mod, protector=False)
    todo = [w.roles["original"], *(movie(w, x)[0] for x in ("Birch Harbor", "Cedar Point", "Dune Road"))]
    s, _ = start(stack, w, mode="manual")
    s.scan()
    tls = {"tls": True, "verify_tls": False} if kind == "garbage tls" else {}
    with contextlib.ExitStack() as es:
        r = es.enter_context(receiver(protocol, kind.split()[0])) if kind else None
        send_to(s, protocol, r.port if r else free_port(), include_names=True, min_level="debug", **tls)
        # about 15 MB: more than any buffer on the way takes, and more events than the queue holds
        text = "x" * 500
        bomb(s, tmp_path, [{"logger": "arrjanitor.e2e", "text": text, "how": "message", "times": 30_000}])
        began = time.monotonic()
        t = time.monotonic()
        s.api.get("/dashboard")
        assert time.monotonic() - t < 2
        s.settings(mode="auto")
        run = s.scan()
        took = time.monotonic() - began
        assert run["status"] == "succeeded" and sorted(removes(s)) == sorted((h, True) for h in todo), run
        assert took < 40, took  # 5 s of waiting and a confirmation; the same without a target
        assert all(cand(s, h)["status"] == "done" for h in todo)
        st = s.api.get("/logging")["status"]
        assert st["queued"] <= 10_000, st
        if protocol.endswith("tcp") and kind not in ("silent", "garbage"):
            assert st["last_error"] and st["last_error_at"] and s.api.get("/dashboard")["log_error"], st
            lines = [x for x in s.backend.log_text().splitlines() if " WARNING " in x and "arrjanitor.e2e" not in x]
            about = {x for x in lines if re.search(r"log (target|events|server|receiver)|remote log", x, re.I)}
            assert about, lines[-5:]
            if kind != "reset":
                assert len(about) <= 2, about
        if kind in ("silent", "full") or (kind is None and protocol.endswith("tcp")):
            assert st["dropped"] > 0, st
        began = time.monotonic()
        s.backend.stop()
        assert time.monotonic() - began < 6 and s.backend.proc.returncode in (0, -15), "2 s for what is left"
        s.backend.start()
        assert s.api.get("/logging")["remote"]["enabled"] is True


def test_a_receiver_that_comes_back(stack, mocks_mod):
    w = base(mocks_mod, protector=False)
    s, r = start(stack, w, mode="manual")
    port = free_port()
    send_to(s, "gelf_tcp", port)
    s.scan()
    time.sleep(3)
    assert s.api.get("/dashboard")["log_error"]
    with receiver("gelf_tcp", port=port) as got:
        end = time.monotonic() + 75  # pauses grow to 60 s
        while not got.frames() and time.monotonic() < end:
            time.sleep(0.5)
        kinds = [event(f, "gelf_tcp")["event"] for f in drained(s, got)]
        assert "run_finished" in kinds, "what was waiting is sent"
        assert s.api.get("/dashboard")["log_error"] is None
        assert "log_dropped" not in kinds, "that one is local only"


def test_a_receiver_that_closes_every_connection_is_reported_once(stack, mocks_mod):
    s, _ = start(stack, base(mocks_mod), mode="manual")
    with receiver("syslog_tcp", "reset") as got:
        send_to(s, "syslog_tcp", got.port, min_level="debug")
        for _ in range(4):
            s.scan()
            time.sleep(2)
        lines = [x for x in s.backend.log_text().splitlines() if " WARNING " in x and str(got.port) in x]
    n = len({x[:23] for x in lines})
    open_defect(n <= 2, f"one warning when it starts, not one per attempt: {n}")


def test_a_source_that_fails_is_an_event(stack, mocks_mod):
    s, _ = start(stack, base(mocks_mod), mode="manual")
    with receiver("gelf_tcp") as got:
        send_to(s, "gelf_tcp", got.port, min_level="debug")
        s.mocks.set_fault("radarr", "auth")
        s.scan(expect_status="partial")
        kinds = {event(f, "gelf_tcp")["event"] for f in drained(s, got)}
    assert "run_finished" in kinds
    open_defect({"source_failed", "source_read"} <= kinds, "source_read and source_failed are named but never sent")


def test_the_test_button(stack, mocks_mod):
    s, _ = start(stack, base(mocks_mod))
    for protocol in PROTOCOLS:
        with receiver(protocol) as got:
            out = ask(s, "POST", "/logging/test", {"protocol": protocol, "host": "127.0.0.1", "port": got.port})
            time.sleep(0.5)
            assert out["ok"] is True and out["message"], out
            assert [event(f, protocol)["event"] for f in got.frames()] == ["log_test"]
    out = ask(s, "POST", "/logging/test", {"protocol": "gelf_tcp", "host": "127.0.0.1", "port": free_port()})
    assert out["ok"] is False and out["message"], out
    assert s.api.get("/logging")["remote"]["enabled"] is False, "testing saves nothing"


@pytest.mark.parametrize(
    "bad",
    [
        {"host": "169.254.169.254"},
        {"host": "metadata.google.internal"},
        {"host": ""},
        {"host": "http://127.0.0.1/x"},
        {"protocol": "gelf_udp", "tls": True},
        {"port": 0},
        {"protocol": "gelf_http"},
    ],
    ids=str,
)
def test_targets_that_are_refused(stack, mocks_mod, bad):
    s, _ = start(stack, base(mocks_mod))
    ask(s, "GET", "/logging")
    body = {"enabled": True, "protocol": "gelf_tcp", "host": "127.0.0.1", "port": 12201, **bad}
    r = s.api.http.patch("/logging", json=body, headers={"X-Api-Key": s.api.api_key})
    assert r.status_code in (400, 409, 422), r.text
    assert s.api.get("/logging")["remote"]["enabled"] is False


def test_off_sends_nothing(stack, mocks_mod):
    w = base(mocks_mod, protector=False)
    company(w, LONE)
    s, _ = start(stack, w, mode="manual")
    with receiver("gelf_udp") as got:
        send_to(s, "gelf_udp", got.port, min_level="warning")
        s.scan()
        time.sleep(1)
        assert not [f for f in got.frames() if event(f, "gelf_udp")["level"] > 4], "only warnings and worse"
        ask(s, "PATCH", "/logging", {"enabled": False})
        time.sleep(1)
        n = len(got.got)
        s.mocks.set_fault("deluge", "http500")
        s.scan(expect_status="partial")
        time.sleep(1)
        assert len(got.got) == n and s.api.get("/logging")["status"] is None
