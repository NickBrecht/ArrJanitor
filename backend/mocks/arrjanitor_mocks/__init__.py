"""Localhost mock servers for Sonarr, Radarr, Deluge, qBittorrent, Transmission (owned by Integrations).

Test-only; never shipped in the Docker image. Contract: docs/SPEC.md section 9.

    from arrjanitor_mocks import MockWorld, start_mocks
    world = MockWorld.from_file(scenario_path("d1_movie_upgrade"))
    with start_mocks(world, kinds=("radarr", "deluge")) as mocks:
        mocks.url("radarr"); mocks.credentials("deluge"); mocks.calls("deluge")
"""

from pathlib import Path

from .hub import Fault, MockHub
from .server import DEFAULT_PORTS, RunningMocks, start_mocks
from .world import CREDENTIALS, MockWorld, fake_passkey_fragments

SCENARIO_DIR = Path(__file__).parent / "scenarios"


def scenario_path(name: str) -> Path:
    """Path of a canonical scenario file, e.g. scenario_path("d2_season_pack")."""
    return SCENARIO_DIR / (name if name.endswith(".json") else f"{name}.json")


__all__ = [
    "CREDENTIALS",
    "DEFAULT_PORTS",
    "SCENARIO_DIR",
    "Fault",
    "MockHub",
    "MockWorld",
    "RunningMocks",
    "fake_passkey_fragments",
    "scenario_path",
    "start_mocks",
]
