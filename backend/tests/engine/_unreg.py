"""Builders for the unregistered-torrent tests (SPEC 5.7). All tracker names are invented."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable
from datetime import timedelta

from arrjanitor.contracts.models import (
    MessageMark,
    ScanSnapshot,
    TorrentInfo,
    TrackerState,
    TrackerStatus,
    TrackerWatch,
    UnregisteredInput,
    VanishedTorrent,
)
from arrjanitor.contracts.tracker_messages import tracker_message_key

from ._world import World, at, h

HOST = "tracker.example.org"  # the host of World.torrent()
GONE = "Unregistered torrent"
NOW = at(24 * 400)
MIN_AGE = timedelta(hours=48)


def status(message: str = GONE, host: str | None = HOST, state: TrackerState = TrackerState.ERROR) -> TrackerStatus:
    return TrackerStatus(host, state, message)


def watch(days: float = 10, scans: int = 50, **kw) -> TrackerWatch:
    return TrackerWatch(NOW - timedelta(days=days), scans, **kw)


def edit(snap: ScanSnapshot, change: Callable[[TorrentInfo], TorrentInfo | None]) -> ScanSnapshot:
    clients = []
    for c in snap.clients:
        changed = (change(t) for t in c.torrents)
        clients.append(dataclasses.replace(c, torrents=tuple(t for t in changed if t is not None)))
    return dataclasses.replace(snap, clients=tuple(clients))


def turned_on(
    snap: ScanSnapshot,
    watches: dict | None = None,
    *,
    marks: tuple[MessageMark, ...] = (),
    choices: dict | None = None,
    min_scans: int = 3,
) -> ScanSnapshot:
    given = UnregisteredInput(min_scans, MIN_AGE, marks, watches or {}, choices or {})
    return dataclasses.replace(snap, unregistered=given)


def with_working(snap: ScanSnapshot, n: int = 40) -> ScanSnapshot:
    """``n`` more torrents on the same tracker that work: the evidence that it answers properly (U5b)."""
    if any(t.hash == h("a1100") for c in snap.clients for t in c.torrents):
        return snap
    w = World()
    working = (status("", state=TrackerState.WORKING),)
    for i in range(n):
        size = 77_000_000 + i
        w.torrent(h(f"a11{i:02}"), name=f"working {i}", size_bytes=size, tracker_status=working, tracker_count=1,
                  files=(f"working {i}.bin",), file_sizes=(size,), save_path=f"/working/{i}")  # fmt: skip
    first, *rest = snap.clients
    first = dataclasses.replace(first, torrents=(*first.torrents, *w.torrents[1]))
    return dataclasses.replace(snap, clients=(first, *rest))


def unregister(snap: ScanSnapshot, keys: Iterable, w: TrackerWatch | None = None, **kw) -> ScanSnapshot:
    """The setting is on and the only tracker of ``keys`` says "Unregistered torrent", long enough by default. Every
    other torrent works."""
    keys = set(keys)
    snap = with_working(snap)

    def change(t: TorrentInfo) -> TorrentInfo:
        s = status() if (t.client_id, t.hash) in keys else status("", state=TrackerState.WORKING)
        return dataclasses.replace(t, tracker_status=(s,), tracker_count=1)

    return turned_on(edit(snap, change), dict.fromkeys(keys, w or watch()), **kw)


def mark(message: str, meaning, host: str | None = None) -> MessageMark:
    return MessageMark(tracker_message_key(message), host, meaning)


def vanish(snap: ScanSnapshot, key, *, hours_left: float = 20) -> ScanSnapshot:
    """The same scan with ``key`` missing from its client's list, as the runner passes it (SPEC 6.4c)."""
    t = next(t for c in snap.clients for t in c.torrents if (t.client_id, t.hash) == key)
    until = NOW + timedelta(hours=hours_left)
    gone = VanishedTorrent(dataclasses.replace(t, trackers=()), until - timedelta(hours=24), until)
    snap = edit(snap, lambda x: None if (x.client_id, x.hash) == key else x)
    return dataclasses.replace(snap, vanished=(*snap.vanished, gone))


def released(snap):
    """Every torrent released from share and burst holds. For comparisons with frozen engines: 2.1.0-rc.2 changed when
    such a hold starts and ends (SPEC 5.7 U5), and nothing else."""
    if snap.unregistered is None:
        return snap
    free = {k: dataclasses.replace(w, guard_released=True) for k, w in snap.unregistered.watches.items()}
    return dataclasses.replace(snap, unregistered=dataclasses.replace(snap.unregistered, watches=free))
