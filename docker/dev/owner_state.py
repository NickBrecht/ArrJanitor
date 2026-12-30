"""Helper of upgrade-owner-test.sh: the state of a real installation (counts only, invented names) and what an upgrade
may do with it.

owner_state.py world FILE        write the mocks' world: 3,620 torrents in Deluge on five trackers (660, 660, 113, 250,
                                 1825) and some others, 12 replaced movies, 44 torrents their tracker deleted
owner_state.py run OLD NEW MOCKS FILE [CLOCK_DIR]
On OLD: manual mode, cross-seed cleanup, hardlinks and unregistered torrents on; 12 done, 6 pending approval, 38
waiting. On NEW: the same after three scans, nothing approved, nothing removed. With CLOCK_DIR
(backend/tests/e2e/clock) the container's clock then passes two times of the daily check (rc.6): no check runs and no
service is asked. Then one approval in advance: only that torrent goes, at the next check. From 2.1 on everything new is
then switched on at once (both schedules, Prowlarr with "Show only", rare at 3, GELF): two days of rechecks and daily
scans remove nothing without an approval, automatic mode removes only what needs none, and no name or key reaches the log
receiver. With OLD 2.1.0-rc.1 or later everything new is on before the upgrade, with outage holds of 13, 9 and 7 days:
they stay held afterwards, without an end, until released. Containers aj-owner-<pid>*, ports on 127.0.0.1.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta

HOSTS = {
    "tracker-a.example.org": 660,
    "tracker-b.example.net": 660,
    "tracker-c.example.com": 113,
    "tracker-d.example.net": 250,
    "tracker-e.example.org": 1825,
}
DEAD = {"tracker-a.example.org": 8, "tracker-b.example.net": 30, "tracker-c.example.com": 1}
DEAD |= {"tracker-d.example.net": 2, "tracker-e.example.org": 3}  # 44
DAY = timedelta(days=1)


def make_world(path):
    from arrjanitor_mocks import MockWorld
    from arrjanitor_mocks.cross_seed_scenarios import _announce, _single_movie
    from arrjanitor_mocks.world import link_dir

    w = MockWorld()
    now, used, dead = w.anchor, dict.fromkeys(HOSTS, 0), []

    def on(h, host):
        w.torrent("deluge", h).trackers = _announce(host)
        used[host] += 1

    for n in range(12):
        size = 4_000_000_000 + n * 1_000_003
        _, a, b = _single_movie(w, f"Ready Film {n}", 2010 + n, size=size, old_age=60 * DAY, new_age=20 * DAY)
        on(a, "tracker-a.example.org")
        on(b, "tracker-a.example.org")
    for n in range(400):
        size = 6_000_000_000 + n * 1_000_003
        _, a, _ = _single_movie(w, f"Current Film {n}", 1950 + n % 70, size=size, old_age=90 * DAY, new_age=None)
        on(a, "tracker-a.example.org")
        if n % 4 == 0:
            host = "tracker-e.example.org"
            on(w.add_cross_seed("deluge", a, tracker_host=host, save_path=link_dir("TrackerE"), ratio=0.5), host)
    i = 0

    def fill(host):
        nonlocal i
        i += 1
        return w.add_torrent(
            "deluge",
            f"Open.Dataset.{i:04d}.tar",
            size=700_000_000 + i,
            added_at=now - 120 * DAY,
            trackers=_announce(host),
            label="manual",
        )

    for host, total in HOSTS.items():
        while used[host] < total:
            h = fill(host)
            used[host] += 1
            if sum(x[0] == host for x in dead) < DEAD[host]:
                dead.append((host, h))
                w.set_tracker_status("deluge", h, "Error: Unregistered torrent")
    while len(w.clients["deluge"].torrents) < 3620:
        fill(f"tracker-{i % 14}.example")
    w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
    w.torrent("deluge", dead[0][1]).name = "Lost.Film.2011.1080p.BluRay-GRP"  # something to search for
    p = w.add_prowlarr()
    p.add_indexer("SiteA", base_url="https://www.site-a.example/")
    for t in w.clients["deluge"].torrents:
        if t.name.startswith("Current.Film") or t.hash == dead[0][1]:  # the site still lists one of the dead ones
            w.list_on_indexer("SiteA", "deluge", t.hash)
    w.roles = {f"dead{n}": h for n, (_, h) in enumerate(dead)}
    with open(path, "w") as f:
        f.write(w.rebased(datetime.now(UTC)).model_dump_json())
    print(len(w.clients["deluge"].torrents), "torrents", len(dead), "deleted by their tracker")


def docker(*a, ok=True, inp=None):
    r = subprocess.run(["docker", *a], capture_output=True, text=True, input=inp)
    if ok and r.returncode:
        raise SystemExit(f"docker {' '.join(a)[:200]}: {r.stderr[-800:]}")
    return r


class Owner:
    def __init__(self, old, new, mocks, world, clock_dir=None):
        import httpx

        self.httpx, self.old, self.new, self.world, self.mocks = httpx, old, new, world, mocks
        self.n, self.key, self.bad = f"aj-owner-{os.getpid()}", None, []
        self.clock_dir, self.tmp = clock_dir, tempfile.mkdtemp()
        os.chmod(self.tmp, 0o755)
        docker("network", "create", self.n)
        docker("volume", "create", self.n)
        mount = ("-v", f"{os.path.abspath(world)}:/w.json:ro")
        args = ("--scenario", "/w.json", "--host", "0.0.0.0", "--kinds", "radarr,deluge,plex,prowlarr")
        docker(
            "run", "-d", "--name", self.n + "-m", "--network", self.n, *mount, "-p", "127.0.0.1::18112", mocks, *args
        )
        self.ctl = f"http://127.0.0.1:{self.port(self.n + '-m', 18112)}/__mock__"

    def close(self):
        docker("rm", "-f", "-v", self.n, self.n + "-m", self.n + "-g", ok=False)
        docker("volume", "rm", self.n, ok=False)
        docker("network", "rm", self.n, ok=False)

    def port(self, c, p):
        return docker("port", c, f"{p}/tcp").stdout.splitlines()[0].rsplit(":", 1)[1]

    def offset(self, delta):
        with open(self.tmp + "/clock", "w") as f:  # rewritten in place: the bind mount follows the file
            f.write(repr(delta.total_seconds()))

    def app(self, image, clock=False, at=timedelta(0)):
        docker("stop", self.n, ok=False)
        docker("rm", self.n, ok=False)
        extra = []
        if clock:
            self.offset(at)
            extra = ["-v", f"{os.path.abspath(self.clock_dir)}:/clock:ro", "-v", f"{self.tmp}:/tick:ro"]
            extra += ["-e", "PYTHONPATH=/clock", "-e", "AJ_E2E_CLOCK=/tick/clock"]
        run = ["run", "-d", "--name", self.n, "--network", self.n, "-v", f"{self.n}:/config", *extra]
        docker(*run, "-p", "127.0.0.1::8484", "--health-interval=2s", "--health-start-period=60s", image)
        for _ in range(90):
            if docker("inspect", "-f", "{{.State.Health.Status}}", self.n).stdout.strip() == "healthy":
                break
            time.sleep(1)
        else:
            raise SystemExit("not healthy: " + docker("logs", self.n).stderr[-1500:])
        base = f"http://127.0.0.1:{self.port(self.n, 8484)}/api/v1"
        self.c = self.httpx.Client(
            base_url=base, timeout=120, trust_env=False, headers={"X-Api-Key": self.key} if self.key else {}
        )

    def ok(self, r):
        if r.status_code >= 300:
            raise SystemExit(f"{r.request.method} {r.request.url} {r.status_code} {r.text[:400]}")
        return r.json() if r.content else None

    def get(self, path, **params):
        return self.ok(self.c.get(path, params=params))

    def wait(self, i):
        while (r := self.get(f"/runs/{i}"))["status"] == "running":
            time.sleep(0.3)
        assert r["status"] == "succeeded", r
        return r

    def scan(self):
        return self.wait(self.ok(self.c.post("/runs", json={"dry_run": False}))["id"])

    def candidates(self):
        out = self.get("/candidates", page_size=500)
        assert out["total"] <= 500
        return {x["hash"]: x for x in out["items"]}

    def mock(self, what):
        return self.httpx.get(f"{self.ctl}/{what}", trust_env=False, timeout=60).json()

    def removals(self):
        calls = self.mock("calls")
        assert all("remove" in x["method"] for x in calls), calls[:3]
        return [(x["params"][0], bool(x["params"][1])) for x in calls]

    def age(self, hashes, hours):
        docker("stop", self.n)
        code = f"""import sqlite3
