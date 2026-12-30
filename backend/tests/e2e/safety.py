"""Shared pieces of the rc.5 safety tests (SPEC 4.6, 5.7, 6.4c, 6.6, 7): the "Amber Coast" library in any client,
switching client faults on a running mock, and moving stored times back (the app's clock is the real one).

Every test asserts on ``removes(s)``: what the client was told to do, hash and delete-data flag.
"""

from __future__ import annotations

import importlib
import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from .harness import Stack, remove_calls

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
GB = 1_000_000_000
CLIENTS = ("deluge", "qbittorrent", "transmission")
TRACKER_A = "tracker-a.example.org"
TRACKER_B = "tracker-b.example.net"
TRACKER_C = "tracker-c.example.com"
LONE = "tracker-lone.example.net"  # only used by the torrent under test and its company
UNREGISTERED = "Error: Unregistered torrent"
READY = {"eligible", "pending_approval", "approved"}


def announce(host: str) -> list[str]:
    return [f"https://{host}/0f1e2d3c4b5a69788796a5b4c3d2e1f0/announce"]


def scenario(mocks_mod: Any, name: str) -> Any:
    return importlib.import_module(f"{mocks_mod.__name__}.scenarios").SCENARIOS[name]()


def movie(w: Any, title: str, *, client: str = "deluge", old: timedelta = 60 * DAY, new: timedelta | None = 20 * DAY):
    """(old hash, new hash): a movie whose old torrent was replaced ``new`` ago (None: still current).
    The size depends on the title: equal sizes would look like the same release."""
    mod = importlib.import_module("arrjanitor_mocks.cross_seed_scenarios")
    _, a, b = mod._single_movie(
        w, title, 2019, size=4_812_345_678 + sum(title.encode()), old_age=old, new_age=new, client=client
    )
    return a, b


def base(mocks_mod: Any, client: str = "deluge", *, extra: int = 4, protector: bool = True) -> Any:
    """The library of the ``safety_*`` scenarios in any client: ``original`` is superseded and eligible,
    ``protector`` (last in the list) is a cross-seed of it at the same path, ``extra`` torrents are unrelated."""
    w = mocks_mod.MockWorld()
    a, b = movie(w, "Amber Coast", client=client)
    more = [
        w.add_torrent(
            client,
            f"Open.Dataset.{n:02d}.tar",
            size=n * GB,
            added_at=w.anchor - 90 * DAY,
            trackers=announce(TRACKER_C),
            label="manual",
        )
        for n in range(1, extra + 1)
    ]
    w.roles = {"original": a, "upgrade": b}
    w.roles |= {f"extra{n}": h for n, h in enumerate(more, 1)}
    if protector:
        w.roles["protector"] = w.add_cross_seed(
            client, a, tracker_host=TRACKER_B, added_at=w.anchor - 50 * DAY, ratio=0.4
        )
    return w


