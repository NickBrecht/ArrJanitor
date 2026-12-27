"""SPEC 5.5: media-server (Plex) check, cases D17-D26 plus edges. P1 lives in test_adversarial.py."""

from __future__ import annotations

from arrjanitor.contracts.engine import MEDIA_SERVER_CHECK
from arrjanitor.contracts.models import ArrKind, MediaStatus, ReasonCode
from arrjanitor.engine import CAPABILITIES, detect

from ._world import World, at, h

NOW = at(500)
A, B = h("a"), h("b")
A_OLD = "/media/movies/M (2020)/M.720p.mkv"
B_NEW = "/media/movies/M (2020)/M.1080p.mkv"


def upgraded(**a_kw) -> World:
    """Radarr: A imported, then replaced by B. Torrent A is a single file of 1000 bytes."""
    w = World()
    w.instance(1, ArrKind.RADARR, "movies")
    m = w.ep(7)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), A_OLD)
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), B_NEW, size=2_000)
    w.torrent(A, **a_kw)
    w.torrent(B, name="M.1080p.mkv", content_path="/downloads/M.1080p.mkv", size_bytes=2_000)
    return w


def get(w: World, hh: str = A):
    return next(a for a in detect(w.snapshot(), NOW) if a.key[1] == hh)


def codes(a):
    return [r.code for r in a.reasons]


def test_d17_plex_still_lists_old_path() -> None:
    w = upgraded()
    w.server()
    w.plex_file(A_OLD, 999_999, "M (2020)")
    a = get(w)
    assert not a.superseded and a.superseded_at is None
    assert codes(a) == [ReasonCode.STILL_IN_MEDIA_SERVER]
    assert a.reasons[0].message == "Plex 'home' still lists M (2020) (Movies)"
    (check,) = a.media_server_checks
    assert check.listed and check.server_id == 1 and check.matches[0].match == "path"
    assert a.media[0].status is MediaStatus.REPLACED  # arr view unchanged, only the verdict differs


def test_d18_plex_lists_only_new_file() -> None:
    w = upgraded()
    w.server()
    w.plex_file(B_NEW, 2_000, "M (2020)")
    a = get(w)
    assert a.superseded and a.superseded_at == at(11)
    assert [(c.server_id, c.listed, c.matches) for c in a.media_server_checks] == [(1, False, ())]


def test_d19_path_mapping() -> None:
    plex_path = "/data/media/movies/M (2020)/M.720p.mkv"
    w = upgraded()
    w.server(mappings=(("/data/media", "/media"),))
    w.plex_file(plex_path, 5, "M (2020)")  # size differs from the torrent: only the path can match
    a = get(w)
    assert codes(a) == [ReasonCode.STILL_IN_MEDIA_SERVER]
    assert a.media_server_checks[0].matches[0].server_path == plex_path
    w2 = upgraded()
    w2.server()  # no mapping -> no path match
    w2.plex_file(plex_path, 5, "M (2020)")
    assert get(w2).superseded
    w3 = upgraded(name="M.720p.mkv", content_path="/downloads/M.720p.mkv")
    w3.server()  # no mapping, but same file name + size as the torrent -> still kept
    w3.plex_file(plex_path, 1_000, "M (2020)")
    a3 = get(w3)
    assert not a3.superseded and a3.media_server_checks[0].matches[0].match == "name_size"


def test_mapping_only_whole_components_and_unmapped_path_still_counts() -> None:
    w = upgraded()
    w.server(mappings=(("/data/med", "/media"),))  # must not rewrite /data/media/...
    w.plex_file("/data/media/movies/M (2020)/M.720p.mkv", 5)
    assert get(w).superseded
    w = upgraded()
    w.server(mappings=(("/plex", "/elsewhere"),))  # mapping does not apply; raw path equals the arr path
    w.plex_file(A_OLD, 5)
    assert not get(w).superseded


