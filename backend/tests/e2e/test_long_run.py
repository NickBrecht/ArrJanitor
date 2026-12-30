"""E2E: weeks of ordinary use with a moving clock (SPEC 6.7, 6.8): daily checks, scans, restarts, outages, approvals and
second thoughts, in an order drawn from a seed.

``Watch`` judges every removal from the mocks' own state when it is asked for: the owner's approval must still stand,
the data must not be used by anything, and nothing is removed twice. AJ_LONG_DAYS=42 AJ_LONG_SEEDS=1,2,3 for a release.
"""

from __future__ import annotations

import os
import random
import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from .harness import ApiError, remove_calls
from .safety import (
    DAY,
    HOUR,
    TRACKER_A,
    TRACKER_B,
    UNREGISTERED,
    Watch,
    base,
    company,
    confirm,
    lone,
    put_back,
    set_client,
    start,
    take_out,
    tracker,
    turn_on,
    unseeded,
    world,
)
from .second_opinion import ask, checks, connect, living_name, other_releases, site, switch

DAYS = int(os.environ.get("AJ_LONG_DAYS", "7"))
SEEDS = [int(x) for x in os.environ.get("AJ_LONG_SEEDS", "1").split(",")]


def test_the_watch_notices_what_it_should(stack, mocks_mod):
    """Removals the owner did not ask for, with data another torrent uses, and a second one: all are reported."""
    s, r = start(stack, base(mocks_mod))
    watch = Watch(s)
    hub, h = s.mocks.hub, r["original"]
    hub.record_call("deluge", "core.remove_torrent", [h, True])
    assert "approval" in watch.wrong[0] and "uses" in watch.wrong[1], watch.wrong
    watch.wrong.clear()
    watch.granted[r["upgrade"]] = False
    hub.record_call("deluge", "core.remove_torrent", [r["upgrade"], True])
    assert "only the torrent" in watch.wrong[0] and "library uses it" in watch.wrong[1], watch.wrong
    watch.wrong.clear()
    take_out(s, h)
    watch.granted[h] = True
    hub.record_call("deluge", "core.remove_torrent", [h, False])
    assert watch.wrong == [f"{h}: removed twice"]


