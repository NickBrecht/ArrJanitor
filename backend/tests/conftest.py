"""Shared fixtures. Layer-specific fixtures go in tests/<layer>/conftest.py."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig


@pytest.fixture(autouse=True)
def _no_settle_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """SPEC 4.6 L4 and 7 step 6 wait seconds between lists; tests that check the waiting set the values themselves."""
    from arrjanitor.services import client_lists

    monkeypatch.setattr(client_lists, "SETTLE_S", 0.0)
    monkeypatch.setattr(client_lists, "SETTLE_MISSING_S", 0.0)
    monkeypatch.setattr(client_lists, "CONFIRM_PAUSE_S", 0.0)


@pytest.fixture
def env(tmp_path: Path) -> EnvConfig:
    return EnvConfig(config_dir=tmp_path / "config", host="127.0.0.1", port=0, scheduler=False)


@pytest.fixture
def client(env: EnvConfig) -> Iterator[TestClient]:
    with TestClient(create_app(env), base_url="http://127.0.0.1") as c:
        yield c


ADMIN = {"username": "admin", "password": "correct horse 1"}


def setup_admin(client: TestClient) -> dict:
    """First-run setup with the one-time token the app generated; returns SessionOut JSON."""
    token = client.app.state.setup_token
    r = client.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": token})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def admin(client: TestClient) -> dict:
    """Completes first-run setup; the client now holds the session cookie. Returns SessionOut JSON."""
    return setup_admin(client)
