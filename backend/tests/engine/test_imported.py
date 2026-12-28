"""SPEC 5.8: video files that no recorded import accounts for. All titles are invented."""

from __future__ import annotations

import dataclasses

import pytest

from arrjanitor.contracts.models import (
    ArrKind,
    DecisionStatus,
    Mode,
    PersistedParent,
    ReasonCode,
    RuleAction,
)
from arrjanitor.engine import detect, evaluate, plan

from ._world import World, at, cleaning, h, policy, rule, with_cross_seeds

GB, MB = 1 << 30, 1 << 20
A, B, X = h("a"), h("b"), h("c1")
NOW = at(5000)
LAX = policy()


def pack(files: dict[str, int | None] | list[str], imported: list[str | None], *, movie: bool = False, **kw) -> World:
    """A holds ``files``; one import per entry of ``imported`` (source file name, None = not recorded). Everything that
    was imported has been replaced by B."""
    sizes = files if isinstance(files, dict) else {f: GB + i for i, f in enumerate(files)}
    w = World()
    w.whole_imports = False
    if movie:
        w.instance(2, ArrKind.RADARR)
    for i, name in enumerate(imported):
        m = w.ep(i + 1, 2 if movie else 1)
        w.grab(A, m, at(0))
        w.imp(A, m, at(1), f"/lib/{i}.old.mkv", dropped=name)
        w.imp(B, m, at(10), f"/lib/{i}.new.mkv")
    total = sum(s or 0 for s in sizes.values())
    w.torrent(A, **{**dict(name="Pack", files=tuple(sizes), file_sizes=tuple(sizes.values()), size_bytes=total), **kw})
    return w


def count(w: World, key: str = A, cross: bool = False) -> int:
    snap = with_cross_seeds(w.snapshot()) if cross else w.snapshot()
    return next(a.unaccounted_files for a in detect(snap, NOW) if a.key[1] == key)


EPS = [f"Pack/Show.S01E{i:02}.mkv" for i in range(1, 11)]
NAMES = [f.split("/")[1] for f in EPS]


def test_ten_grabbed_eight_imported() -> None:
    w = pack(EPS, NAMES[:8])
    snap = w.snapshot()
    (d,) = evaluate(detect(snap, NOW), snap, LAX, NOW)
    assert d.assessment.superseded and d.assessment.unaccounted_files == 2
    assert d.status is DecisionStatus.ELIGIBLE and d.delete_data and d.requires_approval
    (why,) = [r.message for r in d.reasons if r.code is ReasonCode.UNACCOUNTED_FILES]
    assert why == "2 video file(s) in this torrent match no recorded import; check them before you approve"
    for mode in (Mode.MANUAL, Mode.AUTO):
        p = plan([d], mode=mode, approved=(), max_actions=9)
        assert p.actions == () and p.deferred[0].reason.code is ReasonCode.NOT_APPROVED
        assert len(plan([d], mode=mode, approved=[d.assessment.key], max_actions=9).actions) == 1


def test_everything_imported_stays_automatic() -> None:
    snap = pack(EPS, NAMES).snapshot()
    (d,) = evaluate(detect(snap, NOW), snap, LAX, NOW)
    assert not d.requires_approval and d.assessment.unaccounted_files == 0
    assert len(plan([d], mode=Mode.AUTO, approved=(), max_actions=9).actions) == 1


@pytest.mark.parametrize("action", list(RuleAction))
def test_only_removals_ask(action) -> None:
    snap = pack(EPS, NAMES[:8]).snapshot()
    pol = policy(default=rule(9, default=True, action=action, tag="old"))
    (d,) = evaluate(detect(snap, NOW), snap, pol, NOW)
    asks = action in (RuleAction.REMOVE_WITH_DATA, RuleAction.REMOVE_KEEP_DATA)
    assert d.requires_approval is asks and (ReasonCode.UNACCOUNTED_FILES in {r.code for r in d.reasons}) is asks


