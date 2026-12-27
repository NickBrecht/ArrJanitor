"""Plex client against the Plex mock (and an in-process transport for edge cases / scale)."""

from __future__ import annotations

import httpx
import pytest

from arrjanitor.contracts.errors import AuthenticationError, ProtocolError, ServiceUnreachableError
from arrjanitor.contracts.media_server import MediaServerClient
from arrjanitor.contracts.models import MediaServerConfig, MediaServerKind, MediaType
from arrjanitor.integrations import factory
from arrjanitor.integrations.media import PlexClient
from arrjanitor_mocks import MockWorld, scenario_path, start_mocks

from .conftest import FAST, no_sleep


def plex_world(n_movies: int = 3) -> MockWorld:
    w = MockWorld()
    w.add_plex()
    for i in range(n_movies):
        w.plex_add_movie(f"Movie {i:03d}", 2000 + i % 20, (f"/data/movies/Movie {i:03d}/movie.{i}.mkv", 1000 + i))
    w.plex_add_movie(
        "Two Versions", 2021, [("/data/movies/Two/two.1080p.mkv", 5), ("/data/movies/Two/two.2160p.mkv", 9)]
    )
    w.plex_add_episode("Harbor Lights", 1, 2, ("/data/tv/Harbor Lights/Season 1/hl.s01e02.mkv", 77), title="Fog")
    w.plex_add_episode("Harbor Lights", 1, 1, "/data/tv/Harbor Lights/Season 1/hl.s01e01.mkv")
    return w


def make_plex(m, *, page_size: int = 1000, **over) -> PlexClient:  # noqa: ANN001
    kw = {
        "id": 3,
        "name": "plex",
        "kind": MediaServerKind.PLEX,
        "url": m.url("plex"),
        "token": m.credentials("plex")["token"],
        "timeout_s": 2.0,
    }
    kw.update(over)
    return PlexClient(MediaServerConfig(**kw), retry=FAST, sleep=no_sleep, page_size=page_size)


@pytest.fixture
def plex():  # noqa: ANN201
    with start_mocks(plex_world(), kinds=("plex",)) as m:
        yield m


def test_connection(plex) -> None:
    c = make_plex(plex)
    assert isinstance(c, MediaServerClient)
    r = c.test_connection()
    assert r.ok and r.version == "1.43.5.11079-b3b13e506"
    assert r.message == "Plex 1.43.5.11079-b3b13e506, 2 movie/show libraries"
    paths = [x["path"] for x in plex.requests("plex")]
    assert "/library/sections" in paths  # the token is exercised, not only /identity


def test_wrong_token(plex) -> None:
    c = make_plex(plex, token="WRONG-TOKEN-xyz")
    r = c.test_connection()
    assert not r.ok and "401" in r.message and "WRONG-TOKEN-xyz" not in r.message
    with pytest.raises(AuthenticationError) as e:
        c.list_files()
    assert "WRONG-TOKEN-xyz" not in str(e.value)


def test_missing_token(plex) -> None:
    with pytest.raises(ProtocolError):
        make_plex(plex, token="").list_files()


def test_list_files(plex) -> None:
    files = make_plex(plex).list_files()
    assert len(files) == 7  # 3 movies + 2 versions + 2 episodes; the Music library is skipped
    by_path = {f.path: f for f in files}
    two = [f for f in files if f.item_title == "Two Versions (2021)"]
    assert {f.size_bytes for f in two} == {5, 9} and len({f.item_key for f in two}) == 1
    ep = by_path["/data/tv/Harbor Lights/Season 1/hl.s01e02.mkv"]
    assert ep.item_title == "Harbor Lights - S01E02 - Fog" and ep.library == "TV Shows"
    assert ep.media_type is MediaType.EPISODE and ep.size_bytes == 77
    mv = by_path["/data/movies/Movie 001/movie.1.mkv"]
    assert mv.item_title == "Movie 001 (2001)" and mv.media_type is MediaType.MOVIE and mv.library == "Movies"
    reqs = [r for r in plex.requests("plex") if r["path"].endswith("/all")]
    assert {r["query"]["type"] for r in reqs} == {"1", "4"}
    assert all(r["token_header"] and not r["token_in_query"] and "json" in r["accept"] for r in plex.requests("plex"))


def test_paging_many_pages() -> None:
    with start_mocks(plex_world(n_movies=53), kinds=("plex",)) as m:
        files = make_plex(m, page_size=10).list_files()
        movie_pages = [r for r in m.requests("plex") if r["path"] == "/library/sections/1/all"]
    assert len([f for f in files if f.media_type is MediaType.MOVIE]) == 55
    assert len(movie_pages) == 6  # 54 items / 10 per page