from datetime import datetime, timedelta
c = sqlite3.connect("/config/arrjanitor.db")
for h in {list(hashes)!r}:
    v = c.execute("select since from unregistered_watch where hash = ?", (h,)).fetchone()[0]
    n = datetime.fromisoformat(v) - timedelta(hours={hours})
    c.execute("update unregistered_watch set since = ?, message_since = ? where hash = ?", (str(n), str(n), h))
c.commit()"""
        docker("run", "--rm", "-u", "99:100", "--entrypoint", "python", "-v", f"{self.n}:/config", self.old, "-c", code)

    def check(self, label, cond, info=""):
        print("ok  " if cond else "FAIL", label, info)
        if not cond:
            self.bad.append(label)

    def seed(self):
        self.app(self.old)
        token = docker("exec", self.n, "cat", "/config/setup-token").stdout.strip()
        s = self.ok(
            self.c.post("/auth/setup", json={"username": "owner", "password": "owner-state-pw", "setup_token": token})
        )
        head = {"X-CSRF-Token": s["csrf_token"]}
        self.key = self.ok(self.c.post("/settings/api-key/regenerate", headers=head))["api_key"]
        self.c.cookies.clear()
        self.c.headers["X-Api-Key"] = self.key
        m, maps = f"http://{self.n}-m", [{"server_prefix": "/data/movies", "arr_prefix": "/media/movies"}]
        radarr = {"kind": "radarr", "name": "Radarr", "url": m + ":17878", "api_key": "mock-radarr-key"}
        plex = {"kind": "plex", "name": "Plex", "url": m + ":32401", "token": "mock-plex-token", "path_mappings": maps}
        self.ok(self.c.post("/instances", json=radarr))
        deluge = {"kind": "deluge", "name": "Deluge", "url": m + ":18112", "password": "mock-deluge"}
        self.ok(self.c.post("/download-clients", json=deluge))
        self.ok(self.c.post("/media-servers", json=plex))
        opts = {"clean_cross_seeds": True, "cross_seeds_use_hardlinks": True, "clean_unregistered": True}
        self.ok(self.c.patch("/settings", json={"mode": "manual", "max_actions_per_run": 20, **opts}))
        for _ in range(8):
            self.scan()
            if not self.get("/dashboard")["file_indexing"]:
                break
        ids = [x["id"] for x in self.candidates().values() if x["status"] == "pending_approval"]
        out = self.ok(self.c.post("/candidates/bulk", json={"ids": ids, "verb": "approve"}))
        self.wait(out["apply_run_id"])
        with open(self.world) as f:
            roles = json.load(f)["roles"]
        self.age([roles[f"dead{n}"] for n in (0, 1, 38, 39, 41, 42)], 60)
        self.app(self.old)
        self.scan()

    def counts(self):
        out = {}
        for x in self.candidates().values():
            out[f"{x['kind']} {x['status']}"] = out.get(f"{x['kind']} {x['status']}", 0) + 1
        return out

    def run(self):
        self.seed()
        want = {"superseded done": 12, "unregistered pending_approval": 6, "unregistered waiting": 38}
        before, sent, settings = self.counts(), self.removals(), self.get("/settings")
        self.check(f"{self.old}: the owner's state", before == want and len(sent) == 12, before)
        if "unregistered_auto" in settings:
            return self.from_21(sent)
        self.app(self.new, clock=self.clock_dir is not None)
        for n in range(3):
            self.scan()
            self.check(f"{self.new}, scan {n + 1}: the same", self.counts() == before, self.counts())
        now = self.get("/settings")
        self.check("settings kept", all(now[k] == v for k, v in settings.items()))
        new = {"unregistered_auto": "off", "protect_rare": False, "rare_max_seeders": 3}  # 2.1: everything off
        new |= {"full_scan_daily": False, "recheck_enabled": False}  # the scans stay as they were
        if "unregistered_auto" in now:
            self.check("2.1: every new setting off", all(now[k] == v for k, v in new.items()))
            marks = [x for x in self.candidates().values() if x["rare"] or x["listing"] or x["auto_removal"]]
            self.check("2.1: no torrent marked, no Prowlarr", marks == [] and self.get("/prowlarr") is None)
        self.check("nothing approved", not any(x.get("advance_approval") for x in self.candidates().values()))
        self.check("nothing removed", self.removals() == sent)
        if self.clock_dir:
            self.daily(before, sent)
            if "unregistered_auto" in now:
                self.everything_on()
        print("FAIL " + ", ".join(self.bad) if self.bad else f"PASS owner state {self.old} -> {self.new}")
        return bool(self.bad)

    def due(self):
        return datetime.fromisoformat(self.get("/dashboard")["daily_check"]["next_at"])

    def daily(self, before, sent):
        self.ok(self.c.patch("/settings", json={"scheduler_enabled": False}))
        asked = len(self.mock("requests"))
        for _ in range(2):
            self.offset(self.due() + timedelta(minutes=2) - datetime.now(UTC))
            time.sleep(35)  # two looks of the scheduler
        kinds = {r["trigger"] for r in self.get("/runs", page_size=100)["items"]}
        self.check("two times of the daily check: none ran", "daily_check" not in kinds, kinds)
        self.check("no service was asked", len(self.mock("requests")) == asked)
        self.check("still nothing removed", self.removals() == sent and self.counts() == before, self.counts())
        x = next(x for x in self.candidates().values() if x["status"] == "waiting")
        self.ok(self.c.post(f"/candidates/{x['id']}/approve", json={"in_advance": True}))
        for _ in range(3):  # three days: 48 hours and 3 scans are over at the latest then
            self.offset(self.due() + timedelta(minutes=2) - datetime.now(UTC))
            time.sleep(40)
        got = self.removals()[len(sent) :]
        self.check("one approved in advance: only that one, without its data", got == [(x["hash"], False)], got)

    def replace_films(self):
        """Three films of the library were replaced 20 days ago: few seeders, many, an unknown number."""
        from arrjanitor_mocks import MockWorld

        w = MockWorld.model_validate(self.mock("world"))
        now, out = datetime.now(UTC), []
        for n, seeders in ((1, 2), (2, 40), (3, -1)):
            m = next(m for m in w.instances["radarr"].movies if m.title == f"Current Film {n}")
            old = next(t for t in w.clients["deluge"].torrents if t.name.startswith(f"Current.Film.{n}."))
            old.seeders = seeders
            new = w.add_torrent(
                "deluge",
                old.name.replace("1080p", "2160p").replace("GRP", "NEW"),
                size=old.size * 3,
                added_at=now - 20 * DAY,
                trackers=old.trackers,
            )
            w.grab("radarr", new, m.id, at=now - 20 * DAY)
            w.import_("radarr", new, m.id, at=now - 20 * DAY)
            w.list_on_indexer("SiteA", "deluge", new)
            out.append(old.hash)
        w.plex.clear()
        w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
        self.ok(self.httpx.put(f"{self.ctl}/world", json=w.model_dump(mode="json"), trust_env=False, timeout=60))
        return out

    def next_due(self):
        d = self.get("/dashboard")
        return min(datetime.fromisoformat(d[k]) for k in ("next_run_at", "next_recheck_at"))

    def says(self, hosts):
        """``{host: n}``: the first ``n`` torrents of the host turn unregistered; returns their hashes."""
        from arrjanitor_mocks import MockWorld

        w, out = MockWorld.model_validate(self.mock("world")), {}
        for host, n in hosts.items():
            out[host] = [t.hash for t in w.clients["deluge"].torrents if f"/{host}/" in str(t.trackers)][:n]
            for h in out[host]:
                w.set_tracker_status("deluge", h, "Error: Unregistered torrent")
        self.ok(self.httpx.put(f"{self.ctl}/world", json=w.model_dump(mode="json"), trust_env=False, timeout=60))
        return out

    def from_21(self, sent):
        """OLD is 2.1.0-rc.1 or later: everything new is on, and outage holds of 13, 9 and 7 days are there."""
        self.app(self.old, clock=True)
        self.ok(self.c.patch("/settings", json={"scheduler_enabled": False}))
        g, key = self.configure()
        most, nine, seven = (f"tracker-{n}.example" for n in (1, 2, 3))
        at, dead = timedelta(0), {}
        for hosts, days in (({most: 5}, 4), ({nine: 1}, 2), ({seven: 1}, 7)):
            dead |= self.says(hosts)
            for _ in range(3):
                self.scan()
            at += days * DAY
            self.offset(at)
        for _ in range(2):
            self.scan()

        def state():
            c = self.candidates()
            return {h: (x["status"], x["planned_action"], x["delete_data"]) for h, x in c.items()}

        def of(host):
            return sorted({state()[h][0] for h in dead[host]})

        before, settings = state(), self.get("/settings")
        old = (of(most), of(nine), of(seven))
        self.check(
            f"{self.old}: 13 days held, 9 offered, 7 held", old == (["waiting"], ["pending_approval"], ["waiting"]), old
        )
        kept = {p: self.get(p) for p in ("/prowlarr", "/prowlarr/pairs", "/logging", "/rules")}
        self.app(self.new, clock=True, at=at)
        now = self.get("/settings")
        self.check("settings kept", all(now[k] == v for k, v in settings.items()))
        self.check("let go by time: off", (now["outage_hold_expires"], now["outage_hold_days"]) == (False, 14))
        same = {p: self.get(p) for p in kept}
        for x in (kept, same):
            x["/logging"] = x["/logging"]["remote"]
        self.check("Prowlarr, pairs, log server and rules kept", same == kept)
        for n in range(3):
            self.scan()
            diff = {h: (v, state().get(h)) for h, v in before.items() if state().get(h) != v}
            self.check(
                f"{self.new}, scan {n + 1}: the same", not diff and len(state()) == len(before), list(diff.items())[:3]
            )
        holds = {x["tracker_host"]: x for x in self.get("/dashboard")["tracker_holds"]}
        self.check(
            "both holds shown, without an end",
            {k: x["until"] for k, x in holds.items()} == {most: None, seven: None},
            holds,
        )
        for _ in range(4):
            at += 6 * DAY
            self.offset(at)
            self.scan()
        self.check("24 days later: still held", (of(most), of(seven)) == (["waiting"], ["waiting"]))
        self.ok(self.c.post("/unregistered/holds/release", json={"tracker_host": seven}))
        self.scan()
        self.check("released: offered, the other one not", (of(seven), of(most)) == (["pending_approval"], ["waiting"]))
        self.ok(self.c.patch("/settings", json={"outage_hold_expires": True}))
        self.scan()
        self.check("switched on with 14 days: offered", of(most) == ["pending_approval"], of(most))
        self.ok(self.c.patch("/settings", json={"mode": "auto"}))
        self.scan()
        self.check(
            "automatic mode too: nothing removed without approval",
            self.removals() == sent,
            self.removals()[len(sent) :],
        )
        self.receiver(g, key)
        print("FAIL " + ", ".join(self.bad) if self.bad else f"PASS owner state {self.old} -> {self.new}")
        return bool(self.bad)

    def configure(self):
        """Everything of 2.1 on. Returns the container that receives the log events and Prowlarr's key."""
        code = """import base64, socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("", 12201))
while True:
    print(base64.b64encode(s.recv(65535)).decode(), flush=True)"""
        g = self.n + "-g"
        docker("run", "-d", "--name", g, "--network", self.n, "--entrypoint", "python", self.mocks, "-c", code)
        target = {"enabled": True, "protocol": "gelf_udp", "host": g, "port": 12201, "min_level": "debug"}
        self.ok(self.c.patch("/logging", json=target))
        url, key = f"http://{self.n}-m:19696", "mock-prowlarr-key"
        self.ok(self.c.put("/prowlarr", json={"url": url, "api_key": key}))
        (site,) = self.get("/prowlarr/indexers")
        self.ok(self.c.put("/prowlarr/pairs/tracker-a.example.org", json={"indexer_id": site["id"]}))
        new = {"unregistered_auto": "show_only", "protect_rare": True, "full_scan_daily": True, "recheck_enabled": True}
        self.ok(self.c.patch("/settings", json=new))
        return g, key

    def everything_on(self):
        self.ok(self.c.patch("/settings", json={"scheduler_enabled": True}))
        g, key = self.configure()
        before, base = self.removals(), len(self.get("/runs", page_size=500)["items"])
        few, many, unknown = self.replace_films()
        ends = datetime.fromisoformat(self.get("/dashboard")["next_run_at"]) + timedelta(hours=25)
        while (at := self.next_due()) < ends:
            n = self.get("/runs")["total"]
            self.offset(at + timedelta(seconds=5) - datetime.now(UTC))
            while self.get("/runs")["total"] == n:
                time.sleep(1)
            self.wait(self.get("/runs", page_size=1)["items"][0]["id"])
        kinds = [r["trigger"] for r in self.get("/runs", page_size=500)["items"]][:-base]
        done = {k: kinds.count(k) for k in set(kinds)}
        self.check("everything on: two daily scans, rechecks in between", done.get("daily_check") == 2, done)
        self.check("no other full scan", set(done) == {"daily_check", "recheck"}, done)
        self.check("manual mode: nothing removed without approval", self.removals() == before)
        c = self.candidates()
        ready = {h: (c[h]["status"], c[h]["rare"]) for h in (few, many, unknown)}
        want = {few: ("pending_approval", True), many: ("pending_approval", False), unknown: ("pending_approval", True)}
        self.check("replaced films are offered, two of them as rare", ready == want, ready)
        looked = [[(y["verdict"], y["cause"]) for y in x["listing"]["checks"]] for x in c.values() if x["listing"]]
        listed = [x for x in c.values() if x["listing"] and x["listing"]["contradicts"]]
        self.check("the one its site still lists is held", [x["status"] for x in listed] == ["waiting"], len(looked))
        self.ok(self.c.patch("/settings", json={"mode": "auto"}))
        self.scan()
        self.scan()
        got = self.removals()[len(before) :]
        self.check("automatic mode: only the film with many seeders", [h for h, _ in got] == [many], got)
        self.receiver(g, key, ("run_finished", "action", "listing_check"))

    def receiver(self, g, key, want=("run_finished", "listing_check")):
        import base64
        import gzip

        parts, texts = {}, []
        time.sleep(3)
        for line in docker("logs", g).stdout.split():
            raw = base64.b64decode(line)
            if raw[:2] == b"\x1e\x0f":
                have = parts.setdefault(raw[2:10], {})
                have[raw[10]] = raw[12:]
                if len(have) < raw[11]:
                    continue
                raw = b"".join(have[i] for i in range(raw[11]))
            texts.append((gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw).decode())
        kinds = {json.loads(x)["_aj_event"] for x in texts}
        text = "\n".join(texts).lower()
        self.check(
            f"{len(texts)} log events arrived", set(want) <= kinds, sorted(kinds)
        )
        with open(self.world) as f:
            torrents = json.load(f)["clients"]["deluge"]["torrents"]
        names = {t["hash"] for t in torrents} | {t["name"].lower() for t in torrents}
        names |= {t["name"].lower().replace(".", " ") for t in torrents}
        keys = {u.split("/")[3].lower() for t in torrents for u in t["trackers"]}
        keys |= {key, "mock-radarr-key", "mock-plex-token", "mock-deluge", self.key.lower()}
        self.check("no torrent name or hash in them", not [x for x in names if x in text])
        self.check("no key, password or passkey in them", not [x for x in keys if x in text])


if __name__ == "__main__":
    if sys.argv[1] == "world":
        make_world(sys.argv[2])
    else:
        owner = Owner(*sys.argv[2:7])
        try:
            sys.exit(owner.run())
        finally:
            owner.close()
