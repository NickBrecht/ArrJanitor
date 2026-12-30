"""Helper of upgrade-world-test.sh (API only; app and mocks in containers, reached on 127.0.0.1).

upgrade_world.py seed TOKEN DIR       setup, every demo source, a rule, a label exclusion, manual mode cap 4,
                                      index file lists, approve one candidate (executed), skip one, exclude one; one
                                      torrent leaves its client and comes back (final "gone" before rc.5); then cap 0
                                      and one approval, which therefore stays open (DIR/expect.json names both)
upgrade_world.py snap DIR OUT [--scan]  optionally scan, then dump torrents, candidates, settings, rules, sources,
                                      runs, audit entries and what the clients were told to do
upgrade_world.py cmp OLD NEW [DIR]    exit 1 unless both dumps give the same results: new fields empty, history kept,
                                      nothing newly ready; with DIR the returned torrent may start over (SPEC 6.6)
upgrade_world.py finish DIR OLD       cap 4 and a scan: exactly the approval given on the old version is executed,
                                      with the data handling it was given for
Environment: AJ_BASE (app), AJ_MOCKS (mock host as the app sees it), AJ_CTL "deluge=URL qbittorrent=URL" (control API).
"""

import json
import os
import sys
import time

import httpx

BASE = os.environ.get("AJ_BASE", "http://127.0.0.1:18484/api/v1")
KEYF = ""
M = os.environ.get("AJ_MOCKS", "http://aj-demo-mocks")
CTL = dict(x.split("=", 1) for x in os.environ.get("AJ_CTL", "").split())
READY = {"eligible", "pending_approval", "approved"}


def client(key=None):
    h = {"X-Api-Key": key} if key else {}
    return httpx.Client(base_url=BASE, headers=h, timeout=60, trust_env=False)


def ok(r, *codes):
    if r.status_code not in (codes or (200, 201, 202, 204)):
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code} {r.text[:500]}")
    return r.json() if r.content else None


def wait_run(c, rid):
    while True:
        run = ok(c.get(f"/runs/{rid}"))
        if run["status"] != "running":
            return run
        time.sleep(0.5)


def scan(c, dry=False):
    return wait_run(c, ok(c.post("/runs", json={"dry_run": dry}))["id"])


def page(c, path, **p):
    p.setdefault("page_size", 500)
    out, n = [], 1
    while True:
        r = ok(c.get(path, params={**p, "page": n}))
        out += r["items"]
        if len(out) >= r["total"] or not r["items"]:
            return out
        n += 1


def ctl(kind, method, path, **kw):
    return ok(httpx.request(method, f"{CTL[kind]}/__mock__{path}", timeout=60, trust_env=False, **kw))


def removals():
    """[hash, delete data] of every removal the client mocks were asked for."""
    out = [[c["params"][0], bool(c["params"][1])] for c in ctl("deluge", "GET", "/calls") if "remove" in c["method"]]
    for c in ctl("qbittorrent", "GET", "/calls"):
        if c["method"] == "torrents/delete":
            data = str(c["params"].get("deleteFiles")).lower() == "true"
            out += [[h, data] for h in c["params"]["hashes"].split("|")]
    return out


def leave_and_return(c, h):
    """The torrent is gone for one scan. Before rc.5 its candidate then stays "gone" for good."""
    world = ctl("deluge", "GET", "/world")
    ts = world["clients"]["deluge"]["torrents"]
    without = json.loads(json.dumps(world))
    without["clients"]["deluge"]["torrents"] = [t for t in ts if t["hash"] != h]
    assert len(without["clients"]["deluge"]["torrents"]) == len(ts) - 1
    for w in (without, world):
        ctl("deluge", "PUT", "/world", json=w)
        scan(c)
    x = next(x for x in page(c, "/candidates") if x["hash"] == h)
    return x["status"] == "gone"  # from rc.5 on it starts over at once