@pytest.mark.parametrize("backend_env", ["clocked"], indirect=True)
@pytest.mark.parametrize("seed", SEEDS)
def test_weeks_of_use(stack, mocks_mod, clock, seed):
    rnd = random.Random(seed)  # noqa: S311 - a repeatable order, not a secret
    w = base(mocks_mod)
    films = [unseeded(w, f"Film {k}", seeded=rnd.randint(0, 13) * DAY, new=(5 + k) * DAY) for k in range(30)]
    dead = [lone(w, f"dead{k}", status="Announce OK", host=TRACKER_B, company_size=0) for k in range(8)]
    company(w, TRACKER_B, n=120)
    company(w, TRACKER_A, n=60)
    s, r = start(stack, w, mode="manual", scan_interval_minutes=360)
    turn_on(s, r, unregistered_min_scans=3, unregistered_min_hours=48)
    watch = Watch(s)
    log: list[str] = []
    healthy = [r[f"company-{TRACKER_B}-{n}"] for n in range(120)]
    outage = 0
    away: list[Any] = []

    def note(text: str) -> None:
        log.append(f"{clock.now():%m-%d %H:%M} {text}")

    def refresh() -> dict[str, dict[str, Any]]:
        """Approvals that ended by themselves do not count any more."""
        c = s.candidates()
        for h in list(watch.granted):
            if h not in c or not (c[h]["advance_approval"] or c[h]["status"] == "approved"):
                del watch.granted[h]
        return c

    def settle_runs() -> None:
        while s.api.get("/dashboard")["running_run_id"] is not None:
            time.sleep(0.2)

    def scan() -> None:
        settle_runs()
        try:
            s.scan(dry_run=rnd.random() < 0.15, expect_status={"succeeded", "partial"})
        except ApiError as exc:  # a scheduled run was faster
            assert "409" in str(exc), exc
        settle_runs()
        refresh()

    def approve(c: dict[str, Any]) -> None:
        early = c["status"] == "waiting"
        body: dict[str, Any] = {"in_advance": True} if early else {}
        watch.granted[c["hash"]] = c["delete_data"]
        try:
            s.api.post(f"/candidates/{c['id']}/approve", body)
            note(f"approve {'in advance ' if early else ''}{c['hash'][:6]}")
        except ApiError as exc:
            assert "409" in str(exc), exc
            watch.granted.pop(c["hash"], None)
        settle_runs()

    def forced(cs: list[dict[str, Any]]) -> None:
        keep = rnd.random() < 0.3
        items = [{"id": c["id"], **({"delete_data": False} if keep else {})} for c in cs]
        p = s.api.post("/candidates/force/preview", {"items": items})
        if p["token"] is None:
            return note(f"force refused: {p['refused']}")
        before = dict(watch.granted)
        watch.granted.update({i["hash"]: i["delete_data"] for i in p["items"]})
        if rnd.random() < 0.4:
            surprise()
        try:
            out = confirm(s, p["token"])["status"]
        except ApiError as exc:
            assert "409" in str(exc), exc
            out = "409"
        note(f"force {[c['hash'][:6] for c in cs]} keep={keep}: {out}")
        gone = {h for h, _, _ in watch.removed}
        watch.granted.clear()
        watch.granted.update({h: d for h, d in before.items() if h not in gone})

    def surprise() -> None:
        """Something changes in the client."""
        with world(s) as live:
            here = [t.hash for t in live.clients["deluge"].torrents if t.hash in films]
        if not here:
            return
        h = rnd.choice(here)
        what = rnd.choice(["cross-seed", "removed by hand", "comes back", "seeding clock", "no tracker", "used again"])
        if what == "cross-seed":
            with world(s) as live:
                path = rnd.choice([None, "/downloads/links"])
                live.add_cross_seed("deluge", h, tracker_host=TRACKER_B, save_path=path)
        elif what == "removed by hand":
            away.extend(take_out(s, h))
        elif what == "comes back" and away:
            put_back(s, [away.pop()])
        elif what == "seeding clock":
            with world(s) as live:
                live.torrent("deluge", h).seeding_time_s = 0
        elif what == "no tracker":
            with world(s) as live:
                live.torrent("deluge", h).trackers = []
        elif what == "used again":
            with world(s) as live:
                m = next(m for m in live.instances["radarr"].movies if m.title == f"Film {films.index(h)}")
                live.import_("radarr", h, m.id, at=clock.now())
        note(f"{what} {h[:6]}")

    checks = lambda: [x for x in s.api.page("/runs") if x["trigger"] == "daily_check"]  # noqa: E731
    for day in range(DAYS):
        with world(s) as live:  # a day of seeding
            for t in live.clients["deluge"].torrents:
                t.seeding_time_s += 86400
        if day in (1, 4, 9, 16, 25):
            for h in dead[day % 8 :: 5][:2]:
                tracker(s, h, UNREGISTERED) if live.clients["deluge"].torrent(h) else None
        if outage:
            outage -= 1
            if not outage:
                for h in healthy[:40]:
                    tracker(s, h, "Announce OK")
                note("tracker works again")
        elif rnd.random() < 0.2:
            outage = rnd.randint(1, 3)
            for n, h in enumerate(healthy[:40]):
                tracker(s, h, "Error: Torrent not found" if n % 4 == 0 else "Error: Connection timed out")
            note("tracker outage")
        source = rnd.choice([None, None, None, "radarr", "list"])
        if source == "radarr":
            s.mocks.set_fault("radarr", "http500")
        elif source == "list":
            set_client(s, list_fault="empty")
        if source:
            note(f"{source} fails")
        for _ in range(rnd.randint(1, 2)):
            scan()
            c = refresh()
            for x in rnd.sample(sorted(c.values(), key=lambda x: x["hash"]), min(6, len(c))):
                roll = rnd.random()
                if x["status"] in ("waiting", "pending_approval") and not x["advance_approval"] and roll < 0.55:
                    approve(x)
                elif x["advance_approval"] and roll < 0.25:
                    watch.granted.pop(x["hash"], None)
                    s.api.post(f"/candidates/{x['id']}/cancel")
                    note(f"cancel {x['hash'][:6]}")
                elif x["status"] == "waiting" and roll > 0.93:
                    watch.granted.pop(x["hash"], None)
                    s.api.post(f"/candidates/{x['id']}/skip")
                    note(f"skip {x['hash'][:6]}")
            open_now = [x for x in s.candidates().values() if x["status"] in ("waiting", "pending_approval")]
            if open_now and rnd.random() < 0.25:
                forced(rnd.sample(sorted(open_now, key=lambda x: x["hash"]), min(rnd.randint(1, 3), len(open_now))))
            if rnd.random() < 0.5:
                surprise()
            clock.forward(rnd.randint(1, 5) * HOUR)
        if rnd.random() < 0.3:
            settle_runs()
            if rnd.random() < 0.5:
                s.backend.stop()
            else:
                s.backend.kill()
            clock.forward(rnd.randint(0, 30) * HOUR)
            s.backend.start()
            clock.forward(2 * timedelta(minutes=1))
            note("restart")
        if source and rnd.random() < 0.7:
            s.mocks.set_fault("radarr", None)
            set_client(s, list_fault=None)
        settle_runs()
        refresh()
        clock.set(s_next(s) + timedelta(seconds=5))
        waited = time.monotonic()
        while time.monotonic() - waited < 18:  # one look of the scheduler
            time.sleep(1)
        settle_runs()
        s.mocks.set_fault("radarr", None)
        set_client(s, list_fault=None)
        refresh()
        if watch.wrong:
            pytest.fail("\n".join([*watch.wrong, *log[-60:]]), pytrace=False)
    print(f"seed {seed}: {DAYS} days, {len(watch.removed)} removals, {len(checks())} daily checks, {len(log)} events")
    print("\n".join(log))
    assert watch.wrong == [] and watch.removed, log
    assert len(checks()) >= DAYS // 3, "the daily check hardly ever had something to do"