def test_d20_media_server_unavailable() -> None:
    w = upgraded()
    w.fail_server(1, "plex-home")
    a = get(w)
    assert not a.superseded and codes(a) == [ReasonCode.MEDIA_SERVER_UNAVAILABLE]
    assert "plex-home" in a.reasons[0].message
    # an empty listing is never "nothing listed" (runner treats it as a failure too)
    w = upgraded()
    w.server()
    assert codes(get(w)) == [ReasonCode.MEDIA_SERVER_UNAVAILABLE]


def test_failure_plus_listing_reports_both() -> None:
    w = upgraded()
    w.fail_server(2)
    w.server(1)
    w.plex_file(A_OLD, 5)
    assert codes(get(w)) == [ReasonCode.MEDIA_SERVER_UNAVAILABLE, ReasonCode.STILL_IN_MEDIA_SERVER]


def test_d21_two_servers_second_lists_old() -> None:
    w = upgraded()
    w.server(2, "living-room")
    w.plex_file(A_OLD, 5, "M (2020)", sid=2)
    w.server(1, "home")
    w.plex_file(B_NEW, 2_000, "M (2020)", sid=1)
    a = get(w)
    assert not a.superseded
    assert "Plex 'living-room'" in a.reasons[0].message
    assert [(c.server_id, c.listed) for c in a.media_server_checks] == [(1, False), (2, True)]


def test_d22_no_media_server_identical() -> None:
    a = get(upgraded())
    assert a.superseded and a.media_server_checks == ()


def test_d23_renamed_path_listed() -> None:
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/tv/S/a.mkv")
    w.rename(m, "/tv/S/a.mkv", "/tv/S/Show - S01E01.mkv", at(2))
    w.grab(B, m, at(3))
    w.imp(B, m, at(4), "/tv/S/Show - S01E01 1080p.mkv")
    w.torrent(A)
    w.server()
    w.plex_file("/tv/S/Show - S01E01.mkv", 5, "Show - S01E01", library="TV Shows")
    a = get(w)
    assert codes(a) == [ReasonCode.STILL_IN_MEDIA_SERVER] and "(TV Shows)" in a.reasons[0].message


def test_d24_name_size_at_unrelated_path() -> None:
    w = upgraded(name="M.720p.mkv", content_path="/downloads/M.720p.mkv")
    w.server()
    w.plex_file("/somewhere/else/m.720P.MKV", 1_000)  # case-insensitive base name
    a = get(w)
    assert not a.superseded and a.media_server_checks[0].matches[0].match == "name_size"


def test_d25_same_name_different_size_or_unknown_size_no_match() -> None:
    for size in (1_001, None):
        w = upgraded(name="M.720p.mkv", content_path="/downloads/M.720p.mkv")
        w.server()
        w.plex_file("/somewhere/else/M.720p.mkv", size)
        assert get(w).superseded, size


def test_name_size_uses_torrent_file_list() -> None:
    files = ("Pack/e1.mkv", "Pack/e2.mkv")
    w = upgraded(name="Pack", content_path="/downloads/Pack", files=files, file_sizes=(300, 700))
    w.server()
    w.plex_file("/x/E2.mkv", 700)
    assert not get(w).superseded
    w = upgraded(name="Pack", content_path="/downloads/Pack", files=files, file_sizes=None)  # sizes unknown
    w.server()
    w.plex_file("/x/E2.mkv", 700)
    assert get(w).superseded  # spec: unknown sizes never match (path match still protects)


def test_d26_season_pack_one_episode_still_in_plex() -> None:
    w = World()
    p = h("p")
    eps = [w.ep(i) for i in range(1, 11)]
    for e in eps:
        w.grab(p, e, at(0))
        w.imp(p, e, at(1), f"/tv/S/S01E{e.media_id:02d}.720p.mkv")
    for i, e in enumerate(eps):
        w.grab(h(100 + i), e, at(10 + i))
        w.imp(h(100 + i), e, at(11 + i), f"/tv/S/S01E{e.media_id:02d}.1080p.mkv")
    w.torrent(p)
    w.server()
    for e in eps:
        w.plex_file(f"/tv/S/S01E{e.media_id:02d}.1080p.mkv", 1, f"S - S01E{e.media_id:02d}")  # rescanned
    assert get(w, p).superseded
    w.plex_file("/tv/S/S01E04.720p.mkv", 5, "S - S01E04")
    a = get(w, p)
    assert not a.superseded and "S01E04" in a.reasons[0].message


