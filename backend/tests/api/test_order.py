"""Nothing that takes time lies between reading the arrs and Plex and the removals (SPEC 5.9 P3, 7). What was read then
is what a removal is based on: during a search of two minutes Radarr could import the old release again."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from arrjanitor.contracts import models as c
from arrjanitor.contracts.prowlarr import SearchAnswer

from .conftest import Harness
from .movies import Movies, old
from .test_prowlarr import HOST, IDX, Site, setup
from .test_real_engine import rh  # noqa: F401 - fixture


class Recorder:
    """Every call that leaves the app, in order, with the clock of the test."""

    def __init__(self, m: Movies, site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[str, float]] = []
        self.clock = 0.0
        arr, client = type(m.h.world.make_arr(self._arr(m))), type(m.client)
        for cls, name, cost in (
            (arr, "fetch_history", 0.5),
            (arr, "fetch_library", 0.5),
            (client, "list_torrents", 0.2),
            (client, "fetch_files", 0.2),
            (client, "remove", 0.1),
        ):
            self._wrap(cls, name, cost, monkeypatch)
        real = site.search

        def search(*args, **kw) -> SearchAnswer:  # noqa: ANN002, ANN003
            self.note("search", 50)
            return real(*args, **kw)

        site.fake.search = search  # type: ignore[method-assign]
        indexers = site.fake.indexers
        site.fake.indexers = lambda: (self.note("indexers", 5), indexers())[1]  # type: ignore[method-assign]

    @staticmethod
    def _arr(m: Movies) -> c.ArrInstanceConfig:
        return c.ArrInstanceConfig(m.iid, "tv", c.ArrKind.SONARR, "http://127.0.0.1:1", "k")

    def note(self, what: str, cost: float) -> None:
        self.calls.append((what, self.clock))
        self.clock += cost

    def _wrap(self, cls: type, name: str, cost: float, monkeypatch: pytest.MonkeyPatch) -> None:
        real = getattr(cls, name)

        def call(this, *args, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
            self.note(name, cost)
            return real(this, *args, **kw)

        monkeypatch.setattr(cls, name, call)

    @property
    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    def gap(self) -> float:
        """From the last answer of an arr to the first removal."""
        read = max(t for n, t in self.calls if n in ("fetch_history", "fetch_library"))
        return next(t for n, t in self.calls if n == "remove") - read


def world(h: Harness, monkeypatch: pytest.MonkeyPatch, prowlarr: bool) -> tuple[Movies, Site, Recorder]:
    """A replaced movie that automatic mode removes, and an unregistered torrent that is due for a search."""
    from . import test_prowlarr as tp

    monkeypatch.setattr(tp, "movies", lambda harness, count: tp_movies(harness))
    m, site, _ = setup(h)
    m.now += timedelta(hours=26)
    if not prowlarr:
        h.delete("/api/v1/prowlarr")
    return m, site, Recorder(m, site, monkeypatch)


def tp_movies(h: Harness) -> Movies:
    from .test_advance import movies

    return movies(h, 1, seeded=20)


@pytest.mark.parametrize("trigger", ["scan", "daily"])
def test_no_search_before_the_removals(rh: Harness, monkeypatch: pytest.MonkeyPatch, trigger: str) -> None:  # noqa: F811
    m, _, rec = world(rh, monkeypatch, prowlarr=True)
    if trigger == "scan":
        rh.set_mode("auto")
        rh.scan()
    else:
        m.change(old(0), seeding_time=timedelta(days=1))
        rh.scan()
        m.approve(old(0))
        m.change(old(0), seeding_time=timedelta(days=30))
        m.later(1.2)
        rec.calls.clear()
        m.tick()
    names = rec.names
    assert "remove" in names and "search" in names, names
    last_removal = max(i for i, n in enumerate(names) if n == "remove")
    asked = min(i for i, n in enumerate(names) if n in ("search", "indexers"))
    assert asked > last_removal, names
    assert rec.gap() < 5


def test_the_gap_is_the_same_as_without_prowlarr(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """What 2.0.0-rc.6 did between the last reading and the removal, call for call: two lists and the file lists."""
    m, _, rec = world(rh, monkeypatch, prowlarr=True)
    rh.set_mode("auto")
    rh.scan()
    cut = rec.names.index("remove")
    start = max(i for i, n in enumerate(rec.names[:cut]) if n in ("fetch_history", "fetch_library"))
    assert rec.names[start + 1 : cut] == ["list_torrents", "list_torrents", "fetch_files"], rec.names
    assert m.calls == [("remove", old(0), True)]


@pytest.mark.parametrize("trigger", ["approve", "force"])
def test_apply_and_force_never_search(rh: Harness, monkeypatch: pytest.MonkeyPatch, trigger: str) -> None:  # noqa: F811
    from .test_force import confirm, preview

    m, _, rec = world(rh, monkeypatch, prowlarr=True)
    if trigger == "approve":
        m.verb(old(0), "approve")
    else:
        token = preview(m, old(0))["token"]
        assert confirm(m, token)["status"] == "done"
    assert "remove" in rec.names and not {"search", "indexers"} & set(rec.names)


def test_what_radarr_imports_during_a_search_is_safe(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The reproduction: the old release is imported again while Prowlarr is asked. The next run sees it."""
    m, site, _ = world(rh, monkeypatch, prowlarr=True)
    m.change(old(0), seeding_time=timedelta(days=1))
    rh.set_mode("auto")
    real = site.fake.search

    def search(*args, **kw) -> SearchAnswer:  # noqa: ANN002, ANN003
        ref = m.ref(0)
        m.events.append(
            m.ev(900, c.HistoryEventType.IMPORTED, m.now, ref, old(0), imported_file_id=3000, imported_path="/x")
        )
        m.library[ref] = c.LibraryItem(ref, "Movie 0", c.MediaFile(3000, "/x", 9, m.now))
        m.publish()
        m.change(old(0), seeding_time=timedelta(days=30))
        return real(*args, **kw)

    site.fake.search = search  # type: ignore[method-assign]
    rh.scan()
    rh.scan()
    assert m.calls == [], "in use again"


