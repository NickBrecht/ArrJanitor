"""GET /candidates sort + filters and the torrent values on CandidateOut (scripted engine)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor.contracts import models as c

from .conftest import Harness
from .fakes import torrent

H = {n: f"{n:02x}" * 20 for n in range(1, 5)}


@pytest.fixture
def world(h: Harness) -> Harness:
    _, cid = h.add_sources()
    h.world.torrents[cid] = [
        torrent(H[1], client_id=cid, name="bravo", size=300, seeding_time=timedelta(hours=5), ratio=0.5),
        torrent(H[2], client_id=cid, name="Alpha", size=100),
        torrent(H[3], client_id=cid, name="charlie", size=200),
        torrent(H[4], client_id=cid, name="delta-not-superseded", size=999),
    ]
    h.engine.decisions = {H[1]: c.DecisionStatus.WAITING, H[2]: c.DecisionStatus.ELIGIBLE, H[3]: c.DecisionStatus.KEEP}
    assert h.scan()["status"] == "succeeded"
    return h


def names(h: Harness, **params) -> list[str]:  # noqa: ANN003
    r = h.client.get("/api/v1/candidates", params=params)
    assert r.status_code == 200, r.text
    return [x["name"] for x in r.json()["items"]]


def test_sorting(world: Harness) -> None:
    assert names(world, sort="size_bytes") == ["Alpha", "charlie", "bravo"]
    assert names(world, sort="size_bytes", order="desc") == ["bravo", "charlie", "Alpha"]
    assert names(world, sort="name") == ["Alpha", "bravo", "charlie"]  # case-insensitive
    assert names(world, sort="name", order="desc", page_size=2) == ["charlie", "bravo"]
    assert names(world, sort="name", order="desc", page_size=2, page=2) == ["Alpha"]
    assert len(names(world, sort="eligible_at")) == 3  # all null: still listed
    assert world.client.get("/api/v1/candidates", params={"sort": "hash"}).status_code == 422


def test_filters(world: Harness) -> None:
    rule_id = world.candidates()[0]["rule_id"]
    assert len(names(world, rule_id=rule_id)) == 3
    assert names(world, rule_id=rule_id + 100) == []
    assert len(names(world, tracker_host="Tracker.Example.org.")) == 3
    assert names(world, tracker_host="other.example") == []
    assert names(world, q="ALP") == ["Alpha"]
    assert names(world, q=H[3][:6]) == ["charlie"]  # hash prefix
    assert names(world, q="%") == []  # LIKE wildcards are literal
    assert names(world, q="03030") == []  # 5 hex chars: too short for a hash prefix


def test_candidate_carries_torrent_values(world: Harness) -> None:
    cand = next(x for x in world.candidates() if x["name"] == "bravo")
    assert cand["seeding_time_s"] == 5 * 3600 and cand["ratio"] == 0.5 and cand["completed_at"]
    detail = world.client.get(f"/api/v1/candidates/{cand['id']}").json()
    assert detail["seeding_time_s"] == 5 * 3600
    # torrent leaves the client: values become null (the candidate is kept as gone/history)
    del world.world.clients[cand["client_id"]].torrents[H[1]]
    world.scan()
    gone = world.client.get(f"/api/v1/candidates/{cand['id']}").json()
    assert gone["seeding_time_s"] is None and gone["ratio"] is None


def test_torrent_hash_filter(world: Harness) -> None:
    r = world.client.get("/api/v1/torrents", params={"hash": H[4].upper()}).json()
    assert r["total"] == 1 and r["items"][0]["name"] == "delta-not-superseded"
    assert world.client.get("/api/v1/torrents", params={"hash": "00" * 20}).json()["total"] == 0
