from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from arrjanitor.app import create_app
from arrjanitor.config import EnvConfig

from .fakes import FakeWorld, ScriptedEngine

ADMIN = {"username": "admin", "password": "correct horse 1"}


def setup_admin(client: TestClient) -> dict:
    """First-run setup with the one-time token the app generated; returns SessionOut JSON."""
    r = client.post("/api/v1/auth/setup", json={**ADMIN, "setup_token": client.app.state.setup_token})
    assert r.status_code == 201, r.text
    return r.json()


@dataclass
class Harness:
    client: TestClient
    world: FakeWorld
    engine: ScriptedEngine
    csrf: dict

    def post(self, url: str, json: dict | None = None):  # noqa: ANN201
        return self.client.post(url, json=json, headers=self.csrf)

    def patch(self, url: str, json: dict):  # noqa: ANN201
        return self.client.patch(url, json=json, headers=self.csrf)

    def delete(self, url: str):  # noqa: ANN201
        return self.client.delete(url, headers=self.csrf)

    def scan(self, dry_run: bool = False) -> dict:
        r = self.post("/api/v1/runs", {"dry_run": dry_run})
        assert r.status_code == 202, r.text
        self.client.app.state.runs.wait()
        return self.client.get(f"/api/v1/runs/{r.json()['id']}").json()

    def wait(self) -> None:
        self.client.app.state.runs.wait()

    def set_mode(self, mode: str) -> None:
        assert self.patch("/api/v1/settings", {"mode": mode}).status_code == 200

    def candidates(self, **params) -> list[dict]:  # noqa: ANN003
        return self.client.get("/api/v1/candidates", params=params).json()["items"]

    def add_sources(self) -> tuple[int, int]:
        i = self.post(
            "/api/v1/instances",
            {"name": "tv", "kind": "sonarr", "url": "http://127.0.0.1:18989", "api_key": "sonarr-secret-key"},
        )
        d = self.post(
            "/api/v1/download-clients",
            {"name": "deluge", "kind": "deluge", "url": "http://127.0.0.1:18112", "password": "deluge-secret-pw"},
        )
        assert i.status_code == 201 and d.status_code == 201, (i.text, d.text)
        return i.json()["id"], d.json()["id"]


@pytest.fixture
def h(env: EnvConfig) -> Iterator[Harness]:
    world, engine = FakeWorld(), ScriptedEngine()
    app = create_app(env, integrations=world.integrations(), engine_impl=engine)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        session = setup_admin(c)
        yield Harness(c, world, engine, {"X-CSRF-Token": session["csrf_token"]})