def seed(token, out):
    c = client()
    s = ok(c.post("/auth/setup", json={"username": "owner", "password": "demo-owner-pw", "setup_token": token}))
    key = ok(c.post("/settings/api-key/regenerate", headers={"X-CSRF-Token": s["csrf_token"]}))["api_key"]
    open(KEYF, "w").write(key)
    c = client(key)
    for kind, name, port, k in (
        ("sonarr", "Sonarr", 18989, "mock-sonarr-key"),
        ("radarr", "Radarr", 17878, "mock-radarr-key"),
    ):
        i = ok(c.post("/instances", json={"name": name, "kind": kind, "url": f"{M}:{port}", "api_key": k}))
        assert ok(c.post(f"/instances/{i['id']}/test"))["ok"]
    for body in (
        {"name": "Deluge", "kind": "deluge", "url": f"{M}:18112", "password": "mock-deluge"},
        {
            "name": "qBittorrent",
            "kind": "qbittorrent",
            "url": f"{M}:18080",
            "username": "admin",
            "password": "mock-qbit",
        },
    ):
        d = ok(c.post("/download-clients", json=body))
        assert ok(c.post(f"/download-clients/{d['id']}/test"))["ok"]
    p = ok(
        c.post(
            "/media-servers",
            json={
                "name": "Plex",
                "kind": "plex",
                "url": f"{M}:32401",
                "token": "mock-plex-token",
                "path_mappings": [
                    {"server_prefix": "/data/movies", "arr_prefix": "/media/movies"},
                    {"server_prefix": "/data/tv", "arr_prefix": "/media/tv"},
                ],
            },
        )
    )
    assert ok(c.post(f"/media-servers/{p['id']}/test"))["ok"]
    ok(
        c.post(
            "/rules",
            json={
                "name": "Strict tracker",
                "priority": 10,
                "tracker_patterns": ["tracker-strict.example.org"],
                "min_seed_time_hours": 720,
                "min_ratio": None,
                "seed_requirement": "all",
                "grace_hours": 96,
                "action": "remove_keep_data",
            },
        )
    )
    ok(c.post("/exclusions", json={"kind": "label", "value": "keep", "note": "never touch"}))
    ok(c.patch("/settings", json={"mode": "manual", "max_actions_per_run": 4, "file_fetch_pause_ms": 0}))
    for _ in range(4):  # finish file-list indexing
        scan(c)
        if not ok(c.get("/dashboard"))["file_indexing"]:
            break
    cands = [x for x in page(c, "/candidates") if x["status"] == "pending_approval"]
    print("pending", len(cands))
    a = ok(c.post(f"/candidates/{cands[0]['id']}/approve"))
    wait_run(c, a["apply_run_id"])
    ok(c.post(f"/candidates/{cands[1]['id']}/skip"))
    ok(c.post(f"/candidates/{cands[2]['id']}/exclude"))
    scan(c)
    deluge = next(d["id"] for d in ok(c.get("/download-clients")) if d["kind"] == "deluge")
    returned = next(x for x in cands[3:] if x["client_id"] == deluge)
    stays_gone = leave_and_return(c, returned["hash"])
    ok(c.patch("/settings", json={"max_actions_per_run": 0}))
    left = [x for x in page(c, "/candidates") if x["status"] == "pending_approval"]
    keep = next((x for x in left if x["delete_data"]), left[0])
    wait_run(c, ok(c.post(f"/candidates/{keep['id']}/approve"))["apply_run_id"])
    keep = ok(c.get(f"/candidates/{keep['id']}"))
    assert keep["status"] == "approved", keep["status"]
    json.dump(
        {"returned": returned["hash"] if stays_gone else None, "approved": keep["hash"]},
        open(os.path.join(out, "expect.json"), "w"),
    )
    print("seeded; audit entries", len(page(c, "/audit")), "removals", removals())


