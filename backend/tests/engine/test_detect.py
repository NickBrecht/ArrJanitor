"""SPEC 5: superseded detection, cases D1-D16 plus protective extensions."""

from __future__ import annotations

from datetime import timedelta

import pytest

from arrjanitor.contracts.models import ArrKind, HistoryEventType, MediaStatus, ReasonCode
from arrjanitor.engine import detect

from ._world import HAS_FILE_ID, World, at, h

NOW = at(500)
A, B, C, P, X = h("a"), h("b"), h("c"), h("p"), h("cafe")


def by_hash(assessments):
    return {a.key[1]: a for a in assessments}


def codes(a):
    return [r.code for r in a.reasons]


def movie_upgrade() -> World:
    w = World()
    w.instance(1, ArrKind.RADARR, "movies")
    m = w.ep(7)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/movies/M (2020)/M.720p.mkv")
    w.grab(B, m, at(10))
    w.delete_event(m, at(11))
    w.imp(B, m, at(11), "/movies/M (2020)/M.1080p.mkv")
    w.torrent(A)
    w.torrent(B)
    return w


def test_d1_movie_upgraded() -> None:
    res = by_hash(detect(movie_upgrade().snapshot(), NOW))
    a, b = res[A], res[B]
    assert a.superseded and a.superseded_at == at(11)
    assert codes(a) == [ReasonCode.SUPERSEDED]
    assert a.media[0].status is MediaStatus.REPLACED and a.media[0].replaced_by_download_id == B
    assert a.instance_ids == (1,)
    assert not b.superseded and codes(b)[0] is ReasonCode.STILL_CURRENT
    assert "1 of 1 movie" in b.reasons[0].message


def season_pack(upgraded: int) -> World:
    w = World()
    eps = [w.ep(i) for i in range(1, 11)]
    for e in eps:
        w.grab(P, e, at(0))
        w.imp(P, e, at(1), f"/tv/S/Season 1/S01E{e.media_id:02d}.720p.mkv")
    w.torrent(P, files=tuple(f"pack/e{i}.mkv" for i in range(10)))
    for i, e in enumerate(eps[:upgraded]):
        single = h(100 + i)
        w.grab(single, e, at(10 + i))
        w.imp(single, e, at(11 + i), f"/tv/S/Season 1/S01E{e.media_id:02d}.1080p.mkv")
        w.torrent(single)
    return w


def test_d2_season_pack_partially_upgraded_is_kept() -> None:
    a = by_hash(detect(season_pack(9).snapshot(), NOW))[P]
    assert not a.superseded and a.superseded_at is None
    assert codes(a)[0] is ReasonCode.STILL_CURRENT
    assert a.reasons[0].message.startswith("1 of 10 episodes still use")
    assert [m.status for m in a.media].count(MediaStatus.REPLACED) == 9
    assert [m.media.media_id for m in a.media] == list(range(1, 11))  # sorted by media


def test_d3_season_pack_fully_upgraded_superseded_at_latest() -> None:
    a = by_hash(detect(season_pack(10).snapshot(), NOW))[P]
    assert a.superseded
    assert a.superseded_at == at(11 + 9)  # the last of the 10 replacement imports
    assert len(a.media) == 10


def test_d4_newer_release_not_imported_keeps_old() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/a.mkv")
    w.grab(B, m, at(5))  # failed download
    w._event(1, event_type=HistoryEventType.DOWNLOAD_FAILED, occurred_at=at(6), media=m, download_id=B)
    w.grab(C, m, at(7))  # still in queue / import blocked
    w.queue(C)
    w.torrent(A)
    w.torrent(B)
    w.torrent(C)
    res = by_hash(detect(w.snapshot(), NOW))
    assert not res[A].superseded and codes(res[A])[0] is ReasonCode.STILL_CURRENT
    assert codes(res[B])[0] is ReasonCode.NEVER_IMPORTED
    assert ReasonCode.IN_ARR_QUEUE in codes(res[C])


def test_d5_regrab_same_hash_is_current() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/a1.mkv")
    w.grab(A, m, at(5))
    w.imp(A, m, at(6), "/tv/a2.mkv")
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert not a.superseded and a.media[0].status is MediaStatus.CURRENT
    assert a.media[0].imported_at == at(6)


