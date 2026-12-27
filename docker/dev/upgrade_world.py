"""Helper of upgrade-world-test.sh (API only, demo app on 127.0.0.1:18484, demo mocks on the container network).

upgrade_world.py seed TOKEN DIR       setup, every demo source, a rule, a label exclusion, manual mode cap 4,
                                      index file lists, approve one candidate (executed), skip one, exclude one
upgrade_world.py snap DIR OUT [--scan]  optionally scan, then dump torrents, candidates, settings, rules, sources
upgrade_world.py cmp OLD NEW          exit 1 unless both dumps give the same results (new fields must be empty)
"""

import json
import os
import sys
import time

import httpx

BASE = "http://127.0.0.1:18484/api/v1"
KEYF = ""
M = "http://aj-demo-mocks"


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


def seed(token):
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
    print("seeded; audit entries", len(page(c, "/audit")))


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
            "audit_n": len(page(c, "/audit")),
        },
        open(out, "w"),
        indent=1,
        sort_keys=True,
    )
    print("snap", out, len(t), "torrents", len(cd), "candidates")


def compare(pa, pb):
    a, b = (json.load(open(p)) for p in (pa, pb))
    print("settings after the upgrade:", b["settings"])
    diff = 0
    for sec in ("torrents", "candidates"):
        ka, kb = set(a[sec]), set(b[sec])
        if ka != kb:
            print(sec, "keys differ", len(ka ^ kb))
            diff += 1
        for h in ka & kb:
            x, y = dict(a[sec][h]), dict(b[sec][h])
            for k in ("cross", "parents", "group"):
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
    print("audit entries", a["audit_n"], "->", b["audit_n"])
    print(
        "RESULT",
        "identical" if diff == 0 else f"{diff} differences",
        len(a["torrents"]),
        "torrents",
        len(a["candidates"]),
        "candidates",
    )
    return diff


if __name__ == "__main__":
    if sys.argv[1] == "cmp":
        sys.exit(1 if compare(sys.argv[2], sys.argv[3]) else 0)
    KEYF = os.path.join(sys.argv[3] if sys.argv[1] == "seed" else sys.argv[2], "key")
    if sys.argv[1] == "seed":
        seed(sys.argv[2])
    elif sys.argv[1] == "mode":  # mode DIR MODE: e.g. report, as the owner runs it
        ok(client(open(KEYF).read().strip()).patch("/settings", json={"mode": sys.argv[3]}))
    else:
        snap(sys.argv[3], "--scan" in sys.argv)
