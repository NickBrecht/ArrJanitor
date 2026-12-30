"""The 2.1 contract before and after its implementation: what is refused, fakes, stable log fields."""

from __future__ import annotations

import dataclasses

from arrjanitor.api.schemas import SETTINGS_DEFAULTS
from arrjanitor.contracts.events import PRIVATE_FIELDS, PUBLIC_FIELDS, LogProtocol, LogSink, LogTargetConfig
from arrjanitor.contracts.models import CrossSeedPolicy, Policy, Rule, RuleAction, SeedRequirement, rare_limit
from arrjanitor.contracts.prowlarr import ProwlarrClient, ProwlarrConfig
from arrjanitor.contracts.testing import FakeLogSink, FakeProwlarrClient


def test_everything_new_is_off() -> None:
    assert SETTINGS_DEFAULTS["protect_rare"] is False and SETTINGS_DEFAULTS["unregistered_auto"] == "off"
    assert SETTINGS_DEFAULTS["rare_max_seeders"] == 3


def test_fakes() -> None:
    p = FakeProwlarrClient(ProwlarrConfig("http://127.0.0.1:1", "top-secret"))
    assert isinstance(p, ProwlarrClient) and "top-secret" not in repr(p.config)
    assert p.search(1, "x").results == () and p.searches == [(1, "x")]
    sink: LogSink = FakeLogSink(LogTargetConfig(LogProtocol.GELF_UDP, "127.0.0.1", 1))
    assert sink.status().dropped == 0


def test_a_field_is_private_or_public() -> None:
    assert not PRIVATE_FIELDS & PUBLIC_FIELDS
    assert "id" not in PUBLIC_FIELDS | PRIVATE_FIELDS  # GELF reserves it


def test_rare_limit() -> None:
    from datetime import timedelta

    rule = Rule(1, "r", True, 1, (), None, None, SeedRequirement.ALL, timedelta(0), RuleAction.PAUSE)
    off = Policy((rule,), (), CrossSeedPolicy.SKIP)
    on = dataclasses.replace(off, rare_max_seeders=3)
    own, never = (dataclasses.replace(rule, rare_max_seeders=n) for n in (5, 0))
    assert [rare_limit(r, p) for p in (off, on) for r in (rule, own, never)] == [None, 5, None, 3, 5, None]


def test_filters_and_what_is_not_built_yet_is_refused(h) -> None:  # noqa: ANN001
    """A protection that does not protect yet is never accepted. Goes away piece by piece with the implementation."""
    assert h.candidates(rare="true") == [] == h.candidates(would_remove="true")
    assert h.client.get("/api/v1/prowlarr").json() is None
    assert h.patch("/api/v1/settings", {"protect_rare": True}).status_code == 501
    assert h.patch("/api/v1/settings", {"unregistered_auto": "show_only"}).status_code == 501
    assert h.patch("/api/v1/settings", {"unregistered_auto": "on"}).status_code == 422
    rule = h.client.get("/api/v1/rules").json()[0]
    assert h.patch(f"/api/v1/rules/{rule['id']}", {"rare_max_seeders": 3}).status_code == 501
    assert h.patch(f"/api/v1/rules/{rule['id']}", {"grace_hours": 5}).status_code == 200


def test_looks_cut_off() -> None:
    from arrjanitor.contracts.prowlarr import looks_cut_off

    assert [n for n in range(1, 300) if looks_cut_off(n, None)] == [25, 50, 75, *range(100, 300)]
    assert looks_cut_off(37, 37) and not looks_cut_off(37, 36) and not looks_cut_off(37, 40)
    assert not looks_cut_off(2, 2)  # says nothing about a page