def start(stack: Any, world: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
    """Stack with the rule the scenario notes assume (14 days or ratio 1.0, 96 h grace, remove with data)."""
    roles = dict(world.roles)
    s: Stack = stack(world)
    s.api.patch(
        f"/rules/{s.default_rule()['id']}",
        {"min_seed_time_hours": 336, "min_ratio": 1.0, "seed_requirement": "any", "grace_hours": 96},
    )
    if settings:
        s.settings(**settings)
    return s, roles


def client_state(s: Stack, name: str = "deluge") -> Any:
    return s.mocks.world.clients[name]


@contextmanager
def world(s: Stack) -> Iterator[Any]:
    """The mocks' live world, locked, for changes a user or a client makes between two scans."""
    with s.mocks.hub.lock:
        yield s.mocks.world


def set_client(s: Stack, name: str = "deluge", **fields: Any) -> None:
    with world(s) as w:
        for k, v in fields.items():
            assert k in type(w.clients[name]).model_fields, k
            setattr(w.clients[name], k, v)


def take_out(s: Stack, *hashes: str, client: str = "deluge") -> list[Any]:
    """Remove torrents by hand in the client; returns them so that a test can put them back."""
    with world(s) as w:
        gone = [w.torrent(client, h) for h in hashes]
        w.clients[client].torrents = [t for t in w.clients[client].torrents if t.hash not in set(hashes)]
    return gone


def put_back(s: Stack, torrents: list[Any], client: str = "deluge") -> None:
    with world(s) as w:
        w.clients[client].torrents.extend(torrents)


def tracker(s: Stack, h: str, status: str, client: str = "deluge") -> None:
    with world(s) as w:
        w.set_tracker_status(client, h, status)


def removes(s: Stack) -> list[tuple[str, bool]]:
    """(hash, delete_data) of every removal any client mock was asked for, in order per client."""
    out: list[tuple[str, bool]] = []
    for name in s.world.clients:
        assert name in CLIENTS, name
        out += remove_calls(s, name)
    return out


def only_removals(s: Stack) -> None:
    """Nothing but removals was written anywhere (no pause, no tag, nothing to the arrs)."""
    allowed = {"core.remove_torrent", "torrents/delete", "torrent-remove"}
    other = {k: [c for c in v if c["method"] not in allowed] for k, v in s.writes().items()}
    assert not any(other.values()), other


def codes(x: dict[str, Any]) -> list[str]:
    return [r["code"] for r in x["reasons"]]


def client_out(s: Stack, name: str = "deluge") -> dict[str, Any]:
    return next(c for c in s.api.get("/download-clients") if c["id"] == s.ids[name])


def full_listings(s: Stack, name: str = "deluge") -> int:
    return s.mocks.world.clients[name].listings


@contextmanager
def offline_db(s: Stack) -> Iterator[sqlite3.Connection]:
    """The database with the server stopped (SPEC 3: nobody else opens it while the app runs)."""
    s.backend.stop()
    con = sqlite3.connect(s.backend.config_dir / "arrjanitor.db")
    try:
        yield con
        con.commit()
    finally:
        con.close()
        s.backend.start()


def shift_back(s: Stack, table: str, column: str, delta: timedelta, hashes: set[str] | None = None) -> int:
    """Move a stored time into the past, as if ``delta`` had gone by. Returns the number of rows changed."""
    with offline_db(s) as con:
        rows = con.execute(f"select rowid, hash, {column} from {table} where {column} is not null").fetchall()  # noqa: S608
        n = 0
        for rowid, h, value in rows:
            if hashes is None or h in hashes:
                new = (datetime.fromisoformat(value) - delta).strftime("%Y-%m-%d %H:%M:%S.%f")
                con.execute(f"update {table} set {column} = ? where rowid = ?", (new, rowid))  # noqa: S608
                n += 1
    return n


def rows(s: Stack, table: str) -> int:
    with offline_db(s) as con:
        return con.execute(f"select count(*) from {table}").fetchone()[0]  # noqa: S608


# ------------------------------------------------------------------------------------- unregistered (SPEC 5.7)


def turn_on(s: Stack, r: dict[str, str], **settings: Any) -> tuple[Stack, dict[str, str]]:
    """The feature on, with 2 scans and 1 hour unless ``settings`` say otherwise."""
    s.settings(**{"clean_unregistered": True, "unregistered_min_scans": 2, "unregistered_min_hours": 1, **settings})
    return s, r


def company(w: Any, host: str, *, client: str = "deluge", n: int = 40) -> None:
    """``n`` working torrents on ``host``, once. A tracker needs more than 10 answering torrents per deleted one,
    otherwise the deleted one is held (SPEC 5.7 U5); this is what an ordinary tracker looks like."""
    if n and f"company-{host}-0" not in w.roles:
        for i in range(n):
            lone(w, f"company-{host}-{i}", client=client, status="Announce OK", host=host, company_size=0)


def lone(
    w: Any,
    role: str,
    *,
    client: str = "deluge",
    status: str = UNREGISTERED,
    host: str = LONE,
    name: str = "",
    company_size: int = 40,
) -> str:
    """A complete torrent no arr knows, whose tracker says ``status``; ``company_size`` others there work."""
    h = w.add_torrent(
        client,
        name or f"Invented.{role.replace(' ', '.')}.2020.1080p-GRP.mkv",
        size=GB,
        added_at=w.anchor - 30 * DAY,
        trackers=announce(host),
        label="manual",
    )
    w.set_tracker_status(client, h, status)
    w.roles[role] = h
    company(w, host, client=client, n=company_size)
    return h


def age(s: Stack, delta: timedelta) -> None:
    """As if ``delta`` had passed since the last scan: every time the feature stores, streaks, tracker holds and what
    was looked up through Prowlarr."""
    with offline_db(s) as con:
        for table in ("unregistered_watch", "tracker_host_state", "listing_search"):
            cols = [r[1] for r in con.execute(f"pragma table_info({table})") if "DATETIME" in r[2].upper()]
            assert cols, table
            for col in cols:
                for rowid, value in con.execute(f"select rowid, {col} from {table}").fetchall():  # noqa: S608
                    if value is not None:
                        new = (datetime.fromisoformat(value) - delta).strftime("%Y-%m-%d %H:%M:%S.%f")
                        con.execute(f"update {table} set {col} = ? where rowid = ?", (new, rowid))  # noqa: S608
        if any(r[1] == "hold_state" for r in con.execute("pragma table_info(tracker_host_state)")):  # 2.1.0-rc.2
            held = "select rowid, hold_state from tracker_host_state where hold_state is not null"
            for rowid, value in con.execute(held).fetchall():
                state = json.loads(value)
                for x in state["trouble"]:
                    x[2] = (datetime.fromisoformat(x[2]) - delta).isoformat() if x[2] else None
                con.execute("update tracker_host_state set hold_state = ? where rowid = ?", (json.dumps(state), rowid))


def settle(s: Stack, delta: timedelta = 2 * HOUR) -> None:
    """Two scans with ``delta`` between them: every torrent that stays unregistered is confirmed after that."""
    s.scan()
    age(s, delta)
    s.scan()


def approve(s: Stack, h: str, body: dict[str, Any] | None = None, **kw: Any) -> Any:
    out = s.api.post(f"/candidates/{s.candidates()[h]['id']}/approve", body, **kw)
    if out and out.get("apply_run_id"):
        s.wait_apply(out["apply_run_id"])
    return out


# ------------------------------------------------------------------- rc.6: approving in advance, forced removal


def set_torrent(s: Stack, h: str, client: str = "deluge", **fields: Any) -> None:
    """Change what the client reports about one torrent (``seeding_time_s``, ``ratio``, ``files``, ...)."""
    with world(s) as w:
        t = w.torrent(client, h)
        for k, v in fields.items():
            assert k in type(t).model_fields, k
            setattr(t, k, v)


def unseeded(
    w: Any, title: str, *, client: str = "deluge", seeded: timedelta = 5 * DAY, new: timedelta = 20 * DAY
) -> str:
    """A replaced movie whose old torrent waits only for its seed time (``seeded`` of 14 days, ratio 0.1)."""
    a, _ = movie(w, title, client=client, new=new)
    t = w.torrent(client, a)
    t.seeding_time_s, t.ratio, t.uploaded = int(seeded.total_seconds()), 0.1, int(t.size * 0.1)
    return a


def make_ready(s: Stack, *hashes: str, client: str = "deluge") -> None:
    """The seed time is met now."""
    for h in hashes:
        set_torrent(s, h, client, seeding_time_s=int((30 * DAY).total_seconds()))


def cand(s: Stack, h: str) -> dict[str, Any]:
    return s.candidates()[h]


def in_advance(s: Stack, *hashes: str, expect: int | None = None, **body: Any) -> None:
    for h in hashes:
        out = s.api.post(f"/candidates/{cand(s, h)['id']}/approve", {"in_advance": True, **body}, expect=expect)
        if expect is None:
            assert out["apply_run_id"] is None, "approving in advance must not start anything"
            assert out["candidate"]["advance_approval"] is not None, out


def preview(s: Stack, *hashes: str, expect: int | None = None, **item: Any) -> dict[str, Any]:
    ids = [cand(s, h)["id"] for h in hashes]
    return s.api.post("/candidates/force/preview", {"items": [{"id": i, **item} for i in ids]}, expect=expect)


def confirm(s: Stack, token: str) -> dict[str, Any]:
    """POST the token and wait for the outcome."""
    out = s.api.post("/candidates/force", {"token": token}, expect=202)
    deadline = time.monotonic() + 240
    while out["status"] in ("queued", "running"):
        assert time.monotonic() < deadline, out
        time.sleep(0.2)
        out = s.api.get(f"/candidates/force/{out['id']}")
    return out


def force(s: Stack, *hashes: str, **item: Any) -> dict[str, Any]:
    p = preview(s, *hashes, **item)
    assert p["token"] and p["refused"] is None and not any(i["blockers"] for i in p["items"]), p
    return confirm(s, p["token"])


class Watch:
    """Judges every removal at the moment the client is asked for it, from the mocks' own state and independent of what
    the server says. ``wrong`` collects violations; ``granted`` is what the owner allows now: hash -> may delete it."""

    def __init__(self, s: Stack):
        self.s, self.wrong, self.granted, self.removed = s, [], {}, []
        self._record = s.mocks.hub.record_call
        s.mocks.hub.record_call = self._call

    def _call(self, name: str, method: str, params: Any) -> None:
        before = len(self.s.calls(name))
        self._record(name, method, params)
        if len(self.s.calls(name)) > before and name in self.s.world.clients:
            calls = remove_calls(self.s, name)
            done = [h for h, _, n in self.removed if n == name]
            for h, data in calls[len(done) :]:
                self.removed.append((h, data, name))
                self._judge(name, h, data)

    def _judge(self, client: str, h: str, data: bool) -> None:
        live = self.s.mocks.world
        allowed = self.granted.pop(h, None)
        if allowed is None:
            self.wrong.append(f"{h}: removed without a valid approval")
        elif data and not allowed:
            self.wrong.append(f"{h}: data deleted, only the torrent was approved")
        if live.clients[client].torrent(h) is None:
            self.wrong.append(f"{h}: removed twice")
            return
        for arr in live.instances.values():
            if any((q.download_id or "").lower() == h for q in arr.queue):
                self.wrong.append(f"{h}: it is in the queue of an arr")
            current = {str(m.file_id): m.title for m in arr.movies if m.file_id}
            for x in arr.history:
                title = current.get(str(x.data.get("fileId"))) if x.event_type == "downloadFolderImported" else None
                if title and (x.download_id or "").lower() == h:
                    self.wrong.append(f"{h}: the library uses it ({title})")
        if data:
            mine = live.clients[client].torrent(h)
            files = {(f.path.rsplit("/", 1)[-1], f.size) for f in mine.files}
            for c in live.clients.values():
                for t in c.torrents:
                    if t.hash != h and files & {(f.path.rsplit("/", 1)[-1], f.size) for f in t.files}:
                        self.wrong.append(f"{h}: data deleted that {t.name} ({t.hash}) uses")
