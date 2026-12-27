"""Scale measurement against the demo scale world (docker/dev/demo.sh with AJ_DEMO_WORLD=scale), API only.

  scale_measure.py TOKEN [--clean-cross-seeds] [--steady N]
Setup, Sonarr + Deluge + Plex (as the scale world has them), then a first scan (file lists indexed with the default
budget) and N steady scans; prints wall time and server time of each scan and the run stats. The caller samples RSS
and database size (the app container's memory and /config files).
"""

import json
import sys
import time

import httpx

BASE = "http://127.0.0.1:18484/api/v1"
M = "http://aj-demo-mocks"


def ok(r: httpx.Response) -> dict:
    if r.status_code >= 300:
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code} {r.text[:300]}")
    return r.json() if r.content else {}


def main() -> None:
    token = sys.argv[1]
    steady = int(sys.argv[sys.argv.index("--steady") + 1]) if "--steady" in sys.argv else 3
    c = httpx.Client(base_url=BASE, timeout=300, trust_env=False)
    s = ok(c.post("/auth/setup", json={"username": "owner", "password": "demo-owner-pw", "setup_token": token}))
    key = ok(c.post("/settings/api-key/regenerate", headers={"X-CSRF-Token": s["csrf_token"]}))["api_key"]
    c.cookies.clear()
    c.headers["X-Api-Key"] = key
    ok(
        c.post(
            "/instances", json={"kind": "sonarr", "name": "Sonarr", "url": f"{M}:18989", "api_key": "mock-sonarr-key"}
        )
    )
    ok(
        c.post(
            "/download-clients",
            json={"kind": "deluge", "name": "Deluge", "url": f"{M}:18112", "password": "mock-deluge"},
        )
    )
    maps = [
        {"server_prefix": "/data/movies", "arr_prefix": "/media/movies"},
        {"server_prefix": "/data/tv", "arr_prefix": "/media/tv"},
    ]
    plex = {"kind": "plex", "name": "Plex", "url": f"{M}:32401", "token": "mock-plex-token", "timeout_s": 120}
    ok(c.post("/media-servers", json={**plex, "path_mappings": maps}))
    if "--clean-cross-seeds" in sys.argv:
        ok(c.patch("/settings", json={"clean_cross_seeds": True}))
    for n in range(1 + steady):
        t0 = time.monotonic()
        conflicts = 0
        while (r := c.post("/runs", json={"dry_run": False})).status_code == 409:  # previous run still finishing
            conflicts += 1
            time.sleep(0.2)
        rid = ok(r)["id"]
        while (run := ok(c.get(f"/runs/{rid}")))["status"] == "running":
            time.sleep(0.25)
        wall = time.monotonic() - t0
        st = {k: v for k, v in run["stats"].items() if k != "groups"}
        label = "first" if n == 0 else f"steady{n}"
        groups = len(run["stats"].get("groups", []))
        print(f"{label} {run['status']} wall={wall:.2f}s 409s={conflicts} stats={json.dumps(st)} groups={groups}")
    d = ok(c.get("/dashboard"))
    print("counts", json.dumps(d.get("candidate_counts")), "indexing", json.dumps(d.get("file_indexing")))
    print("cross_seed torrents", ok(c.get("/torrents", params={"cross_seed": "true", "page_size": 1})).get("total"))


if __name__ == "__main__":
    main()