def test_fault_on_one_page_fails_whole_listing() -> None:
    with start_mocks(plex_world(n_movies=30), kinds=("plex",)) as m:
        m.set_fault("plex", "http500", ["/library/sections/1/all"], after=1)
        with pytest.raises(ProtocolError):
            make_plex(m, page_size=10).list_files()


@pytest.mark.parametrize(
    ("mode", "exc"), [("timeout", ServiceUnreachableError), ("bad_json", ProtocolError), ("auth", AuthenticationError)]
)
def test_faults(plex, mode: str, exc: type[Exception]) -> None:
    plex.set_fault("plex", mode, ["/library/sections"], delay_s=1.0)
    with pytest.raises(exc):
        make_plex(plex, timeout_s=0.2).list_files()


def test_mock_rejects_token_in_query_and_answers_xml_without_accept(plex) -> None:
    url = plex.url("plex") + "/library/sections"
    token = plex.credentials("plex")["token"]
    r = httpx.get(url, params={"X-Plex-Token": token}, headers={"Accept": "application/json"}, trust_env=False)
    assert r.status_code == 401
    r = httpx.get(url, headers={"X-Plex-Token": token}, trust_env=False)
    assert r.status_code == 200 and r.text.startswith("<?xml")


def test_scenarios_d17_d18() -> None:
    for name, n in (("d17_plex_still_lists_old", 2), ("d18_plex_only_new", 1)):
        w = MockWorld.from_file(scenario_path(name))
        with start_mocks(w, kinds=("plex",)) as m:
            files = make_plex(m).list_files()
        assert len(files) == n and all(f.path.startswith("/data/movies/") for f in files)


def test_factory() -> None:
    cfg = MediaServerConfig(1, "p", MediaServerKind.PLEX, "http://127.0.0.1:1", "t")
    c = factory.make_media_server_client(cfg)
    assert isinstance(c, PlexClient)
    c.close()
    bad = MediaServerConfig(1, "p", "jellyfin", "http://127.0.0.1:1", "t")  # type: ignore[arg-type]
    with pytest.raises(ProtocolError):
        factory.make_media_server_client(bad)


# ------------------------------------------------------------------------------------ transport cases
def _client(handler, page_size: int = 1000) -> PlexClient:  # noqa: ANN001
    cfg = MediaServerConfig(1, "p", MediaServerKind.PLEX, "http://127.0.0.1:1", "tok")
    return PlexClient(cfg, transport=httpx.MockTransport(handler), retry=FAST, sleep=no_sleep, page_size=page_size)


SECTIONS = {"MediaContainer": {"size": 1, "Directory": [{"key": "1", "type": "movie", "title": "Movies"}]}}


def _movie(i: int) -> dict:
    return {
        "ratingKey": str(i),
        "type": "movie",
        "title": f"M{i}",
        "year": 2000,
        "Media": [{"Part": [{"file": f"/m/{i}.mkv", "size": i}]}],
    }


def _paged(total_fn, dup: bool = False):  # noqa: ANN001, ANN202
    def handler(request: httpx.Request) -> httpx.Response:
        assert "x-plex-token" not in str(request.url).lower()
        if request.url.path == "/library/sections":
            return httpx.Response(200, json=SECTIONS)
        start = int(request.headers["X-Plex-Container-Start"])
        size = int(request.headers["X-Plex-Container-Size"])
        total = total_fn(start)
        ids = list(range(start, min(total, start + size)))
        if dup and start > 0:
            ids[0] = start - 1
        return httpx.Response(
            200,
            json={
                "MediaContainer": {
                    "size": len(ids),
                    "totalSize": total,
                    "offset": start,
                    "Metadata": [_movie(i) for i in ids],
                }
            },
        )

    return handler


def test_library_changing_while_paging_fails() -> None:
    with pytest.raises(ProtocolError, match="changed"):
        _client(_paged(lambda start: 25 if start == 0 else 24), page_size=10).list_files()
    with pytest.raises(ProtocolError, match="changed"):
        _client(_paged(lambda start: 25, dup=True), page_size=10).list_files()


def test_empty_library_and_missing_metadata_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/library/sections":
            return httpx.Response(200, json=SECTIONS)
        return httpx.Response(200, json={"MediaContainer": {"size": 0, "totalSize": 0, "offset": 0}})

    assert _client(handler).list_files() == []


def test_not_plex_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"hello": "world"})

    r = _client(handler).test_connection()
    assert not r.ok and "MediaContainer" in r.message


def test_redirect_not_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://evil.example/steal"})

    r = _client(handler).test_connection()
    assert not r.ok and "redirect" in r.message and "evil" not in r.message


def test_fifty_thousand_items() -> None:
    import time

    calls = []
    n = 50_000

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return _paged(lambda start: n)(request)

    t0 = time.monotonic()
    files = _client(handler).list_files()
    assert len(files) == n and calls.count("/library/sections/1/all") == 50
    assert time.monotonic() - t0 < 30