@pytest.mark.parametrize(
    ("files", "imported", "expected"),
    [
        (["P/Show.S01E01E02.mkv", "P/Show.S01E03.mkv"], ["Show.S01E01E02.mkv"] * 2 + ["Show.S01E03.mkv"], 0),
        (["P/SHOW.S01E01.mkv"], ["show.s01e01.MKV"], 0),
        (["P/Show.S01E01.nfo", "P/Show.S01E01.mkv", "P/Show.S01E01.srt", "P/a.rar"], ["Show.S01E01.mkv"], 0),
        # no source path recorded: each import stands for one file
        (["P/1.mkv", "P/2.mkv", "P/3.mkv"], [None, None, None], 0),
        (["P/1.mkv", "P/2.mkv", "P/3.mkv"], [None, None], 1),
        (["P/1.mkv", "P/2.mkv", "P/3.mkv"], ["1.mkv", None], 1),
        # renamed in the client after the import
        (["P/new name.mkv"], ["old name.mkv"], 0),
        (["P/new name.mkv", "P/other.mkv"], ["old name.mkv"], 1),
        # the same name in two folders
        (["S1/01.mkv", "S2/01.mkv"], ["S1/01.mkv"], 1),
        (["S1/01.mkv", "S2/01.mkv"], ["S1/01.mkv", "S2/01.mkv"], 0),
        # parts of one episode, and episodes that are called parts
        (["P/Show.S01E01.part1.mkv", "P/Show.S01E01.part2.mkv"], ["Show.S01E01.part1.mkv"], 0),
        (["P/Show.Part1.mkv", "P/Show.Part2.mkv"], ["Show.Part1.mkv"], 1),
        # small, or of unknown size
        ({"P/a.mkv": GB, "P/b.mkv": MB - 1}, ["a.mkv"], 0),
        ({"P/a.mkv": GB, "P/b.mkv": 40 * MB}, ["a.mkv"], 1),  # a short episode is an episode
        ({"P/a.mkv": GB, "P/b.mkv": None}, ["a.mkv"], 1),
        # samples and extras
        ({"P/a.mkv": GB, "P/Sample/a-s.mkv": 50 * MB, "P/a.sample.mkv": 50 * MB}, ["a.mkv"], 0),
        ({"P/a.mkv": GB, "P/NCOP1.mkv": 90 * MB, "P/Show - NCED 02.mkv": 90 * MB}, ["a.mkv"], 0),
        ({"P/a.mkv": GB, "P/Behind.The.Scenes/x.mkv": 300 * MB, "P/Extras/y.mkv": 300 * MB}, ["a.mkv"], 0),
        # the same words in a title: the file is as large as the others
        (["P/Trailer.Folk.S01E01.mkv", "P/Trailer.Folk.S01E02.mkv"], ["Trailer.Folk.S01E01.mkv"], 1),
        (["Extras/S01E01.mkv", "Extras/S01E02.mkv"], ["S01E01.mkv"], 1),
        ({"P/a.mkv": GB, "P/Resampled.mkv": 300 * MB}, ["a.mkv"], 1),
    ],
)
def test_episode_rule(files, imported, expected) -> None:
    assert count(pack(files, imported)) == expected


@pytest.mark.parametrize(
    ("files", "imported", "expected"),
    [
        ({"M/Film.2003.mkv": 8 * GB, "M/making of.mkv": 700 * MB}, ["Film.2003.mkv"], 0),
        ({"M/Film.2003.mkv": 8 * GB, "M/Featurettes/a.mkv": 2 * GB}, ["Film.2003.mkv"], 0),
        ({"M/Film.2003.mkv": 8 * GB, "M/Film.2.2005.mkv": 7 * GB}, ["Film.2003.mkv"], 1),
        (["M/Film.2003.cd1.avi", "M/Film.2003.cd2.avi"], ["Film.2003.cd1.avi"], 0),
        (["M/Film.CD1.avi", "M/Film.CD2.avi"], ["Film.CD1.avi"], 0),
        (["M/Film.2003.part1.mkv", "M/Film.2003.part2.mkv"], ["Film.2003.part1.mkv"], 0),
        (["M/Film.Part.1.2003.mkv", "M/Film.Part.2.2004.mkv"], ["Film.Part.1.2003.mkv"], 1),
        (["M/Film.Part.1.mkv", "M/Film.Part.2.mkv"], ["Film.Part.1.mkv"], 1),
    ],
)
def test_movie_rule(files, imported, expected) -> None:
    assert count(pack(files, imported, movie=True)) == expected


@pytest.mark.parametrize(
    "kw", [dict(files=None, file_sizes=None), dict(files=(), file_sizes=(), file_list_problem="no name")]
)
def test_without_a_file_list_nothing_is_counted(kw) -> None:
    w = pack(EPS, NAMES[:8])
    w.torrents[1][0] = dataclasses.replace(w.torrents[1][0], **kw)
    assert count(w) == 0


def test_two_arrs_that_imported_the_same_files_without_a_path() -> None:
    w = pack(["P/1.mkv", "P/2.mkv", "P/3.mkv"], [None, None])
    w.instance(2)
    for i in (1, 2):
        w.grab(A, w.ep(i, 2), at(0))
        w.imp(A, w.ep(i, 2), at(1), f"/lib2/{i}.mkv", dropped=None)
    assert count(w) == 1  # not 4 files for 4 imports


def cross_seeded() -> World:
    w = pack(EPS, NAMES[:8])
    t = w.torrents[1][0]
    w.torrents[1].append(dataclasses.replace(t, hash=X, save_path="/links", content_path="/links/Pack"))
    return w


def test_cross_seed_takes_the_number_of_its_parent_and_its_group_waits() -> None:
    w = cross_seeded()
    assert count(w, X, cross=True) == 2
    assert count(w, X) == 0  # no arr grabbed it and the setting is off
    snap, pol = with_cross_seeds(w.snapshot()), cleaning(LAX)
    ds = evaluate(detect(snap, NOW), snap, pol, NOW)
    assert len(ds) == 2 and all(d.requires_approval and d.data_group for d in ds)
    for approved, n in (((), 0), (((1, A),), 0), (((1, X),), 0), (((1, A), (1, X)), 2)):
        assert len(plan(ds, mode=Mode.AUTO, approved=approved, max_actions=9).actions) == n


def test_cross_seed_of_a_parent_that_is_gone() -> None:
    w = cross_seeded()
    t = w.torrents[1].pop(0)
    parent = PersistedParent(
        1, A, t.name, t.size_bytes, t.files, t.file_sizes, (1,), tuple(w.ep(i) for i in range(1, 9)), True, at(10),
        ((1, X),),
    )  # fmt: skip
    snap = with_cross_seeds(w.snapshot(), absent=(parent,))
    (a,) = detect(snap, NOW)
    assert a.superseded and a.unaccounted_files == 2
