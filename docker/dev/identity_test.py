"""Two versions of the server make the same decisions and send the clients the same requests (SPEC 6.8 W3).

  cd backend && uv run python ../docker/dev/identity_test.py OLD_SRC [NEW_SRC] [--jobs 3] [--only NAME]
OLD_SRC, NEW_SRC: a ``backend/src`` directory (git archive v2.0.0-rc.6 backend/src | tar -x -C DIR); NEW_SRC defaults to
this checkout. Every scenario world of the mocks runs on both, in automatic mode and in manual mode with every pending
candidate approved, with all optional clean-ups on and off, three scans each with two days in between. Compared per
scan: status, kind, action, data handling, reasons and group of every candidate, the headline of every torrent, the
run's counts, and every call and request the mocks got (clients: in order). Functions that only the new version has are
not used.
"""

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path[:0] = [str(BACKEND), str(BACKEND / "mocks")]
OPTIONS = {"plain": {}, "all": {"clean_cross_seeds": True, "clean_unregistered": True, "unregistered_min_scans": 2}}

# what 2.1 reads in the same listing in addition (seeders)
MORE_KEYS = {"total_seeds", "num_complete"}
FIELDS = ("status", "kind", "decision", "planned_action", "delete_data", "requires_approval", "reclaimable_bytes")
FIELDS += ("shares_data_with", "possible_linked_copies", "unaccounted_files")


def requests_of(s: Any, name: str) -> list[Any]:
    out = [
        [
            r.get("method"),
            r.get("rpc") or r.get("path"),
            r.get("ids"),
            sorted(set(r.get("keys") or r.get("fields") or []) - MORE_KEYS),
        ]
        for r in s.mocks.requests(name)
    ]
    return out if name in s.world.clients else sorted(out, key=str)  # the arrs are asked in parallel: no fixed order


def decision(c: dict[str, Any]) -> dict[str, Any]:
    out = {k: c.get(k) for k in FIELDS}
    return out | {"codes": [x["code"] for x in c["reasons"]], "group": [m["hash"] for m in c["data_group"]]}


def play(src: str, scenario: str, mode: str, options: str) -> list[Any]:
    from tests.e2e.harness import Api, BackendProcess, Stack

    import arrjanitor_mocks
    from arrjanitor_mocks.scenarios import SCENARIOS

    out = []
    with tempfile.TemporaryDirectory() as tmp:
        world = SCENARIOS[scenario]().rebased(datetime.now(UTC))
        names = (*world.instances, *world.clients, *(p.name for p in world.plex))
        server = BackendProcess(Path(tmp) / "config", extra_env={"PYTHONPATH": os.pathsep.join([src])}).start()
        api = Api(server.base_url)
        try:
            api.bootstrap(server.setup_token())
            with arrjanitor_mocks.start_mocks(world, names=names) as mocks:
                s = Stack(api=api, backend=server, mocks=mocks, world=world, kinds=names)
                try:
                    s.register_all()
                except AssertionError:  # worlds with a broken service: scan what is registered
                    pass
                s.settings(mode=mode, file_fetch_pause_ms=0, max_actions_per_run=50, **OPTIONS[options])
                for _ in range(3):
                    stats = s.scan(expect_status={"succeeded", "partial"})["stats"]
                    if mode == "manual":
                        ids = [c["id"] for c in s.candidates().values() if c["status"] == "pending_approval"]
                        if ids:
                            r = api.post("/candidates/bulk", {"ids": sorted(ids), "verb": "approve"})
                            s.wait_run(r["apply_run_id"])
                    out.append(
                        {
                            "candidates": {h: decision(c) for h, c in sorted(s.candidates().items())},
                            "torrents": {h: t["headline_reason"] for h, t in sorted(s.torrents().items())},
                            "stats": {k: v for k, v in stats.items() if k not in ("tracker_holds",)},
                            "calls": {n: s.calls(n) for n in names},
                            "requests": {n: requests_of(s, n) for n in names},
                        }
                    )
                    mocks.advance(days=2)
        finally:
            api.close()
            server.stop()
    return json.loads(json.dumps(out))


def difference(a: Any, b: Any, path: str = "") -> Iterator[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a and path.endswith("/stats") and b[k] in (0, [], False):
                continue  # a counter only the new version has
            yield from difference(a.get(k), b.get(k), f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            yield from difference(x, y, f"{path}[{i}]")
    elif a != b:
        yield f"{path}: {str(a)[:160]} != {str(b)[:160]}"


def one(job: tuple[str, str, str, str, str]) -> tuple[str, int, list[str]]:
    old, new, scenario, mode, options = job
    a, b = play(old, scenario, mode, options), play(new, scenario, mode, options)
    removed = sum(len(c) for c in a[-1]["calls"].values())
    return f"{scenario} {mode} {options}", removed, list(difference(a, b))[:5]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old")
    ap.add_argument("new", nargs="?", default=str(BACKEND / "src"))
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    from arrjanitor_mocks.scenarios import SCENARIOS

    jobs = [
        (os.path.abspath(a.old), os.path.abspath(a.new), n, m, o)
        for n in sorted(SCENARIOS)
        if a.only in n
        for m in ("auto", "manual")
        for o in OPTIONS
    ]
    bad = acted = 0
    with ProcessPoolExecutor(a.jobs) as pool:
        for name, removed, diff in pool.map(one, jobs):
            acted += removed
            bad += bool(diff)
            print(
                "FAIL" if diff else "ok  ",
                name,
                f"({removed} removals)",
                *diff,
                sep="\n     " if diff else " ",
                flush=True,
            )
    print("FAIL" if bad else "PASS", f"identity: {len(jobs)} runs, {acted} removals, {bad} different")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
