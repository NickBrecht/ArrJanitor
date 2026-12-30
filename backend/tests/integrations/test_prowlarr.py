"""Prowlarr client: an answer is OK only when the indexer was really asked and really answered; no secret leaves it."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from arrjanitor import engine
from arrjanitor.contracts.engine import LISTING_CHECK
from arrjanitor.contracts.errors import AuthenticationError
from arrjanitor.contracts.prowlarr import ProwlarrClient as Contract
from arrjanitor.contracts.prowlarr import ProwlarrConfig, SearchStatus, looks_cut_off
from arrjanitor.integrations.factory import make_prowlarr_client
from arrjanitor.integrations.prowlarr import ProwlarrClient, clean_hash
from arrjanitor_mocks import MockWorld, scenario_path, start_mocks
from arrjanitor_mocks.prowlarr_app import PLANTED
from arrjanitor_mocks.world import ProwlarrRelease

from .conftest import FAST, make_client, no_sleep

S = SearchStatus


def client(m: Any, *, sleep: Any = no_sleep, clock: Any = None, **over: Any) -> ProwlarrClient:
    kw: dict[str, Any] = {"url": m.url("prowlarr"), "api_key": m.credentials("prowlarr")["api_key"], "timeout_s": 2.0}
    extra = {} if clock is None else {"clock": clock}
    return ProwlarrClient(ProwlarrConfig(**{**kw, **over}), retry=FAST, sleep=sleep, **extra)


def world(n: int = 4, **kw: Any) -> MockWorld:
    w = MockWorld()
    i = w.add_prowlarr().add_indexer("Site", **kw)
    for k in range(n):
        i.releases.append(ProwlarrRelease(title=f"Some.Show.S01E{k:03d}-X", size=k + 1, info_hash=f"{k:040x}"))
    return w


def ask(w: MockWorld, query: str = "Some Show", **kw: Any) -> Any:
    with start_mocks(w, kinds=("prowlarr",)) as m:
        return client(m).search(1, query, **kw)


# ------------------------------------------------------------------------------------------- search
def test_ok() -> None:
    a = ask(world())
    assert a.status is S.OK and a.complete and len(a.results) == 4 and a.error is None
    r = a.results[1]
    assert (r.title, r.size_bytes, r.info_hash, r.seeders) == ("Some.Show.S01E001-X", 2, f"{1:040x}", 5)
    assert all(r.info_hash is None for r in ask(world(gives_hashes=False)).results)


def test_an_empty_answer_can_be_ok() -> None:
    a = ask(world(), "Another Title")
    assert a.status is S.OK and a.complete and a.results == ()


@pytest.mark.parametrize("failure", ["http_error", "unreadable", "silent"])
def test_a_failed_search_that_looks_empty_is_not_ok(failure: str) -> None:
    w = world()
    w.add_prowlarr().indexer("Site").failure = failure  # type: ignore[assignment]
    a = ask(w)
    assert a.status is S.INDEXER_DOWN and a.results == () and a.error


def test_prowlarrs_own_query_limit() -> None:
    with start_mocks(world(query_limit=1), kinds=("prowlarr",)) as m:
        c = client(m)
        assert c.search(1, "Some Show").status is S.OK
        assert c.search(1, "Some Show").status is S.LIMIT


@pytest.mark.parametrize("kw", [{"enabled": False}, {"blocked": True}])
def test_switched_off(kw: dict[str, Any]) -> None:
    assert ask(world(**kw)).status is S.INDEXER_DOWN


def test_every_result_is_given_also_beyond_the_limit() -> None:
    a = ask(world(194))
    assert a.status is S.OK and len(a.results) == 194 and looks_cut_off(len(a.results), None)


def test_a_full_page_that_prowlarr_filtered_is_not_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    """100 delivered, one dropped by Prowlarr: 99 results do not look like a full page any more."""
    from arrjanitor_mocks import prowlarr_app

    real = prowlarr_app.search
    monkeypatch.setattr(prowlarr_app, "search", lambda *a: real(*a)[1:])
    assert not ask(world(100)).complete
    assert ask(world(37)).complete


def test_freeleech_only_is_never_complete() -> None:
    w = world(only_freeleech=True)
    for r in w.add_prowlarr().indexer("Site").releases:
        r.freeleech = True
    a = ask(w)
    assert a.status is S.OK and len(a.results) == 4 and not a.complete


def test_prowlarr_away_does_not_raise_and_a_search_is_sent_once() -> None:
    with start_mocks(world(), kinds=("prowlarr",)) as m:
        m.set_fault("prowlarr", "http500", ["/api/v1/search"])
        assert client(m).search(1, "Some Show").status is S.FAILED
        assert len([r for r in m.requests("prowlarr") if r["path"] == "/api/v1/search"]) == 1
        m.set_fault("prowlarr", "bad_json", ["/api/v1/history"])
        assert client(m).search(1, "Some Show").status is S.FAILED
        assert client(m, url="http://127.0.0.1:1").search(1, "x").status is S.FAILED
        assert client(m).search(1, "  ").status is S.FAILED


def test_searches_on_one_indexer_are_spaced() -> None:
    w, waits = world(), []
    w.add_prowlarr().add_indexer("Other")
    with start_mocks(w, kinds=("prowlarr",)) as m:
        c = client(m, sleep=waits.append, clock=lambda: 0.0)
        for i in (1, 2, 1):
            c.search(i, "Some Show")
    assert waits == [5.0]


# ------------------------------------------------------------------------------- indexers, connection
def test_indexers() -> None:
    w = world(base_url="https://WWW.Site-A.example/path/")
    w.add_prowlarr().add_indexer("Off", enabled=False)
    w.add_prowlarr().add_indexer("Blocked", blocked=True)
    with start_mocks(w, kinds=("prowlarr",)) as m:
        c = make_prowlarr_client(client(m).config)
        assert isinstance(c, Contract)
        a, off, blocked = c.indexers()
    assert (a.id, a.name, a.enabled, a.torrents, a.healthy, a.problem) == (1, "Site", True, True, True, None)
    assert a.hosts == ("www.site-a.example",) and not off.enabled
    assert not blocked.healthy and "switched it off" in str(blocked.problem)


def test_connection_messages() -> None:
    with start_mocks(world(), kinds=("prowlarr", "sonarr")) as m:
        ok = client(m).test_connection()
        assert ok.ok and "3.2.0.5840: 1 torrent indexer" in ok.message and ok.version == "3.2.0.5840"
        assert "API key rejected" in client(m, api_key="wrong-key-value").test_connection().message
        assert "9696" in client(m, url="http://127.0.0.1:1").test_connection().message
        other = client(m, url=m.url("sonarr"), api_key=m.credentials("sonarr")["api_key"]).test_connection()
        assert not other.ok
        assert "API key is not set" in client(m, api_key="").test_connection().message
        with pytest.raises(AuthenticationError):
            client(m, api_key="wrong-key-value").indexers()


def test_url_base() -> None:
    with start_mocks(world(), kinds=("prowlarr",), url_bases={"prowlarr": "/prowlarr"}) as m:
        assert client(m).test_connection().ok
        assert "URL base" in client(m, url=m.url("prowlarr").removesuffix("/prowlarr")).test_connection().message


def test_no_secret_leaves_the_client(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG), start_mocks(world(), kinds=("prowlarr",)) as m:
        c = client(m)
        seen = repr(c.config) + repr(c.indexers()) + repr(c.search(1, "Some Show")) + repr(c.test_connection())
        for mode in ("http500", "bad_json", "auth"):
            m.set_fault("prowlarr", mode)
            seen += repr(c.search(1, "Some Show"))
        key = m.credentials("prowlarr")["api_key"]
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("arrjanitor"))
    for secret in (key, *PLANTED):
        assert secret not in seen and secret not in ours
    assert "Some" not in ours  # what is searched for is private, too


def test_hash_forms() -> None:
    assert clean_hash("AB" * 20) == "ab" * 20 and clean_hash("cd" * 32) == "cd" * 32
    assert clean_hash("A" * 32) == "00" * 20 and clean_hash("") is None and clean_hash("xyz") is None


def test_scenario_answers() -> None:
    w = MockWorld.from_file(scenario_path("prowlarr_second_opinion"))
    with start_mocks(w, kinds=("prowlarr",)) as m:
        c = client(m)
        ids = {i.name: i.id for i in c.indexers()}

        def hashes(site: str, query: str) -> set[str | None]:
            return {r.info_hash for r in c.search(ids[site], query).results}

        assert w.roles["still_listed"] in hashes("SiteA", "Wronged Movie 2019")
        assert w.roles["SiteA_alive_1"] in hashes("SiteA", "Living Show SiteA")
        gone = hashes("SiteA", "Deleted Show SiteA S02")
        assert len(gone) == 3 and w.roles["SiteA_deleted"] not in gone
        missed = hashes("SiteA", "Missed Movie 2019")
        assert len(missed) == 1 and w.roles["missed_by_the_search"] not in missed
        assert hashes("SiteB", "Deleted Show SiteB S02") == {None}
        assert len(c.search(ids["SiteC"], "Deleted Show SiteC").results) == 25
        assert len(c.search(ids["SiteC"], "Deleted Show SiteC S02").results) == 3


@pytest.mark.skipif(LISTING_CHECK not in engine.CAPABILITIES, reason="this engine cannot judge searches")
def test_scenario_through_the_engine() -> None:
    """Mock -> client -> engine, as the runner does it."""
    from arrjanitor.contracts.prowlarr import ListingVerdict as V

    w = MockWorld.from_file(scenario_path("prowlarr_second_opinion"))
    expected = {
        "SiteA_alive_1": V.LISTED,
        "SiteA_deleted": V.ABSENT,
        "still_listed": V.LISTED,
        "missed_by_the_search": V.ABSENT,  # wrong, and known to happen: absence is never proof
        "SiteB_alive_1": V.MAYBE_LISTED,
        "SiteB_deleted": V.ABSENT,  # no hashes, but nothing of its size or name either
        "SiteC_deleted": V.ABSENT,
    }
    with start_mocks(w, kinds=("deluge", "prowlarr")) as m:
        torrents = {t.hash: t for t in make_client(m, "deluge").list_torrents()}
        c = client(m)
        ids = {i.name: i.id for i in c.indexers()}
        got = {}
        for role in expected:
            target = engine.search_target(torrents[w.roles[role]])
            assert target is not None
            a = c.search(ids[role[:5] if role.startswith("Site") else "SiteA"], target.query)
            got[role] = engine.judge_search(target, a, True).verdict
    assert got == expected


@pytest.mark.skipif(LISTING_CHECK not in engine.CAPABILITIES, reason="this engine cannot judge searches")
def test_a_site_that_matches_whole_words_fails_the_control() -> None:
    """There "Title S01" does not find S01E01: a living torrent is not found, so nothing is ever called absent."""
    from arrjanitor.contracts.prowlarr import ListingVerdict as V

    w = MockWorld.from_file(scenario_path("prowlarr_second_opinion"))
    w.add_prowlarr().indexer("SiteA").whole_words = True
    with start_mocks(w, kinds=("deluge", "prowlarr")) as m:
        alive = next(t for t in make_client(m, "deluge").list_torrents() if t.hash == w.roles["SiteA_alive_1"])
        target = engine.search_target(alive)
        assert target is not None
        assert engine.judge_search(target, client(m).search(1, target.query), True).verdict is V.NO_ANSWER


def test_a_shorter_timeout_for_one_search() -> None:
    w = world()
    with start_mocks(w, kinds=("prowlarr",)) as m:
        c = client(m, timeout_s=20.0)
        seen = []
        real = c._http.client.send
        c._http.client.send = lambda r, **kw: (seen.append(r.extensions["timeout"]["read"]), real(r, **kw))[1]  # type: ignore[method-assign]
        c.search(1, "Some Show", timeout_s=7.0)
        assert set(seen) == {7.0}
        seen.clear()
        c.search(1, "Some Show", timeout_s=500.0)
        assert set(seen) == {20.0}
        c.indexers()
        assert set(seen) == {20.0} and c._http.client.timeout.read == 20.0
