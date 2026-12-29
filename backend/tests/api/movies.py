"""Superseded movies for the tests of SPEC 6.7 and 6.8, with the real engine. Titles, hosts and hashes are invented."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

from arrjanitor.contracts import models as c
from arrjanitor.db import models
from arrjanitor.scheduler import daily_tick

from .conftest import Harness
from .fakes import torrent

G, I = c.HistoryEventType.GRABBED, c.HistoryEventType.IMPORTED  # noqa: E741


def old(n: int) -> str:
    return f"{0xA000 + n:040x}"


def new(n: int) -> str:
    return f"{0xB000 + n:040x}"


def xseed(n: int) -> str:
    return f"{0xC000 + n:040x}"


class Movies:
    """Movie ``n`` was replaced 30 - n/100 days ago; its old torrent seeded ``seeded`` days (the rule wants 14)."""

    def __init__(self, h: Harness, count: int = 1, *, seeded: float = 5.7, ratio: float = 0.95, cross: int = 0) -> None:
        self.h, (self.iid, self.cid) = h, h.add_sources()
        self.start = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)  # never near 04:00
        self.runs = h.client.app.state.runs
        self.runs.clock = lambda: self.now
        self.now = self.start
        self.events: list[c.ArrHistoryEvent] = []
        self.library: dict[c.MediaRef, c.LibraryItem] = {}
        torrents = []
        for n in range(count):
            ref, was, at = self.ref(n), self.start - timedelta(days=60), self.start - timedelta(days=30 - n / 100)
            self.events += [
                self.ev(n * 10 + 1, G, was, ref, old(n)),
                self.ev(n * 10 + 2, I, was, ref, old(n), imported_file_id=1000 + n, imported_path=f"/m/{n}/old.mkv"),
                self.ev(n * 10 + 3, G, at, ref, new(n)),
                self.ev(n * 10 + 4, I, at, ref, new(n), imported_file_id=2000 + n, imported_path=f"/m/{n}/new.mkv"),
            ]
            self.library[ref] = c.LibraryItem(ref, f"Movie {n}", c.MediaFile(2000 + n, f"/m/{n}/new.mkv", 9, at))
            torrents += [self.torrent(old(n), n, seeded, ratio), self.torrent(new(n), n, 30, ratio, kind="new")]
            if n < cross:
                torrents.append(self.torrent(xseed(n), n, seeded, ratio))
        h.world.torrents[self.cid] = torrents
        self.publish()

    def ref(self, n: int) -> c.MediaRef:
        return c.MediaRef(self.iid, c.MediaType.MOVIE, 100 + n)

    def ev(self, i: int, kind: c.HistoryEventType, at: datetime, ref: c.MediaRef, h: str, **kw) -> c.ArrHistoryEvent:  # noqa: ANN003
        return c.ArrHistoryEvent(
            instance_id=self.iid, event_id=i, event_type=kind, occurred_at=at, media=ref, download_id=h, **kw
        )

    def torrent(self, h: str, n: int, seeded: float, ratio: float, kind: str = "old") -> c.TorrentInfo:
        name = f"Movie.{n}.{kind}"
        size = 5_000_000 + n * 1000 + (kind == "new")
        return torrent(
            h,
            client_id=self.cid,
            name=name,
            size=size,
            save_path="/d",
            content_path=f"/d/{name}",
            completed_at=self.start - timedelta(days=60),
            seeding_time=timedelta(days=seeded),
            ratio=ratio,
            files=(f"{name}/{kind}{n}.mkv",),
            file_sizes=(size,),
        )

    def publish(self) -> None:
        self.h.world.arr_events[self.iid], self.h.world.arr_library[self.iid] = list(self.events), dict(self.library)

    @property
    def client(self):  # noqa: ANN201
        return self.h.world.clients[self.cid]

    @property
    def calls(self) -> list[tuple[str, str, bool]]:
        """(verb, hash, delete_data) of everything that reached the client."""
        return [(verb, h, kw.get("delete_data", False)) for verb, h, kw in self.client.calls]

    def change(self, h: str, **kw) -> None:  # noqa: ANN003
        self.client.torrents[h] = dataclasses.replace(self.client.torrents[h], **kw)

    def later(self, days: float, *, seed: bool = True) -> None:
        """Time passes, and every torrent seeds on."""
        self.now += timedelta(days=days)
        if seed:
            for h, t in list(self.client.torrents.items()):
                self.change(h, seeding_time=(t.seeding_time or timedelta()) + timedelta(days=days))

    def cand(self, h: str) -> dict:
        return next(x for x in self.h.candidates(page_size=200) if x["hash"] == h)

    def approve(self, h: str, expect: int = 200, **kw) -> dict:  # noqa: ANN003
        r = self.h.post(f"/api/v1/candidates/{self.cand(h)['id']}/approve", {"in_advance": True, **kw})
        assert r.status_code == expect, r.text
        return r.json()

    def verb(self, h: str, verb: str, expect: int = 200) -> dict:
        r = self.h.post(f"/api/v1/candidates/{self.cand(h)['id']}/{verb}")
        assert r.status_code == expect, r.text
        self.h.wait()
        return r.json()

    def tick(self) -> int:
        """One poll of the scheduler; the number of daily checks so far."""
        daily_tick(self.runs, self.start - timedelta(days=1))
        self.h.wait()
        return self.checks()

    def checks(self) -> int:
        with self.h.client.app.state.sessionmaker() as db:
            return db.query(models.Run).filter(models.Run.trigger == "daily_check").count()

    def at_clock(self, hour: int, minute: int = 0) -> None:
        """Go on to the next moment with this UTC time (the default time zone of the tests)."""
        to = self.now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        self.now = to if to > self.now else to + timedelta(days=1)

    def audit(self, event: str) -> list[dict]:
        return self.h.client.get("/api/v1/audit", params={"event": event, "page_size": 200}).json()["items"]
