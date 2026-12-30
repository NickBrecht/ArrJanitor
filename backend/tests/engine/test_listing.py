"""SPEC 5.9 P3, P4: what is searched for on a tracker's site and what an answer means. All names are invented."""

from __future__ import annotations

import dataclasses
import inspect

import pytest

from arrjanitor import engine
from arrjanitor.contracts.engine import LISTING_CHECK, EngineProtocol
from arrjanitor.contracts.prowlarr import (
    ListingCause,
    ListingVerdict,
    SearchAnswer,
    SearchResult,
    SearchStatus,
    SearchTarget,
)
from arrjanitor.engine import judge_search, search_target

from ._world import World

V, C = ListingVerdict, ListingCause
OURS = "a" * 40
NAME = "Harbor.Lights.S02E05.1080p.WEB-DL.H.264-GRP"
SIZE = 3_000_000_000
T = SearchTarget((1, OURS), NAME, SIZE, "harbor lights S02", "harbor lights")


def entry(title: str = "Harbor.Lights.S02E05.720p.HDTV-OTHER", size: int | None = 10**9, digit: str | None = "b"):
    return SearchResult(title, size, None if digit is None else digit * 40)


def answer(*results, complete: bool = True, status: SearchStatus = SearchStatus.OK) -> SearchAnswer:
    return SearchAnswer(status, results, complete)


def judge(*results, control: bool | None = True, target: SearchTarget = T, **kw):
    r = judge_search(target, answer(*results, **kw), control)
    assert (r.cause is not None) is (r.verdict is V.NO_ANSWER)
    return r


def test_capability_and_signatures() -> None:
    assert LISTING_CHECK in engine.CAPABILITIES
    for name in ("search_target", "judge_search"):
        expected = list(inspect.signature(getattr(EngineProtocol, name)).parameters)[1:]
        assert list(inspect.signature(getattr(engine, name)).parameters) == expected


@pytest.mark.parametrize(
    ("name", "query", "title"),
    [
        (NAME, "harbor lights S02", "harbor lights"),
        ("Harbor Lights S02 COMPLETE 1080p BluRay-GRP", "harbor lights S02", "harbor lights"),
        ("Harbor.Lights.S02E05E06.720p.mkv", "harbor lights S02", "harbor lights"),
        ("Harbor.Lights.S02E05-E06.720p", "harbor lights S02", "harbor lights"),
        ("Harbor Lights - Season 3 - 1080p", "harbor lights S03", "harbor lights"),
        ("Harbor.Lights.2x07.dvdrip.avi", "harbor lights S02", "harbor lights"),
        ("Harbor.Lights.S01-S04.1080p", "harbor lights", "harbor lights"),
        ("Harbor.Lights.2024.S01E01.1080p", "harbor lights 2024 S01", "harbor lights"),
        ("Daily.Talk.2026.03.14.1080p.WEB", "daily talk 2026", "daily talk"),
        ("Paper.Lanterns.2019.1080p.BluRay-GRP.mkv", "paper lanterns 2019", "paper lanterns"),
        ("Paper Lanterns (2019) [1080p]", "paper lanterns 2019", "paper lanterns"),
        ("Runner.2049.2017.2160p.UHD", "runner 2049 2017", "runner 2049"),
        ("1917.2019.1080p", "1917 2019", "1917"),
        ("Paper.Lanterns.1080p.WEB-DL", "paper lanterns", "paper lanterns"),
        ("[Group] Shiro no Uta - 05v2 (1080p) [ABCD1234].mkv", "shiro no uta", "shiro no uta"),
        ("Amélie's.Café.&.Bar.2001.720p", "amelies cafe bar 2001", "amelies cafe bar"),
        ("Salt.and.Pepper.2001.720p", "salt and pepper 2001", "salt pepper"),
    ],
)
def test_query(name, query, title) -> None:
    t = World().torrent("ab", name=name, size_bytes=5)
    got = search_target(t)
    assert (got.query, got.title, got.name, got.size_bytes, got.key) == (query, title, name, 5, (1, "ab"))


@pytest.mark.parametrize(
    ("name", "narrow"),
    [
        (NAME, "harbor lights S02E05"),
        ("Harbor.Lights.S02E05E06.720p", "harbor lights S02E05"),
        ("Harbor.Lights.2x07.dvdrip.avi", "harbor lights S02E07"),
        ("Harbor Lights S02 1080p BluRay-GRP", "harbor lights S02 1080p"),
        ("Harbor.Lights.S01-S04.1080p", "harbor lights 1080p"),
        ("Paper.Lanterns.2019.2160p.BluRay", "paper lanterns 2019 2160p"),
        ("Daily.Talk.2026.03.14.720p.WEB", "daily talk 2026 720p"),
        ("Paper.Lanterns.2019.BluRay", None),
        ("Harbor.Lights.S02.WEB", None),
    ],
)
def test_narrow_query(name, narrow) -> None:
    got = search_target(World().torrent("ab", name=name))
    assert got.narrow_query == narrow and got.narrow_query != got.query


def test_the_title_of_the_grab_is_better_than_the_name_in_the_client() -> None:
    t = World().torrent("ab", name="my renamed folder", size_bytes=0)
    assert search_target(t, NAME).query == "harbor lights S02" and search_target(t, NAME).name == "my renamed folder"
    assert search_target(t, "S01E01.mkv").query == "my renamed folder"  # no title in it
    assert search_target(t, "").query == "my renamed folder"


