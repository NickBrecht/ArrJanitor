"""Scale measurement against the mocks' scale world (about 3,700 torrents), API only. By hand with docker/dev/demo.sh
(AJ_DEMO_WORLD=scale) or for two images by docker/dev/scale-compare.sh.

  scale_measure.py TOKEN [--clean-cross-seeds] [--clean-unregistered] [--act] [--steady N] [--json FILE]
--act: afterwards approve one candidate and measure its run. --json: seconds and client calls per run, for the
comparison (needs AJ_CTL "deluge=URL": the mock's control API). AJ_BASE, AJ_MOCKS as in upgrade_world.py.
Setup, Sonarr + Deluge + Plex (as the scale world has them), then a first scan (file lists indexed with the default
budget) and N steady scans; prints wall time and server time of each scan and the run stats. The caller samples RSS
and database size (the app container's memory and /config files).
"""

import json
import os
import sys
import time
from collections import Counter

import httpx

BASE = os.environ.get("AJ_BASE", "http://127.0.0.1:18484/api/v1")
M = os.environ.get("AJ_MOCKS", "http://aj-demo-mocks")
CTL = dict(x.split("=", 1) for x in os.environ.get("AJ_CTL", "").split())


def ok(r: httpx.Response) -> dict:
    if r.status_code >= 300:
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code} {r.text[:300]}")
    return r.json() if r.content else {}


def client_calls() -> list[str]:
    """One label per request the Deluge mock got: the RPC, and for listings whether all or some torrents and files."""
    if "deluge" not in CTL:
        return []
    out = []
    for r in httpx.get(f"{CTL['deluge']}/__mock__/requests", timeout=60, trust_env=False).json():
        label = str(r.get("rpc"))
        if label == "core.get_torrents_status":
            label += " all" if r.get("ids") is None else " some"
            label += " with files" if "files" in r.get("keys", []) else ""
        out.append(label)
    return out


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
    if "--clean-unregistered" in sys.argv:
        ok(c.patch("/settings", json={"clean_unregistered": True}))
    result = {}
    for n in range(1 + steady):
        seen = len(client_calls())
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
        result[label] = {"seconds": round(wall, 2), "calls": Counter(client_calls()[seen:])}
        print(f"{label} {run['status']} wall={wall:.2f}s 409s={conflicts} stats={json.dumps(st)} groups={groups}")
    if "--act" in sys.argv:
        ok(c.patch("/settings", json={"mode": "manual", "max_actions_per_run": 1}))
        q = {"status": "pending_approval", "page_size": 1}
        cand = ok(c.get("/candidates", params=q))["items"][0]
        seen = len(client_calls())
        t0 = time.monotonic()
        rid = ok(c.post(f"/candidates/{cand['id']}/approve"))["apply_run_id"]
        while (run := ok(c.get(f"/runs/{rid}")))["status"] == "running":
            time.sleep(0.25)
        wall = time.monotonic() - t0
        assert run["stats"]["actions_ok"] == 1, run
        result["act"] = {"seconds": round(wall, 2), "calls": Counter(client_calls()[seen:])}
        print(f"act {run['status']} wall={wall:.2f}s")
    if "--json" in sys.argv:
        with open(sys.argv[sys.argv.index("--json") + 1], "w") as f:
            json.dump(result, f, indent=1)
    d = ok(c.get("/dashboard"))
    print("counts", json.dumps(d.get("candidate_counts")), "indexing", json.dumps(d.get("file_indexing")))
    print("cross_seed torrents", ok(c.get("/torrents", params={"cross_seed": "true", "page_size": 1})).get("total"))


if __name__ == "__main__":
    main()