@pytest.mark.parametrize("backend_env", ["clocked"], indirect=True)
@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_an_outage_with_a_site_that_misses_living_torrents(stack, mocks_mod, clock, mode):
    """Eleven days through the real runner, "Show only" on. For seven of them the tracker calls five living torrents
    unregistered, one more every twelve hours, few enough for the guards of 5.7 to stay quiet. The site shows three of
    them. Two it never shows, whatever is asked, only other releases of the same title: a false "absent" that a second
    search cannot catch. Three others really are gone.

    Nothing is removed. The three are held back, never "would be removed". The two are recorded as removals that would
    have been wrong: that is what the record is for."""
    gone = tuple(f"Lost.{x}.2018.1080p.BluRay-GRP" for x in ("Anchor", "Bridge", "Castle"))
    w, dead = site(mocks_mod, dead=gone, living=120)
    shown, hidden = ([w.roles[living_name(k)] for k in ks] for ks in ((50, 51, 52), (53, 54)))
    for name in (*gone, *(living_name(k) for k in (53, 54))):
        title = name.split(".1080p")[0]
        other_releases(w, 2, title=title, start_at=len(w.prowlarr.indexers[0].releases))
    for x in w.prowlarr.indexers[0].releases:
        x.unsearchable = x.info_hash.lower() in hidden
    s, r = start(stack, w, mode="report", scan_interval_minutes=10080)
    turn_on(s, r, unregistered_min_scans=3, unregistered_min_hours=48)
    s.scan()
    connect(s, searches_per_day=10)
    switch(s, unregistered_auto="show_only", mode=mode)
    offered: set[str] = set()
    would: set[str] = set()
    for half in range(22):
        clock.forward(12 * HOUR)
        for h in [*shown, *hidden][max(0, half - 2) : half - 1]:
            tracker(s, h, UNREGISTERED)
        if half == 18:
            for h in (*shown, *hidden):
                tracker(s, h, "Announce OK")
        s.scan()
        c = s.candidates()
        offered |= {h for h, x in c.items() if x["kind"] == "unregistered" and x["status"] == "pending_approval"}
        would |= {h for h, x in c.items() if (x["auto_removal"] or {}).get("ready")}
        for h in shown:
            if half < 18 and checks(s, h) and checks(s, h)[0] == ("listed", None):
                assert c[h]["status"] == "waiting", c[h]
        (i,) = ask(s, "GET", "/prowlarr/indexers")
        assert i["searches_24h"] <= 10, i
    assert [h for h, _ in remove_calls(s)] == ([r["original"]] if mode == "auto" else [])
    assert set(dead) <= offered and not set(shown) & offered, (offered, shown)
    assert would == {*dead, *hidden}, (would, dead, hidden)
    page = ask(s, "GET", "/unregistered/would-remove")
    got = {x["hash"]: x["outcome"] for x in page["items"]}
    assert got == dict.fromkeys(dead, "still_deleted") | dict.fromkeys(hidden, "working_again"), page
    assert page["wrong"] == s.api.get("/dashboard")["would_remove_wrong"] == 2
    assert page["items"][0]["outcome"] == "working_again", "the wrong ones come first"


def s_next(s: Any) -> datetime:
    return datetime.fromisoformat(s.api.get("/dashboard")["daily_check"]["next_at"])