@pytest.mark.parametrize("name", ["", "S01E01.mkv", "1080p.WEB-DL", "...", "x.S01E01"])
def test_no_title(name) -> None:
    assert search_target(World().torrent("ab", name=name)) is None


# ---------------------------------------------------------------------------------- P4, line by line


@pytest.mark.parametrize(
    ("status", "cause"),
    [
        (SearchStatus.LIMIT, C.LIMIT),
        (SearchStatus.INDEXER_DOWN, C.INDEXER_DOWN),
        (SearchStatus.FAILED, C.FAILED),
    ],
)
def test_1_no_usable_answer(status, cause) -> None:
    r = judge(entry(digit="a"), status=status)
    assert (r.verdict, r.cause) == (V.NO_ANSWER, cause)


@pytest.mark.parametrize("control", [True, False, None])
@pytest.mark.parametrize("complete", [True, False])
def test_2_our_hash_is_listed_whatever_else(control, complete) -> None:
    many = [entry(digit="b")] * 99
    r = judge(*many, entry("quite another name", None, "a"), control=control, complete=complete)
    assert r.verdict is V.LISTED and r.by_hash and r.results == 100
    upper = judge(SearchResult("x", None, "A" * 40), control=control, complete=complete)
    assert upper.verdict is V.LISTED


def test_2_v2_hash_is_named_by_its_first_40_digits() -> None:
    assert judge(SearchResult("x", None, "a" * 40 + "c" * 24)).verdict is V.LISTED
    assert judge(entry(), SearchResult("x", None, "a" * 39 + "b")).verdict is V.ABSENT


@pytest.mark.parametrize(
    ("e", "maybe"),
    [
        (entry(NAME, 1, None), True),
        (entry("harbor lights s02e05 1080p web dl h 264 grp.mkv", 1, None), True),
        (entry("Another title 2001", int(SIZE * 1.0049), None), True),
        (entry("Another title 2001", int(SIZE * 0.9951), None), True),
        (entry("Another title 2001", int(SIZE * 1.0051), None), False),
        (entry("Harbor.Lights.S02E05.720p", None, None), True),  # nothing tells it from ours
        (entry("Another title 2001", None, None), False),
        (SearchResult(NAME, SIZE, "n/a"), True),  # that is no hash
        (SearchResult(NAME, SIZE, "abc123"), True),
        (entry(NAME, SIZE, "b"), False),  # another hash is another torrent
    ],
)
def test_3_an_entry_without_a_hash_may_be_ours(e, maybe) -> None:
    for control, complete in ((True, True), (None, False)):
        r = judge(entry(), e, control=control, complete=complete)
        assert (r.verdict is V.MAYBE_LISTED) is maybe
    assert judge(entry(), e).verdict is (V.MAYBE_LISTED if maybe else V.ABSENT)


def test_3_our_own_size_is_unknown() -> None:
    t = dataclasses.replace(T, size_bytes=0)
    assert judge(entry(size=123, digit=None), target=t).verdict is V.MAYBE_LISTED
    assert judge(entry(size=123), target=t).verdict is V.ABSENT


@pytest.mark.parametrize(
    ("n", "complete", "cut"),
    [(3, False, True), (100, True, True), (194, True, True), (50, True, True), (25, True, True), (49, True, False)],
)
def test_4_cut_off(n, complete, cut) -> None:
    r = judge(*[entry()] * n, complete=complete)
    assert (r.verdict, r.cause) == ((V.NO_ANSWER, C.CUT_OFF) if cut else (V.ABSENT, None))


def test_5_nothing_for_this_title() -> None:
    for r in (judge(), judge(entry("Other.Show.S02E05.1080p"), entry("Harbor.Lights.Down.S02E05"))):
        assert (r.verdict, r.cause, r.same_title) == (V.NO_ANSWER, C.EMPTY, 0)


def test_6_and_7_control() -> None:
    assert judge(entry(), control=None).cause is C.NO_CONTROL
    assert judge(entry(), control=False).cause is C.CONTROL_FAILED
    r = judge(entry(), entry("Other.Show.S01E01"), control=True)
    assert (r.verdict, r.results, r.same_title, r.by_hash) == (V.ABSENT, 2, 1, True)
    assert judge(entry(digit=None)).by_hash is False


def test_year_and_and_do_not_split_a_title() -> None:
    assert judge(entry("Harbor Lights (2024) S02 720p")).verdict is V.ABSENT


def test_absent_never_without_a_witness() -> None:
    """Whatever comes back: ABSENT needs a good control, a complete answer and another release of the title with a hash
    or a size of its own; an answer that holds our hash is always LISTED."""
    import itertools

    pool = [entry(), entry(digit=None), entry(NAME, SIZE, None), entry("Other.2001", 5, None), entry("x", None, "a")]
    seen = set()
    for n in range(4):
        for rs in itertools.product(pool, repeat=n):
            for control, complete in itertools.product((True, False, None), (True, False)):
                r = judge(*rs, control=control, complete=complete)
                seen.add(r.verdict)
                if pool[4] in rs:
                    assert r.verdict is V.LISTED
                elif pool[2] in rs:
                    assert r.verdict is V.MAYBE_LISTED
                elif r.verdict is V.ABSENT:
                    assert control is True and complete and (pool[0] in rs or pool[1] in rs)
    assert seen == set(V)
