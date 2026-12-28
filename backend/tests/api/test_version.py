"""One release version everywhere: PEP 440 in the package, SemVer in the UI/API/OpenAPI/tag/package.json."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from packaging.version import Version

from arrjanitor import DISPLAY_VERSION, __version__

BACKEND = Path(__file__).resolve().parents[2]
ROOT = BACKEND.parent


def test_package_and_display_versions_agree() -> None:
    assert tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]["version"] == __version__
    assert str(Version(__version__)) == __version__  # already normalised PEP 440
    assert Version(DISPLAY_VERSION) == Version(__version__)  # 2.0.0-rc.2 == 2.0.0rc2


def test_api_and_openapi_report_the_display_version(client) -> None:  # noqa: ANN001
    assert client.get("/api/v1/health").json()["version"] == DISPLAY_VERSION
    assert json.loads((ROOT / "docs/api/openapi.json").read_text())["info"]["version"] == DISPLAY_VERSION


def test_frontend_package_version() -> None:
    version = json.loads((ROOT / "frontend/package.json").read_text())["version"]
    if version == "0.0.0":
        pytest.skip("frontend/package.json not versioned yet (set it to DISPLAY_VERSION)")
    assert version == DISPLAY_VERSION


def test_unraid_template_and_changelog_name_the_version() -> None:
    xml = (ROOT / "unraid/arrjanitor.xml").read_text()
    # Channel rule: release candidates follow the moving tag :rc as a Beta template, final releases :latest.
    prerelease = "-" in DISPLAY_VERSION
    channel = "rc" if prerelease else "latest"
    assert f"<Repository>ghcr.io/nickbrecht/arrjanitor:{channel}</Repository>" in xml
    assert ("<Beta>true</Beta>" in xml) == prerelease
    assert f"### {DISPLAY_VERSION} (" in xml.split("<Changes>", 1)[1]
    headings = [x for x in (ROOT / "CHANGELOG.md").read_text().splitlines() if x.startswith("## ")]
    assert headings[0].startswith(f"## {DISPLAY_VERSION} - ")
