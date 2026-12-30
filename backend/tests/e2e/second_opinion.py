"""Shared pieces of the 2.1 tests (SPEC 5.9, 5.10, 6.9, 11.1): a tracker with its site in Prowlarr, and what to do while
a part is not built yet."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

import pytest

from .harness import Stack
from .safety import DAY, GB, HOUR, UNREGISTERED, age, base, cand, lone, start, turn_on, world

HOST = "announce.site-l.example"  # the tracker; its site has another host name (5.9 P2)
SITE = "SiteL"
OURS = "Vanished.Harbor.2018.1080p.BluRay.x264-GRP"
SAME = ("status", "kind", "decision", "planned_action", "delete_data", "requires_approval", "delete_data_chosen")
LISTING = {"unregistered_still_listed", "listing_absent", "listing_maybe", "listing_no_answer"}
_FIRST = ("Quiet", "Hollow", "Silver", "Distant", "Narrow", "Golden", "Frozen", "Second")
_LAST = ("River", "Lantern", "Orchard", "Station", "Meadow", "Harvest")
LIVING = tuple(f"{a}.{b}" for a in _FIRST for b in _LAST)


def living_name(k: int) -> str:
    return f"{LIVING[k % len(LIVING)]}.{2016 - k // len(LIVING)}.1080p.BluRay.x264-GRP"


def missing(what: str) -> None:
    """Skips while a part of 2.1 is not there yet. In a release run (AJ_E2E_REQUIRE_ALL=1) that is a failure."""
    if os.environ.get("AJ_E2E_REQUIRE_ALL") == "1":
        pytest.fail(f"not available: {what}")
    pytest.skip(f"not built yet: {what}")


def open_defect(ok: bool, what: str) -> None:
    """A defect that is known and not fixed yet; everything else in the test holds. Fails in a release run."""
    if not ok:
        if os.environ.get("AJ_E2E_REQUIRE_ALL") == "1":
            pytest.fail(what)
        pytest.xfail(what)


def ask(s: Stack, method: str, path: str, json: Any = None, **kw: Any) -> Any:
    """As ``s.api.request``; an endpoint that still answers 501 skips the test."""
    r = s.api.http.request(method, path, json=json, headers={"X-Api-Key": s.api.api_key or ""})
    if r.status_code == 501:
        missing(f"{method} {path}")
    return s.api.request(method, path, json=json, **kw) if method == "GET" or r.status_code >= 400 else _body(r, kw)


def _body(r: Any, kw: dict[str, Any]) -> Any:
    want = kw.get("expect")
    ok = {want} if isinstance(want, int) else set(want or range(200, 300))
    assert r.status_code in ok, (r.request.method, str(r.request.url), r.status_code, r.text[:500])
    return r.json() if r.content else None


def switch(s: Stack, **settings: Any) -> None:
    ask(s, "PATCH", "/settings", settings)


# ------------------------------------------------------------------------------------------------ the world


def on_site(w: Any, h: str, *, client: str = "deluge", **kw: Any) -> None:
    w.list_on_indexer(SITE, client, h, **kw)


def other_releases(
    w: Any, n: int, *, title: str = "Vanished.Harbor.2018", res: str = "2160p", start_at: int = 0
) -> None:
    """``n`` other releases of the title on the site, each several times as large as ours."""
    from arrjanitor_mocks.world import ProwlarrRelease

    for k in range(start_at, start_at + n):
        w.prowlarr.indexer(SITE).releases.append(
            ProwlarrRelease(
                title=f"{title}.{res}.WEB.H264-X{k}", size=5 * GB + k * 10_000_000, info_hash=f"{k + 1:040x}"
            )
        )


def site(
    mocks_mod: Any,
    *,
    client: str = "deluge",
    dead: tuple[str, ...] = (OURS,),
    living: int = 40,
    host: str = HOST,
    status: str = UNREGISTERED,
    listed: bool = True,
    **indexer: Any,
) -> tuple[Any, list[str]]:
    """``base`` (one replaced movie, ready) plus a tracker with ``living`` working torrents that its site lists, and the
    unregistered torrents ``dead``, which the site does not list. Every torrent has a size of its own."""
    w = base(mocks_mod, client, protector=False)
    if not hasattr(w, "add_prowlarr"):
        missing("mock Prowlarr")
    p = w.prowlarr or w.add_prowlarr()
    p.add_indexer(SITE, base_url=indexer.pop("base_url", "https://www.site-l.example/"), **indexer)
    out = []
    for n, name in enumerate([*dead, *(living_name(k) for k in range(living))]):
        gone = n < len(dead)
        h = lone(w, name, client=client, name=name, host=host, company_size=0, status=status if gone else "Announce OK")
        w.torrent(client, h).files[0].size = GB + n * 30_000_000
        if gone:
            out.append(h)
        elif listed:
            on_site(w, h, client=client)
    return w, out


def connect(s: Stack, *, pair: bool = True, host: str = HOST, **kw: Any) -> int:
    """Prowlarr set up as the owner does it; returns the indexer's id. No search yet. A tracker can be paired once
    a scan has seen it."""
    p = s.mocks.world.prowlarr
    body = {"url": s.mocks.url("prowlarr"), "api_key": p.api_key, "searches_per_day": 100, **kw}
    ask(s, "PUT", "/prowlarr", body)
    (i,) = [x for x in ask(s, "GET", "/prowlarr/indexers") if x["name"] == SITE]
    if pair:
        out = ask(s, "PUT", f"/prowlarr/pairs/{host}", {"indexer_id": i["id"]})
        assert (out["state"], out["indexer_name"]) == ("confirmed", SITE), out
    return i["id"]


def begin(stack: Any, w: Any, **settings: Any) -> tuple[Stack, dict[str, str]]:
    """Manual mode, unregistered torrents after 2 scans and 1 hour. No scan yet, Prowlarr not set up."""
    s, r = start(stack, w, mode="manual")
    return turn_on(s, r, **settings)


def confirmed(stack: Any, w: Any, **prowlarr: Any) -> tuple[Stack, dict[str, str]]:
    """Two scans, so that every dead one is offered; Prowlarr is set up after that and was not asked yet."""
    s, r = begin(stack, w)
    s.scan()
    age(s, 2 * HOUR)
    s.scan()
    connect(s, **prowlarr)
    return s, r


# ------------------------------------------------------------------------------------------------ reading


def asked(s: Stack, path: str = "/api/v1/search") -> list[dict[str, Any]]:
    return [r for r in s.mocks.requests("prowlarr") if r["path"].endswith(path)]


def queries(s: Stack) -> list[str]:
    return [r["query"].get("query", "") for r in asked(s)]


def checks(s: Stack, h: str) -> list[tuple[str, str | None]]:
    """(verdict, cause) of every check of the current streak, newest first."""
    x = cand(s, h)["listing"]
    assert x is None or all(c["message"] for c in x["checks"]), x
    return [] if x is None else [(c["verdict"], c["cause"]) for c in x["checks"]]


def decided(s: Stack) -> dict[str, Any]:
    """Every decision without what Prowlarr adds as information."""
    return {
        h: {k: c.get(k) for k in SAME}
        | {"codes": sorted({x["code"] for x in c["reasons"]} - (LISTING - {"unregistered_still_listed"}))}
        for h, c in s.candidates().items()
    }


def next_day(s: Stack, delta: timedelta = DAY + HOUR, **kw: Any) -> dict[str, Any]:
    age(s, delta)
    return s.scan(**kw)


def release(s: Stack, what: Any) -> None:
    """Change the site while everything runs: ``what(world)``."""
    with world(s) as w:
        what(w)
