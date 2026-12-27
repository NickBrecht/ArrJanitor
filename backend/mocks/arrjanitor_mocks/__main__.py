"""CLI: python -m arrjanitor_mocks --scenario FILE|NAME [--ports default|ephemeral] [--kinds ...] [--host ADDR]

Starts the mocks on 127.0.0.1 (``--host`` only inside a container network), prints URLs and credentials, runs
until Ctrl-C. Built-in names: the scenario files plus ``scale`` (owner scale, built on start).
Scenario dates are rebased to "now" unless --no-rebase is given.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

from .scenarios import BUILD_ONLY, SCENARIOS
from .server import ALL_KINDS, DEFAULT_PORTS, HOST, run_forever
from .world import MockWorld


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m arrjanitor_mocks", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--scenario", help=f"scenario JSON file or a built-in name ({', '.join([*SCENARIOS, *BUILD_ONLY])})"
    )
    ap.add_argument(
        "--host",
        default=HOST,
        help="bind address (default 127.0.0.1). Anything else exposes the mocks: use only inside a container network",
    )
    ap.add_argument("--ports", choices=("default", "ephemeral"), default="default")
    ap.add_argument("--kinds", default=",".join(ALL_KINDS), help="comma-separated mock kinds to start")
    ap.add_argument("--no-rebase", action="store_true", help="keep the scenario's absolute dates")
    ap.add_argument(
        "--url-base",
        action="append",
        default=[],
        metavar="NAME=/base",
        help="serve a mock under a URL base, e.g. sonarr=/sonarr",
    )
    args = ap.parse_args(argv)

    if args.scenario is None:
        world = MockWorld()
    elif args.scenario in SCENARIOS:
        world = SCENARIOS[args.scenario]()
    elif args.scenario in BUILD_ONLY:
        world = BUILD_ONLY[args.scenario]()
    else:
        world = MockWorld.from_file(Path(args.scenario))
    if not args.no_rebase:
        world = world.rebased(datetime.now(UTC).replace(microsecond=0))
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    url_bases = dict(x.split("=", 1) for x in args.url_base)
    ports = None
    if args.ports == "default":
        ports = {}
        for name, inst in world.instances.items():
            ports[name] = DEFAULT_PORTS[inst.kind] if name == inst.kind else 0
        for name, c in world.clients.items():
            ports[name] = DEFAULT_PORTS[c.kind] if name == c.kind else 0
        for p in world.plex:
            ports[p.name] = DEFAULT_PORTS["plex"] if p.name == "plex" else 0
        for k in kinds:
            ports.setdefault(k, DEFAULT_PORTS[k])
    if args.host != HOST:
        print(f"WARNING: mocks bind to {args.host}, not 127.0.0.1", file=sys.stderr, flush=True)
    running = run_forever(world, kinds=kinds, ports=ports, url_bases=url_bases, host=args.host)
    for name in running.names:
        creds = " ".join(f"{k}={v}" for k, v in running.credentials(name).items())
        print(f"{name:14s} {running.url(name):40s} {creds}")
    print("control API: <url>/__mock__/{world,calls,requests,reset,faults}   Ctrl-C to stop", flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    stop.wait()
    running.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