def snap(out, do_scan):
    c = client(open(KEYF).read().strip())
    if do_scan:
        run = scan(c)
        print("scan", run["status"], {k: v for k, v in run["stats"].items() if k not in ("groups",)})
    t = {
        x["hash"]: {
            "superseded": x["superseded"],
            "headline": x["headline_reason"],
            "codes": [r["code"] for r in x["reasons"]],
            "cross": x.get("is_cross_seed", False),
            "parents": x.get("cross_seed_parents", []),
        }
        for x in page(c, "/torrents")
    }
    cd = {
        x["hash"]: {
            "status": x["status"],
            "delete_data": x["delete_data"],
            "action": x["planned_action"],
            "reclaim": x["reclaimable_bytes"],
            "rule": x["rule_name"],
            "codes": [r["code"] for r in x["reasons"]],
            "group": x.get("data_group", []),
            "decided": [x["decided_by"], x["decided_at"]],
            "vanished": x.get("shares_data_with_vanished", []),
            "kind": None if x.get("kind") == "superseded" else x.get("kind"),
            "unregistered": x.get("unregistered"),
        }
        for x in page(c, "/candidates")
    }
    st = ok(c.get("/settings"))
    json.dump(
        {
            "torrents": t,
            "candidates": cd,
            "settings": {
                k: st.get(k)
                for k in (
                    "mode",
                    "max_actions_per_run",
                    "scan_interval_minutes",
                    "scheduler_enabled",
                    "clean_cross_seeds",
                    "cross_seeds_use_hardlinks",
                    "cross_seed_policy",
                )
            },
            "rules": [(r["name"], r["tracker_patterns"], r["action"]) for r in ok(c.get("/rules"))],
            "exclusions": [(e["kind"], e["value"]) for e in ok(c.get("/exclusions"))],
            "sources": [
                x["name"]
                for x in ok(c.get("/instances")) + ok(c.get("/download-clients")) + ok(c.get("/media-servers"))
            ],
            "audit": [
                [a[k] for k in ("id", "ts", "event", "actor", "result", "hash", "message")]
                for a in page(c, "/audit", include_dry_run="true")
            ],
            "runs": [[r[k] for k in ("id", "status", "trigger", "started_at")] for r in page(c, "/runs")],
            "removals": removals(),
            "rc5": {k: st[k] for k in st if "unregistered" in k and k not in V21},
            "rc6": {k: st[k] for k in st if k.startswith("daily_check")},
            "v21": {**{k: st[k] for k in V21 if k in st}, **added_in_2_1(c)},
            "in_advance": [x["hash"] for x in page(c, "/candidates") if x.get("advance_approval")],
        },
        open(out, "w"),
        indent=1,
        sort_keys=True,
    )
    print("snap", out, len(t), "torrents", len(cd), "candidates")


# 2.1: everything off, nothing set up, no torrent marked
V21 = {"unregistered_auto": "off", "protect_rare": False, "rare_max_seeders": 3}
V21 |= {"outage_hold_expires": False, "outage_hold_days": 14}  # 2.1.0-rc.2
V21 |= {"full_scan_daily": False, "recheck_enabled": False, "recheck_interval_minutes": 180}


def added_in_2_1(c):
    """What must be empty after the upgrade; {} on a version before 2.1."""
    if c.get("/prowlarr").status_code == 404:
        return {}
    cands = page(c, "/candidates")
    return {
        "prowlarr": ok(c.get("/prowlarr")),
        "rule limits": [r["rare_max_seeders"] for r in ok(c.get("/rules")) if r["rare_max_seeders"] is not None],
        "marked": [x["hash"] for x in cands if x["rare"] or x["listing"] or x["auto_removal"]],
    }


NEW_FIELDS = ("cross", "parents", "group", "vanished", "kind", "unregistered")