def test_a_pair_test_and_a_run_never_overlap(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    m, site, rec = world(rh, monkeypatch, prowlarr=True)
    m.runs.searching.acquire()
    r = rh.post("/api/v1/runs", {"dry_run": False})
    assert r.status_code == 202
    time.sleep(0.3)
    assert rec.names == [], "the run waits before it reads anything"
    out = rh.post(f"/api/v1/prowlarr/pairs/{HOST}/test", {"indexer_id": IDX})
    assert out.status_code == 409
    m.runs.searching.release()
    rh.wait()
    assert "fetch_history" in rec.names
    m.runs._running_id = 99
    out = rh.post(f"/api/v1/prowlarr/pairs/{HOST}/test", {"indexer_id": IDX})
    m.runs._running_id = None
    assert out.status_code == 409 and "scan is running" in out.text and not m.runs.searching.locked()


def test_stopped_while_asking(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Everything else of the run is stored before the first search."""
    from arrjanitor.db import models

    m, site, _ = world(rh, monkeypatch, prowlarr=True)
    rh.set_mode("auto")
    seen = {}
    real = site.fake.search

    def search(*args, **kw) -> SearchAnswer:  # noqa: ANN002, ANN003
        with rh.client.app.state.sessionmaker() as db:
            run = db.query(models.Run).order_by(models.Run.id.desc()).first()
            seen["run"] = (run.status, run.finished_at is not None, run.stats["actions_ok"])
            seen["candidate"] = db.query(models.Candidate).filter(models.Candidate.hash == old(0)).one().status
        return real(*args, **kw)

    site.fake.search = search  # type: ignore[method-assign]
    rh.scan()
    assert seen == {"run": ("running", True, 1), "candidate": "done"}
    with rh.client.app.state.sessionmaker() as db:
        run = db.query(models.Run).order_by(models.Run.id.desc()).first()
        run.status = "running"
        db.commit()
    m.runs.recover()
    assert rh.client.get("/api/v1/runs").json()["items"][0]["status"] == "succeeded"