def test_d6_reimport_of_old_release_makes_it_current_again() -> None:
    w = movie_upgrade()
    m = w.ep(7)
    w.imp(A, m, at(20), "/movies/M (2020)/M.720p.mkv")  # user re-imports A
    res = by_hash(detect(w.snapshot(), NOW))
    assert not res[A].superseded and res[A].media[0].status is MediaStatus.CURRENT
    assert res[B].superseded and res[B].superseded_at == at(20)


def test_d7_rename_chain_attributes_current_file() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/a.mkv")
    w.grab(B, m, at(2))
    w.imp(B, m, at(3), "/tv/b-1.mkv")
    w.rename(m, "/tv/b-1.mkv", "/tv/b-2.mkv", at(4))
    w.rename(m, "/tv/b-2.mkv", "/tv//b-3.mkv/", at(5))  # unnormalised path still matches
    w.torrent(A)
    res = by_hash(detect(w.snapshot(), NOW))
    assert res[A].superseded and res[A].superseded_at == at(3)


def test_d7_rename_chain_of_own_file_is_current() -> None:
    w = World()
    m = w.ep(1)
    w.grab(B, m, at(0))
    w.imp(B, m, at(1), "/tv/old.mkv", set_current=False)
    w.grab(A, m, at(2))
    w.imp(A, m, at(3), "/tv/a.mkv")
    w.rename(m, "/tv/a.mkv", "/tv/a-renamed.mkv", at(4))
    w.torrent(A)
    w.torrent(B)
    res = by_hash(detect(w.snapshot(), NOW))
    assert res[A].media[0].status is MediaStatus.CURRENT
    assert res[B].superseded


def test_path_reached_by_two_imports_latest_wins() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/x.mkv", set_current=False)
    w.rename(m, "/tv/x.mkv", "/tv/y.mkv", at(2), move_file=False)
    w.grab(B, m, at(3))
    w.imp(B, m, at(4), "/tv/y.mkv")  # B writes y after the rename
    w.torrent(A)
    res = by_hash(detect(w.snapshot(), NOW))
    # y.mkv matches A's chain (renamed x->y) and B's import; the latest (B) wins
    assert res[A].superseded


def test_d8_root_folder_move_time_match() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/old/S/a.mkv")
    w.grab(B, m, at(2))
    w.imp(B, m, at(3), "/old/S/b.mkv")
    w.set_file(m, "/new/S/b.mkv", at(3) + timedelta(seconds=110))
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert a.superseded and a.superseded_at == at(3)


def test_d8_time_match_outside_tolerance_is_unmatched() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/old/S/a.mkv")
    w.grab(B, m, at(2))
    w.imp(B, m, at(3), "/old/S/b.mkv")
    w.set_file(m, "/new/S/b.mkv", at(3) + timedelta(seconds=121))
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert not a.superseded and codes(a)[0] is ReasonCode.CURRENT_FILE_UNMATCHED


def test_time_match_ambiguous_between_downloads_is_unmatched() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/old/a.mkv")
    w.grab(B, m, at(0.5))
    w.imp(B, m, at(1) + timedelta(seconds=60), "/old/b.mkv")
    w.set_file(m, "/new/b.mkv", at(1) + timedelta(seconds=30))
    w.torrent(A)
    assert codes(by_hash(detect(w.snapshot(), NOW))[A])[0] is ReasonCode.CURRENT_FILE_UNMATCHED


@pytest.mark.parametrize("date_added", [None, at(-1000)])
def test_d9_unattributable_current_file_is_kept(date_added) -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/a.mkv")
    w.set_file(m, "/tv/mystery.mkv", date_added)
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert not a.superseded and a.media[0].status is MediaStatus.UNKNOWN
    assert codes(a) == [ReasonCode.CURRENT_FILE_UNMATCHED]


def test_current_file_from_import_older_than_ours_is_unmatched() -> None:
    w = World()
    m = w.ep(1)
    w.grab(B, m, at(0))
    w.imp(B, m, at(1), "/tv/b.mkv")
    w.grab(A, m, at(2))
    w.imp(A, m, at(3), "/tv/a.mkv", set_current=False)  # history says A came later, library still has B's file
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert a.media[0].status is MediaStatus.UNKNOWN and not a.superseded