def test_dropped_path_listed_protects() -> None:
    w = upgraded()
    w.server()
    w.plex_file(f"/downloads/{A}/x.mkv", 5)  # library pointed at the download folder (World's dropped_path)
    assert not get(w).superseded


def test_matches_capped_sorted_and_only_for_arr_superseded() -> None:
    w = upgraded()
    w.server()
    for i in range(15):
        w.plex_file(A_OLD, 5, f"T{i:02d}")  # e.g. 15 duplicated items
    a = get(w)
    ms = a.media_server_checks[0].matches
    assert len(ms) == 10 and [m.item_title for m in ms] == sorted(m.item_title for m in ms)
    assert "(+14 more)" in a.reasons[0].message
    b = get(w, B)  # B is still current in Radarr: never reaches the media-server step
    assert b.media_server_checks == () and codes(b)[0] is ReasonCode.STILL_CURRENT


def test_capability_exported() -> None:
    assert MEDIA_SERVER_CHECK in CAPABILITIES


def test_rename_after_untracked_root_folder_move_is_still_attributed() -> None:
    # A imported to /old/S/a.mkv; the series moved to /new (no history event); Sonarr then renamed the file
    # /new/S/a.mkv -> /new/S/A renamed.mkv; later B replaced it. Plex still lists the renamed path.
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/old/S/a.mkv")
    w.rename(m, "/new/S/a.mkv", "/new/S/A renamed.mkv", at(2), move_file=False)
    w.grab(B, m, at(3))
    w.imp(B, m, at(4), "/new/S/b.mkv")
    w.torrent(A)
    assert get(w).superseded  # arr view: replaced
    w.server()
    w.plex_file("/new/S/A renamed.mkv", 5, "S - S01E01")
    assert codes(get(w)) == [ReasonCode.STILL_IN_MEDIA_SERVER]


def test_orphan_rename_goes_to_latest_import_only() -> None:
    # The orphan rename happened after B replaced A, so it renamed B's file: Plex listing it must not keep A.
    w = World()
    m = w.ep(1)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/old/a.mkv")
    w.grab(B, m, at(2))
    w.imp(B, m, at(3), "/old/b.mkv")
    w.rename(m, "/new/b.mkv", "/new/B.mkv", at(4))
    w.grab(h("c"), m, at(5))
    w.imp(h("c"), m, at(6), "/new/c.mkv")
    w.torrent(A)
    w.torrent(B)
    w.server()
    w.plex_file("/new/B.mkv", 5)
    res = {a.key[1]: a for a in detect(w.snapshot(), NOW)}
    assert res[A].superseded and not res[B].superseded


def test_wrong_mapping_cannot_hide_a_listed_file() -> None:
    # Mapping applies (/media -> /mnt/media) but Plex really shares the arr's paths: the raw path still counts.
    w = upgraded()
    w.server(mappings=(("/media", "/mnt/media"),))
    w.plex_file(A_OLD, 5)
    assert codes(get(w)) == [ReasonCode.STILL_IN_MEDIA_SERVER]


# ------------------------------------------------------------------ R12: in-place upgrades (D28-D33)

P_SAME = "/media/movies/M (2020)/M.mkv"  # naming without a quality token: B lands at A's path


def in_place(b_size: int | None = 2_000, **a_kw) -> World:
    w = World()
    w.instance(1, ArrKind.RADARR, "movies")
    m = w.ep(7)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), P_SAME, size=1_000)
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), P_SAME, size=b_size)
    w.torrent(A, **a_kw)
    return w


def test_d28_in_place_rescanned_is_superseded() -> None:
    w = in_place()
    w.server()
    w.plex_file(P_SAME, 2_000, "M (2020)")
    a = get(w)
    assert a.superseded and [(c.listed, c.matches) for c in a.media_server_checks] == [(False, ())]


