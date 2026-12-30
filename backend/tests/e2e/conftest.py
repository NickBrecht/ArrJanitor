"""E2E fixtures. Every test here is marked ``e2e``; run just these with ``uv run pytest -m e2e``, all
others with ``-m "not e2e"``. They wait as long as the product does, so CI runs them in shards (AJ_E2E_SHARD)."""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from .harness import Api, BackendProcess, Clock, Stack

DURATIONS = Path(__file__).with_name("durations.json")  # test function -> seconds per case; see durations.py
UNKNOWN = 20.0  # a test nobody has measured yet


def seconds(names: list[str]) -> list[float]:
    """What each test (node id) takes, as far as it was measured."""
    known = json.loads(DURATIONS.read_text())
    return [known.get(n.split("[")[0].split("/")[-1], UNKNOWN) for n in names]


def shard(costs: list[float], index: int, total: int) -> list[int]:
    """Positions of the tests that shard ``index`` (1-based) of ``total`` runs: the longest first, each to the shard
    with the least to do so far. Every position is in exactly one shard, and every shard computes the same division."""
    if not 1 <= index <= total:
        raise ValueError(f"shard {index}/{total}")
    load, parts = [0.0] * total, [[] for _ in range(total)]
    for i in sorted(range(len(costs)), key=lambda i: (-costs[i], i)):
        k = min(range(total), key=lambda k: (load[k], len(parts[k]), k))
        load[k] += costs[i]
        parts[k].append(i)
    return sorted(parts[index - 1])


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark everything here ``e2e``; with AJ_E2E_SHARD=2/6 (CI) keep only that part of the e2e tests."""
    here = Path(__file__).parent
    mine = [item for item in items if here in Path(item.fspath).parents]
    for item in mine:
        item.add_marker(pytest.mark.e2e)
    part = os.environ.get("AJ_E2E_SHARD")
    if part:
        index, total = (int(x) for x in part.split("/"))
        keep = {id(mine[i]) for i in shard(seconds([x.nodeid for x in mine]), index, total)}
        config.hook.pytest_deselected(items=[x for x in mine if id(x) not in keep])
        items[:] = [x for x in items if id(x) in keep or x not in mine]


def _mocks_module() -> Any:
    try:
        import arrjanitor_mocks as m

        m.MockWorld, m.start_mocks  # noqa: B018 - names fixed by SPEC section 9
    except (ImportError, AttributeError) as exc:
        pytest.skip(f"arrjanitor_mocks.start_mocks not available yet (Integrations, SPEC 9): {exc}")
    return m


@pytest.fixture
def mocks_mod() -> Any:
    return _mocks_module()


@pytest.fixture
def new_world(mocks_mod: Any) -> Callable[[], Any]:
    return mocks_mod.MockWorld


@pytest.fixture
def backend_env(request: pytest.FixtureRequest) -> dict[str, str]:
    """Extra environment for the server process; tests select a named fixture via indirect parametrization."""
    name = getattr(request, "param", None)
    return request.getfixturevalue(f"{name}_env") if name else {}


@pytest.fixture
def backend(tmp_path: Path, backend_env: dict[str, str]) -> Iterator[BackendProcess]:
    proc = BackendProcess(tmp_path / "config", extra_env=backend_env).start()
    try:
        yield proc
    finally:
        proc.stop()


@pytest.fixture
def api(backend: BackendProcess) -> Iterator[Api]:
    client = Api(backend.base_url)
    client.bootstrap(backend.setup_token())
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def clock(tmp_path: Path) -> Clock:
    return Clock(tmp_path / "clock")


@pytest.fixture
def clocked_env(clock: Clock) -> dict[str, str]:
    """``backend_env`` for a server whose clock the test moves; the scheduler task (daily check) runs. It starts at noon
    of the next day (UTC), whatever time it is here: the next daily check is 16 hours away."""
    clock.set((datetime.now(UTC) + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0))
    return {**clock.env(), "ARRJANITOR_SCHEDULER": "true", "TZ": "UTC"}


@pytest.fixture
def logbomb_env(tmp_path: Path) -> dict[str, str]:
    """A server that writes the log lines a test puts into ``tmp_path / "bomb"`` (see logbomb/sitecustomize.py)."""
    path = os.pathsep.join(x for x in (str(Path(__file__).parent / "logbomb"), os.environ.get("PYTHONPATH", "")) if x)
    return {"AJ_E2E_LOG_BOMB": str(tmp_path / "bomb"), "PYTHONPATH": path}


@pytest.fixture
def stack(mocks_mod: Any, backend: BackendProcess, api: Api) -> Iterator[Callable[[Any], Stack]]:
    """``stack(world)`` -> Stack: mocks started with the world (rebased to now), services registered via API."""
    with contextlib.ExitStack() as es:

        def make(world: Any, *, path_mappings: dict[str, list[dict[str, str]]] | None = None) -> Stack:
            world = world.rebased(datetime.now(UTC))
            # mock names (instances, clients, Plex servers); every name is a running mock
            kinds = tuple(world.instances) + tuple(world.clients) + tuple(p.name for p in getattr(world, "plex", []))
            kinds += ("prowlarr",) if getattr(world, "prowlarr", None) else ()
            try:
                mocks = es.enter_context(mocks_mod.start_mocks(world, names=kinds))
            except (KeyError, ValueError, NotImplementedError) as exc:
                pytest.skip(f"mock kind not available yet in arrjanitor_mocks ({kinds}): {exc!r}")
            s = Stack(api=api, backend=backend, mocks=mocks, world=world, kinds=kinds)
            s.register_all(path_mappings)
            # a new installation has both schedules of 7.1 on; tests of them switch them on again (test_schedules.py)
            if "recheck_enabled" in api.get("/settings"):
                s.settings(full_scan_daily=False, recheck_enabled=False)
            return s

        yield make