def test_d10_removed_and_missing() -> None:
    w = World()
    m1, m2 = w.ep(1), w.ep(2)
    for m in (m1, m2):
        w.grab(A, m, at(0))
        w.imp(A, m, at(1), f"/tv/{m.media_id}.mkv")
    w.remove_item(m1)
    w.set_file(m2, None, None)
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert not a.superseded
    assert {m.media.media_id: m.status for m in a.media} == {1: MediaStatus.REMOVED, 2: MediaStatus.MISSING}
    assert codes(a) == [ReasonCode.MEDIA_FILE_MISSING, ReasonCode.MEDIA_REMOVED]


def test_d11_manual_import_without_download_id_replaces() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/a.mkv")
    w.imp(None, m, at(5), "/tv/manual.mkv")
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert a.superseded and a.media[0].replaced_by_download_id is None and a.superseded_at == at(5)


def test_d12_cross_seed_is_not_grabbed() -> None:
    w = movie_upgrade()
    w.torrent(X, name="rel-" + A[-6:], category="cross-seed")  # same content_path as A
    res = by_hash(detect(w.snapshot(), NOW))
    assert codes(res[X]) == [ReasonCode.NOT_GRABBED_BY_ARR] and not res[X].superseded
    assert res[A].superseded  # A itself is handled by evaluate (6.4)


def test_d13_hash_grabbed_by_two_instances_superseded_in_one_only() -> None:
    w = World()
    w.instance(2, ArrKind.SONARR, "anime")
    m1, m2 = w.ep(1, inst=1), w.ep(1, inst=2)
    for m in (m1, m2):
        w.grab(A, m, at(0))
        w.imp(A, m, at(1), f"/tv{m.instance_id}/a.mkv")
    w.grab(B, m1, at(2))
    w.imp(B, m1, at(3), "/tv1/b.mkv")
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert not a.superseded and a.instance_ids == (1, 2)
    assert {(m.media.instance_id, m.status) for m in a.media} == {(1, MediaStatus.REPLACED), (2, MediaStatus.CURRENT)}


def test_d14_incomplete_and_never_imported() -> None:
    w = movie_upgrade()
    w.torrents[1] = [t for t in w.torrents[1] if t.hash != A]
    w.torrent(A, is_complete=False, progress=0.5)
    m = w.ep(7)
    w.grab(C, m, at(30))
    w.torrent(C)
    res = by_hash(detect(w.snapshot(), NOW))
    assert codes(res[A])[0] is ReasonCode.NOT_COMPLETE and not res[A].superseded
    assert codes(res[C])[0] is ReasonCode.NEVER_IMPORTED and not res[C].superseded


def test_d15_multi_episode_file_both_replaced() -> None:
    w = World()
    e1, e2 = w.ep(1), w.ep(2)
    for e in (e1, e2):
        w.grab(A, e, at(0))
    for e in (e1, e2):
        w.imp(A, e, at(1), "/tv/S01E01E02.720p.mkv")
    for e in (e1, e2):
        w.grab(B, e, at(2))
    for e in (e1, e2):
        w.imp(B, e, at(3), "/tv/S01E01E02.1080p.mkv")
    w.torrent(A)
    a = by_hash(detect(w.snapshot(), NOW))[A]
    assert a.superseded and [m.status for m in a.media] == [MediaStatus.REPLACED] * 2


def test_d15_multi_episode_file_one_still_current() -> None:
    w = World()
    e1, e2 = w.ep(1), w.ep(2)
    for e in (e1, e2):
        w.grab(A, e, at(0))
        w.imp(A, e, at(1), "/tv/S01E01E02.720p.mkv")
    w.grab(B, e1, at(2))
    w.imp(B, e1, at(3), "/tv/S01E01.1080p.mkv")
    w.torrent(A)
    assert not by_hash(detect(w.snapshot(), NOW))[A].superseded


def test_d16_uppercase_ids_match() -> None:
    w = World()
    m = w.ep(1)
    up_a, up_b = "ABCDEF" + A[6:], " " + "FEDCBA" + B[6:]  # arr sends uppercase (and stray whitespace)
    w.grab(up_a, m, at(0))
    w.imp(up_a, m, at(1), "/tv/a.mkv")
    w.grab(up_b, m, at(2))
    w.imp(up_b, m, at(3), "/tv/b.mkv")
    w.torrent(up_a.lower())
    w.torrent(up_b.strip().lower())
    w.queue(up_b.upper())  # queue ids uppercase too
    res = by_hash(detect(w.snapshot(), NOW))
    assert res["abcdef" + A[6:]].superseded
    assert ReasonCode.IN_ARR_QUEUE in codes(res["fedcba" + B[6:]])