def test_d29_in_place_not_rescanned_is_kept() -> None:
    w = in_place()
    w.server()
    w.plex_file(P_SAME, 1_000, "M (2020)")  # Plex still has A's size
    a = get(w)
    assert codes(a) == [ReasonCode.STILL_IN_MEDIA_SERVER] and a.media_server_checks[0].matches[0].match == "path"


def test_d30_unknown_size_is_kept() -> None:
    w = in_place()
    w.server()
    w.plex_file(P_SAME, None)
    assert not get(w).superseded
    w = in_place(b_size=None)  # arr does not know the current file's size
    w.server()
    w.plex_file(P_SAME, 2_000)
    assert not get(w).superseded


def test_d31_older_path_of_own_import_still_protects() -> None:
    w = World()
    w.instance(1, ArrKind.RADARR, "movies")
    m = w.ep(7)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/media/movies/M (2020)/M.720p.mkv", size=1_000)
    w.rename(m, "/media/movies/M (2020)/M.720p.mkv", P_SAME, at(2))
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), P_SAME, size=2_000)
    w.torrent(A)
    w.server()
    w.plex_file(P_SAME, 2_000, "M (2020)")  # rescanned: discounted
    assert get(w).superseded  # attack: rename chain ending at the shared path is discounted too
    w.plex_file("/media/movies/M (2020)/M.720p.mkv", 7, "M (2020) old")  # older path of A's chain
    a = get(w)
    assert not a.superseded and [m.server_path for m in a.media_server_checks[0].matches] == [
        "/media/movies/M (2020)/M.720p.mkv"
    ]


def test_d32_same_name_and_size_as_torrent_file_is_kept() -> None:
    w = in_place(name="M.mkv", content_path="/downloads/M.mkv", size_bytes=2_000)
    w.server()
    w.plex_file(P_SAME, 2_000)  # B's file is byte-identical in name and size to A's torrent file
    a = get(w)
    assert not a.superseded and a.media_server_checks[0].matches[0].match == "name_size"


def test_d33_season_pack_in_place_one_episode_not_rescanned() -> None:
    w = World()
    p = h("p")
    eps = [w.ep(i) for i in range(1, 11)]
    for e in eps:
        w.grab(p, e, at(0))
        w.imp(p, e, at(1), f"/tv/S/S01E{e.media_id:02d}.mkv", size=100)
    for i, e in enumerate(eps):
        w.grab(h(100 + i), e, at(10 + i))
        w.imp(h(100 + i), e, at(11 + i), f"/tv/S/S01E{e.media_id:02d}.mkv", size=200)
    w.torrent(p)
    w.server()
    for e in eps:
        w.plex_file(f"/tv/S/S01E{e.media_id:02d}.mkv", 100 if e.media_id == 6 else 200, f"S - S01E{e.media_id:02d}")
    a = get(w, p)
    assert not a.superseded and "S01E06" in a.reasons[0].message
    assert len(a.media_server_checks[0].matches) == 1


def test_in_place_multi_server_one_stale() -> None:
    w = in_place()
    w.server(1, "home")
    w.plex_file(P_SAME, 2_000, sid=1)
    w.server(2, "cabin")
    w.plex_file(P_SAME, 1_000, sid=2)
    a = get(w)
    assert not a.superseded and "Plex 'cabin'" in a.reasons[0].message
    assert [(c.server_id, c.listed) for c in a.media_server_checks] == [(1, False), (2, True)]


