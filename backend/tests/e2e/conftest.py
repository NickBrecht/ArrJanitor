"""E2E fixtures. Every test here is marked ``e2e``; run just these with ``uv run pytest -m e2e``."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from .harness import Api, BackendProcess, Stack


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if here in Path(item.fspath).parents:
            item.add_marker(pytest.mark.e2e)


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
def stack(mocks_mod: Any, backend: BackendProcess, api: Api) -> Iterator[Callable[[Any], Stack]]:
    """``stack(world)`` -> Stack: mocks started with the world (rebased to now), services registered via API."""
    with contextlib.ExitStack() as es:

        def make(world: Any, *, path_mappings: dict[str, list[dict[str, str]]] | None = None) -> Stack:
            world = world.rebased(datetime.now(UTC))
            # mock names (instances, clients, Plex servers); every name is a running mock
            kinds = tuple(world.instances) + tuple(world.clients) + tuple(p.name for p in getattr(world, "plex", []))
            try:
                mocks = es.enter_context(mocks_mod.start_mocks(world, names=kinds))
            except (KeyError, ValueError, NotImplementedError) as exc:
                pytest.skip(f"mock kind not available yet in arrjanitor_mocks ({kinds}): {exc!r}")
            s = Stack(api=api, backend=backend, mocks=mocks, world=world, kinds=kinds)
            s.register_all(path_mappings)
            return s

        yield make