# --------------------------------------------------------------------- protective extensions / edges


def test_unavailable_instance_blocks_supersede() -> None:
    w = movie_upgrade()
    w.fail_instance(5, "sonarr-anime")
    w.torrent(X)
    res = by_hash(detect(w.snapshot(), NOW))
    assert not res[A].superseded
    assert codes(res[A]) == [ReasonCode.INSTANCE_UNAVAILABLE]
    assert "sonarr-anime" in res[A].reasons[0].message
    assert codes(res[X]) == [ReasonCode.NOT_GRABBED_BY_ARR, ReasonCode.INSTANCE_UNAVAILABLE]


def test_import_without_grab_in_other_instance_still_protects() -> None:
    w = movie_upgrade()
    w.instance(2, ArrKind.RADARR, "movies-4k")
    m2 = w.ep(7, inst=2)
    w.imp(A, m2, at(2), "/movies4k/M.mkv")  # imported A without ever grabbing it
    res = by_hash(detect(w.snapshot(), NOW))
    assert not res[A].superseded and codes(res[A])[0] is ReasonCode.STILL_CURRENT
    assert res[A].instance_ids == (1,)  # only grabbers listed


def test_import_without_any_grab_is_not_grabbed() -> None:
    w = World()
    m = w.ep(1)
    w.imp(A, m, at(1), "/tv/a.mkv", set_current=False)
    w.imp(B, m, at(2), "/tv/b.mkv")
    w.torrent(A)
    assert codes(by_hash(detect(w.snapshot(), NOW))[A]) == [ReasonCode.NOT_GRABBED_BY_ARR]


@pytest.mark.skipif(not HAS_FILE_ID, reason="contract has no imported_file_id")
def test_file_id_match_beats_path_and_time() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    ea = w.imp(A, m, at(1), "/tv/same.mkv", record_file_id=True)
    w.grab(B, m, at(2))
    w.imp(B, m, at(3), "/tv/same.mkv", set_current=False, record_file_id=True)
    # library file id is A's (B's import evidently did not replace the file): A must stay current
    w.set_file(m, "/tv/same.mkv", at(3), file_id=ea.imported_file_id)
    w.torrent(A)
    assert by_hash(detect(w.snapshot(), NOW))[A].media[0].status is MediaStatus.CURRENT


def test_output_sorted_and_one_per_torrent_across_clients() -> None:
    w = movie_upgrade()
    w.torrent(A, client=2)
    w.torrent(h("0"), client=1)
    keys = [a.key for a in detect(w.snapshot(), NOW)]
    assert keys == sorted(keys) and len(keys) == 4
    assert all(a.reasons for a in detect(w.snapshot(), NOW))


def test_duplicate_torrent_listing_prefers_not_superseded() -> None:
    w = movie_upgrade()
    w.torrent(A, is_complete=False)  # same key listed twice
    res = [a for a in detect(w.snapshot(), NOW) if a.key[1] == A]
    assert len(res) == 1 and not res[0].superseded


def test_no_side_effects_on_inputs() -> None:
    w = movie_upgrade()
    snap = w.snapshot()
    before = repr(snap)
    detect(snap, NOW)
    assert repr(snap) == before


def test_rename_before_an_import_is_not_part_of_its_chain() -> None:
    # B wrote x, renamed x->y; later history says A imported to x but the library still shows B's file at y.
    # Following the earlier rename for A would credit y to A and wrongly mark B (the real owner) replaced.
    w = World()
    m = w.ep(1)
    w.grab(B, m, at(0))
    w.imp(B, m, at(1), "/tv/x.mkv")
    w.rename(m, "/tv/x.mkv", "/tv/y.mkv", at(2))
    w.grab(A, m, at(3))
    w.imp(A, m, at(4), "/tv/x.mkv", set_current=False)
    w.torrent(A)
    w.torrent(B)
    res = by_hash(detect(w.snapshot(), NOW))
    assert res[B].media[0].status is MediaStatus.CURRENT and not res[B].superseded
    assert res[A].media[0].status is MediaStatus.UNKNOWN