def test_in_place_mapped_form_discounted_raw_form_still_protects() -> None:
    # A imported to /srv/movies/M.mkv (its raw server form), renamed to the shared path /media/movies/M.mkv;
    # B lands in place. Server lists /srv/movies/M.mkv with B's size, mapping /srv -> /media: the mapped form is
    # the discounted current path, the raw form is another path of A's own chain -> still kept.
    w = World()
    w.instance(1, ArrKind.RADARR, "movies")
    m = w.ep(7)
    w.grab(A, m, at(0))
    w.imp(A, m, at(1), "/srv/movies/M.mkv", size=1_000)
    w.rename(m, "/srv/movies/M.mkv", "/media/movies/M.mkv", at(2))
    w.grab(B, m, at(10))
    w.imp(B, m, at(11), "/media/movies/M.mkv", size=2_000)
    w.torrent(A)
    w.server(mappings=(("/srv", "/media"),))
    w.plex_file("/srv/movies/M.mkv", 2_000)
    assert not get(w).superseded
    w2 = World()  # same, but A never lived at the raw form: only the discounted path -> superseded
    w2.instance(1, ArrKind.RADARR, "movies")
    m = w2.ep(7)
    w2.grab(A, m, at(0))
    w2.imp(A, m, at(1), "/media/movies/M.mkv", size=1_000)
    w2.grab(B, m, at(10))
    w2.imp(B, m, at(11), "/media/movies/M.mkv", size=2_000)
    w2.torrent(A)
    w2.server(mappings=(("/srv", "/media"),))
    w2.plex_file("/srv/movies/M.mkv", 2_000)
    assert get(w2).superseded


def test_replacement_replaced_again_needs_the_latest_size() -> None:
    w = in_place()
    m = w.ep(7)
    c = h("c")
    w.grab(c, m, at(20))
    w.imp(c, m, at(21), P_SAME, size=3_000)
    w.torrent(B)
    w.server()
    w.plex_file(P_SAME, 2_000)  # Plex rescanned after B but not after C
    res = {x.key[1]: x for x in detect(w.snapshot(), NOW)}
    assert not res[A].superseded and not res[B].superseded
    w.servers[1]["files"].clear()
    w.plex_file(P_SAME, 3_000)
    res = {x.key[1]: x for x in detect(w.snapshot(), NOW)}
    assert res[A].superseded and res[B].superseded


def test_r12b_stale_listing_of_current_path_outside_own_paths_keeps() -> None:
    """Protective extension: B landed at a NEW path, but the server lists that path with a size the arr does not
    have (it shows an older file there that history cannot attribute, e.g. ours after an untracked move)."""
    w = upgraded()
    w.server()
    w.plex_file(B_NEW, 1_999)
    a = get(w)
    assert not a.superseded and a.media_server_checks[0].matches[0].server_path == B_NEW
    w = upgraded()
    w.server()
    w.plex_file(B_NEW, None)
    assert not get(w).superseded


def test_residual_risk_same_size_different_content_is_superseded() -> None:
    """Accepted residual risk (R12): if the replacement has exactly the old file's size and the server has NOT
    rescanned, the stale listing (our file) is indistinguishable from the new one and is discounted."""
    w = in_place(b_size=1_000)  # B byte-count identical to A's file, different content
    w.server()
    w.plex_file(P_SAME, 1_000)  # actually A's stale entry
    assert get(w).superseded


def test_two_listings_at_the_same_path_one_stale_keeps() -> None:
    w = in_place()
    w.server()
    w.plex_file(P_SAME, 2_000, "M (2020)")  # rescanned entry
    w.plex_file(P_SAME, 1_000, "M (2020) [old version]")  # second item still showing A's file
    a = get(w)
    assert not a.superseded and [m.item_title for m in a.media_server_checks[0].matches] == ["M (2020) [old version]"]


def test_shared_in_place_path_with_one_unknown_arr_size_keeps() -> None:
    # multi-episode file replaced in place; arr reports the size for one episode only: not "both known and equal"
    w = World()
    e1, e2 = w.ep(1), w.ep(2)
    for e in (e1, e2):
        w.grab(A, e, at(0))
        w.imp(A, e, at(1), "/tv/S01E01E02.mkv", size=100)
    w.grab(B, e1, at(2))
    w.imp(B, e1, at(3), "/tv/S01E01E02.mkv", size=200)
    w.grab(B, e2, at(2))
    w.imp(B, e2, at(3), "/tv/S01E01E02.mkv", size=None)
    w.torrent(A)
    w.server()
    w.plex_file("/tv/S01E01E02.mkv", 200)
    assert not get(w).superseded
