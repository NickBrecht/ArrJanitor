"""SPEC 6.9 in runner and API, with the real engine."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor import engine
from arrjanitor.contracts.engine import RARE_CHECK

from .conftest import Harness
from .movies import Movies, old
from .test_advance import movies
from .test_force import confirm, preview
from .test_real_engine import rh  # noqa: F401 - fixture

pytestmark = pytest.mark.skipif(RARE_CHECK not in engine.CAPABILITIES, reason="the engine does not have it yet")


def rare(h: Harness, seeders: int | None = 3, count: int = 1, mode: str = "auto", **kw) -> Movies:  # noqa: ANN003
    m = movies(h, count, mode="manual", **kw)
    for n in range(count):
        m.change(old(n), seeders=seeders)
    assert h.patch("/api/v1/settings", {"protect_rare": True}).status_code == 200
    h.scan()
    h.set_mode(mode)
    return m


@pytest.mark.parametrize(("seeders", "asks"), [(None, True), (0, True), (3, True), (4, False), (40, False)])
def test_automatic_mode_asks_for_rare_ones(rh: Harness, seeders: int | None, asks: bool) -> None:  # noqa: F811
    m = rare(rh, seeders, seeded=20)
    rh.scan()
    x = m.cand(old(0))
    assert (x["rare"], x["seeders"]) == (asks, seeders)
    assert (x["status"] == "pending_approval") is asks and (m.calls == []) is asks
    if asks:
        assert x["summary"].endswith("including you.") or "seeders is unknown" in x["summary"]
        dash = rh.client.get("/api/v1/dashboard").json()
        assert (dash["rare"], dash["rare_pending"]) == (1, 1) and len(rh.candidates(rare="true")) == 1
        m.verb(old(0), "approve")
        assert m.calls == [("remove", old(0), True)]


def test_a_rule_with_its_own_limit_while_the_switch_is_off(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1, seeded=20)
    m.change(old(0), seeders=8)
    rule = rh.client.get("/api/v1/rules").json()[0]
    r = rh.patch(f"/api/v1/rules/{rule['id']}", {"rare_max_seeders": 10})
    assert r.status_code == 200 and r.json()["rare_max_seeders"] == 10
    rh.scan()
    assert m.cand(old(0))["rare"] is True
    rh.patch("/api/v1/settings", {"protect_rare": True, "rare_max_seeders": 50})
    assert rh.patch(f"/api/v1/rules/{rule['id']}", {"rare_max_seeders": 0}).status_code == 200
    rh.scan()
    assert m.cand(old(0))["rare"] is False
    assert rh.patch(f"/api/v1/rules/{rule['id']}", {"rare_max_seeders": None}).json()["rare_max_seeders"] is None
    rh.scan()
    assert m.cand(old(0))["rare"] is True


def test_rare_only_at_the_removal(rh: Harness, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The scan sees 9 seeders, the list right before the removal 2: the owner was not shown that."""
    m = rare(rh, 9, mode="manual", seeded=20)
    real, count = type(m.client).list_torrents, []

    def listing(self):  # noqa: ANN001, ANN202
        count.append(1)
        if len(count) == 2:
            m.change(old(0), seeders=2)
        return real(self)

    monkeypatch.setattr(type(m.client), "list_torrents", listing)
    m.verb(old(0), "approve")
    x = m.cand(old(0))
    assert m.calls == [] and x["status"] == "pending_approval" and x["approval_revoked"]["cause"] == "became_rare"
    assert "few seeders now" in x["approval_revoked"]["message"]
    m.verb(old(0), "approve")  # now it was shown
    assert m.calls == [("remove", old(0), True)]


@pytest.mark.parametrize("shown", [True, False])
def test_approved_in_advance(rh: Harness, shown: bool) -> None:  # noqa: F811
    m = rare(rh, 2 if shown else 9, mode="manual")
    a = m.approve(old(0))["candidate"]["advance_approval"]
    assert a["rare"] is shown
    m.change(old(0), seeders=1)
    m.later(10)
    m.tick()
    assert (m.calls != []) is shown
    if not shown:
        assert m.audit("approval_withdrawn")[0]["details"]["cause"] == "became_rare"


def test_forced(rh: Harness) -> None:  # noqa: F811
    m = rare(rh, 9, mode="manual")
    p = preview(m, old(0))
    assert p["items"][0]["seeders"] == 9 and not p["items"][0]["rare"]
    m.change(old(0), seeders=None)
    out = confirm(m, p["token"])
    assert out["status"] == "refused" and "few seeders" in out["message"] and m.calls == []
    again = out["preview"]
    assert again["items"][0]["rare"] and any("few seeders" in w for w in again["warnings"])
    assert confirm(m, again["token"])["status"] == "done"


def test_off_changes_nothing(rh: Harness) -> None:  # noqa: F811
    m = movies(rh, 1, mode="auto", seeded=20)
    m.later(0.1)
    rh.scan()
    assert m.calls == [("remove", old(0), True)]


def test_torrents_show_the_number(rh: Harness) -> None:  # noqa: F811
    m = movies(rh)
    m.change(old(0), seeders=12, seeding_time=timedelta(days=1))
    rh.scan()
    t = rh.client.get("/api/v1/torrents", params={"hash": old(0)}).json()["items"][0]
    assert t["seeders"] == 12