def compare(pa, pb, d=None):
    a, b = (json.load(open(p)) for p in (pa, pb))
    print("settings after the upgrade:", b["settings"], b["rc5"])
    diff = 0
    if b["rc5"] not in ({}, a["rc5"]) and b["rc5"] != {
        "clean_unregistered": False,
        "unregistered_min_scans": 3,
        "unregistered_min_hours": 48,
    }:
        print("DIFF new settings not at their defaults", b["rc5"])
        diff += 1
    if b["rc6"] not in ({}, {"daily_check_enabled": True, "daily_check_time": "04:00"}) or b["in_advance"]:
        print("DIFF daily check", b["rc6"], "approved in advance", b["in_advance"])
        diff += 1
    if b["v21"] not in ({}, a["v21"]) and b["v21"] != {
        **V21,
        "prowlarr": None,
        "rule limits": [],
        "marked": [],
        **a["v21"],
    }:
        print("DIFF 2.1", b["v21"])
        diff += 1
    returned = json.load(open(os.path.join(d, "expect.json")))["returned"] if d else None
    ready = {h for h, x in b["candidates"].items() if x["status"] in READY}
    fresh = ready - {h for h, x in a["candidates"].items() if x["status"] in READY}
    if fresh:
        print("DIFF newly ready", fresh)
        diff += 1
    if returned:
        x, y = a["candidates"].pop(returned), b["candidates"].pop(returned)
        print("returned torrent:", x["status"], "->", y["status"], y["codes"])
        if x["status"] not in ("gone", "waiting") or y["status"] not in ("gone", "waiting"):
            diff += 1
    for k in ("audit", "runs"):  # history is only ever added to
        lost = [e for e in a[k] if e not in b[k]]
        if lost:
            print("DIFF", k, "entries lost or changed", len(lost), lost[:2])
            diff += 1
    if a["removals"] != b["removals"]:
        print("DIFF removals", a["removals"], b["removals"])
        diff += 1
    for sec in ("torrents", "candidates"):
        ka, kb = set(a[sec]), set(b[sec])
        if ka != kb:
            print(sec, "keys differ", len(ka ^ kb))
            diff += 1
        for h in ka & kb:
            x, y = dict(a[sec][h]), dict(b[sec][h])
            for k in NEW_FIELDS:
                if k in y and y[k] not in (False, [], None):
                    print("NEW FIELD SET", sec, h, k, y[k])
                    diff += 1
                x.pop(k, None)
                y.pop(k, None)
            if x != y:
                print("DIFF", sec, h, x, y)
                diff += 1
    for k in ("rules", "exclusions", "sources", "settings"):
        if k == "settings":
            a[k] = {kk: v for kk, v in a[k].items() if v is not None}  # settings the old version did not have
            b[k] = {kk: v for kk, v in b[k].items() if kk in a[k]}
        if a[k] != b[k]:
            print("DIFF", k, a[k], b[k])
            diff += 1
    print("audit entries", len(a["audit"]), "->", len(b["audit"]), "runs", len(a["runs"]), "->", len(b["runs"]))
    print(
        "RESULT",
        "identical" if diff == 0 else f"{diff} differences",
        len(a["torrents"]),
        "torrents",
        len(a["candidates"]),
        "candidates",
    )
    return diff


def finish(d, old):
    c = client(open(KEYF).read().strip())
    old, h = json.load(open(old)), json.load(open(os.path.join(d, "expect.json")))["approved"]
    ok(c.patch("/settings", json={"max_actions_per_run": 4}))
    run = scan(c)
    new = [x for x in removals() if x not in old["removals"]]
    if new != [[h, old["candidates"][h]["delete_data"]]]:
        raise SystemExit(f"expected only {h} (data {old['candidates'][h]['delete_data']}), got {new}; run {run}")
    print("approval from before the upgrade executed:", new)


if __name__ == "__main__":
    if sys.argv[1] == "cmp":
        sys.exit(1 if compare(*sys.argv[2:5]) else 0)
    KEYF = os.path.join(sys.argv[3] if sys.argv[1] == "seed" else sys.argv[2], "key")
    if sys.argv[1] == "seed":
        seed(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "finish":
        finish(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "mode":  # mode DIR MODE: e.g. report, as the owner runs it
        ok(client(open(KEYF).read().strip()).patch("/settings", json={"mode": sys.argv[3]}))
    else:
        snap(sys.argv[3], "--scan" in sys.argv)
