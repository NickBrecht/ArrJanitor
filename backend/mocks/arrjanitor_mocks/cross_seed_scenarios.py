"""Superseded cross-seed scenarios (SPEC 5.6, cases D34-D41 and a cross-client variant).

Shapes follow what a cross-seed tool in link mode produces: the injected torrent sits in a link folder
``/downloads/cross-seed/linkdir/<Tracker>/`` (hardlinks to the original's files), carries the ``cross-seed``
label (qBittorrent: category and tag), announces to another tracker, has its own seed time and ratio, and no arr
history mentions its hash. File base names and exact sizes equal the original's; a tracker's torrent may rename
the top folder or have more or fewer files (partial match).

Default rule assumed in the notes: 14 days seed time OR ratio 1.0, 96 h grace, remove with data. Every world
records ``roles`` (role -> hash) and ``notes`` (expected outcome, settings). Cases with ``_stage1`` / ``_stage2``
files are two states of one story: run against stage 1, then load stage 2 (same hashes, later in time) and run
again. Stage 2 is stage 1 after ``MockWorld.advance`` plus the changes the notes describe.
"""

from __future__ import annotations

from datetime import timedelta

from .world import QBIT_LINK_DIR, MockWorld, link_dir

GB = 1_000_000_000
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
TRACKER_A = "tracker-a.example.org"  # where the arrs grab
TRACKER_B = "tracker-b.example.net"
TRACKER_C = "tracker-c.example.com"
TRACKER_STRICT = "tracker-strict.example.org"
QBIT_SAVE = "/data/torrents/complete"


def _announce(host: str) -> list[str]:
    return [f"https://{host}/0f1e2d3c4b5a69788796a5b4c3d2e1f0/announce"]


def _single_movie(
    w: MockWorld,
    title: str,
    year: int,
    *,
    size: int,
    old_age: timedelta,
    new_age: timedelta | None,
    ratio: float = 1.3,
    client: str = "deluge",
) -> tuple[int, str, str | None]:
    """Movie grabbed + imported from a single-file torrent A ``old_age`` ago; upgraded by B ``new_age`` ago
    (None = A stays current). Returns (movie id, A, B)."""
    now = w.anchor
    dotted = title.replace(" ", ".")
    m = w.add_movie(title, year)
    a = w.add_torrent(
        client,
        f"{dotted}.{year}.1080p.WEB-DL.DDP5.1.H.264-GRPA.mkv",
        size=size,
        added_at=now - old_age,
        ratio=ratio,
        trackers=_announce(TRACKER_A),
        label="radarr",
        save_path=QBIT_SAVE if client == "qbittorrent" else "/downloads/complete",
    )
    w.grab("radarr", a, m, at=now - old_age)
    w.import_("radarr", a, m, at=now - old_age + HOUR)
    if new_age is None:
        return m, a, None
    b = w.add_torrent(
        client,
        f"{dotted}.{year}.2160p.BluRay.REMUX.HEVC.DTS-HD.MA.5.1-GRPB",
        files=[(f"{dotted}.{year}.2160p.BluRay.REMUX.HEVC.DTS-HD.MA.5.1-GRPB.mkv", 48_318_382_080)],
        added_at=now - new_age,
        ratio=0.2,
        trackers=_announce(TRACKER_A),
        label="radarr",
        save_path=QBIT_SAVE if client == "qbittorrent" else "/downloads/complete",
    )
    w.grab("radarr", b, m, at=now - new_age, quality="Remux-2160p")
    w.import_("radarr", b, m, at=now - new_age + HOUR, quality="Remux-2160p")
    return m, a, b


def d34_single_file_cross_seed() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    _, a, b = _single_movie(w, "Amber Coast", 2019, size=4_812_345_678, old_age=60 * DAY, new_age=20 * DAY)
    x = w.add_cross_seed(
        "deluge",
        a,
        tracker_host=TRACKER_B,
        save_path=link_dir("TrackerB"),
        added_at=now - 60 * DAY + 3 * HOUR,
        ratio=0.8,
    )
    w.roles = {"original": a, "upgrade": b, "cross_seed": x}
    w.notes = (
        "D34: single-file cross-seed in a link folder, same file name + size as A (superseded 20 days ago, "
        "eligible). Both eligible by seed time. Expected: cross_seed is a candidate (superseded_cross_seed). "
        "cross_seeds_use_hardlinks on: A and cross_seed each remove with data, space shown as 'up to' until both "
        "are gone. Off: they wait for each other (group) and are removed together with data, cross-seed first."
    )
    return w


def d34_cross_client() -> MockWorld:
    """D34 with the cross-seed in qBittorrent (another container, another mount point for the link folder)."""
    w = MockWorld()
    now = w.anchor
    _, a, b = _single_movie(w, "Arctic Ballad", 2021, size=6_123_456_789, old_age=50 * DAY, new_age=15 * DAY)
    x = w.add_cross_seed(
        "qbittorrent",
        a,
        source_client="deluge",
        tracker_host=TRACKER_B,
        save_path=link_dir("TrackerB", QBIT_LINK_DIR),
        tags=["cross-seed"],
        added_at=now - 50 * DAY + 5 * HOUR,
        ratio=1.1,
    )
    w.roles = {"original": a, "upgrade": b, "cross_seed": x}
    w.notes = (
        "Cross-client D34: original A in Deluge (/downloads/complete), cross-seed in qBittorrent under "
        "/data/torrents/cross-seed/linkdir/TrackerB with category and tag cross-seed. Matching by base name + "
        "size finds A across clients (X3); the pair is one data group by the cross-client name + size rule."
    )
    return w


def d35_pack_cross_seed_parent_current() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    sid = w.add_series("Brass Harbor", year=2023)
    eps = w.add_episodes(sid, 1, 6)
    rel = "1080p.WEB-DL.DDP5.1.H.264-GRPA"
    sizes = [2_301_234_567 + n * 11_111_111 for n in range(1, 7)]
    single = w.add_torrent(
        "deluge",
        f"Brass.Harbor.S01E03.{rel}.mkv",
        size=sizes[2],
        added_at=now - 40 * DAY,
        ratio=1.4,
        trackers=_announce(TRACKER_A),
        label="sonarr",
    )
    w.grab("sonarr", single, eps[2], at=now - 40 * DAY)
    w.import_("sonarr", single, eps[2], at=now - 40 * DAY + HOUR)
    pack = w.add_torrent(
        "deluge",
        f"Brass.Harbor.S01.{rel}",
        files=[(f"Brass.Harbor.S01E{n:02d}.{rel}.mkv", sizes[n - 1]) for n in range(1, 7)]
        + [(f"Brass.Harbor.S01.{rel}.nfo", 5_120)],
        added_at=now - 25 * DAY,
        ratio=0.9,
        trackers=_announce(TRACKER_A),
        label="sonarr",
    )
    w.grab("sonarr", pack, eps, at=now - 25 * DAY)
    for n, e in enumerate(eps, start=1):  # E03 from the pack replaces the single's file (same release)
        w.import_("sonarr", pack, e, at=now - 25 * DAY + HOUR, size=sizes[n - 1])
    x = w.add_cross_seed(
        "deluge",
        pack,
        tracker_host=TRACKER_B,
        save_path=link_dir("TrackerB"),
        name=f"Brass Harbor S01 {rel.replace('.', ' ')}",  # the other tracker's naming; base names unchanged
        added_at=now - 25 * DAY + 4 * HOUR,
        ratio=1.2,
    )
    w.roles = {"single_e03": single, "pack": pack, "cross_seed": x}
    w.notes = (
        "D35: single E03 superseded by the same release inside the grabbed season pack (pack current). The pack's "
        "cross-seed (link folder, top folder renamed) matches the pack on every episode and the single on E03. "
        "Expected: cross_seed kept, cross_seed_parent_not_superseded (pack still_current)."
    )
    return w


def d36_pack_cross_seed_partial_match() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    sid = w.add_series("Cinder Vale", year=2022)
    eps = w.add_episodes(sid, 1, 6)
    sizes = [1_402_345_678 + n * 7_654_321 for n in range(1, 7)]
    singles = {}
    for n, e in enumerate(eps[:3], start=1):  # 720p singles E01-E03, all upgraded since
        h = w.add_torrent(
            "deluge",
            f"Cinder.Vale.S01E{n:02d}.720p.HDTV.x264-GRPA.mkv",
            size=sizes[n - 1],
            added_at=now - (60 - n) * DAY,
            ratio=1.1,
            trackers=_announce(TRACKER_A),
            label="sonarr",
        )
        w.grab("sonarr", h, e, at=now - (60 - n) * DAY, quality="HDTV-720p")
        w.import_("sonarr", h, e, at=now - (60 - n) * DAY + HOUR, quality="HDTV-720p")
        singles[f"single_e{n:02d}"] = h
    for n, e in enumerate(eps, start=1):
        h = w.add_torrent(
            "deluge",
            f"Cinder.Vale.S01E{n:02d}.1080p.WEB-DL-GRPB.mkv",
            size=3 * GB + n,
            added_at=now - (20 - n) * DAY,
            ratio=0.4,
            trackers=_announce(TRACKER_A),
            label="sonarr",
        )
        w.grab("sonarr", h, e, at=now - (20 - n) * DAY)
        w.import_("sonarr", h, e, at=now - (20 - n) * DAY + HOUR)
    # TrackerB's 720p season pack: E01-E03 match the superseded singles, E04-E06 were never grabbed by Sonarr
    pack_name = "Cinder.Vale.S01.720p.HDTV.x264-GRPA"
    x = w.add_torrent(
        "deluge",
        pack_name,
        files=[(f"Cinder.Vale.S01E{n:02d}.720p.HDTV.x264-GRPA.mkv", sizes[n - 1]) for n in range(1, 7)]
        + [(f"{pack_name}.nfo", 3_072)],
        save_path=link_dir("TrackerB"),
        added_at=now - 55 * DAY,
        ratio=2.3,
        trackers=_announce(TRACKER_B),
        label="cross-seed",
    )
    w.roles = {**singles, "cross_seed_pack": x}
    w.notes = (
        "D36: season-pack cross-seed whose E01-E03 match superseded 720p singles; E04-E06 match nothing (partial "
        "match, the rest downloaded from TrackerB). Expected: kept, cross_seed_unmatched (3 of 6 media files match "
        "no arr-grabbed torrent); the nfo is ignored."
    )
    return w


def d37_two_cross_seeds_two_trackers() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    m = w.add_movie("Echo Lane", 2020)
    rel = "Echo.Lane.2020.1080p.BluRay.x264-GRPA"
    a = w.add_torrent(
        "deluge",
        rel,
        files=[(f"{rel}.mkv", 9_876_543_210), (f"{rel}.nfo", 6_144), ("Subs/English.srt", 81_920)],
        added_at=now - 50 * DAY,
        ratio=1.2,
        trackers=_announce(TRACKER_A),
        label="radarr",
    )
    w.grab("radarr", a, m, at=now - 50 * DAY)
    w.import_("radarr", a, m, at=now - 50 * DAY + HOUR, quality="Bluray-1080p")
    b = w.add_torrent(
        "deluge",
        "Echo.Lane.2020.2160p.UHD.BluRay.REMUX-GRPB",
        size=55 * GB,
        added_at=now - 10 * DAY,
        ratio=0.1,
        trackers=_announce(TRACKER_A),
        label="radarr",
    )
    w.grab("radarr", b, m, at=now - 10 * DAY, quality="Remux-2160p")
    w.import_("radarr", b, m, at=now - 10 * DAY + HOUR, quality="Remux-2160p")
    x_b = w.add_cross_seed(
        "deluge", a, tracker_host=TRACKER_B, save_path=link_dir("TrackerB"), added_at=now - 49 * DAY, ratio=1.6
    )
    x_c = w.add_cross_seed(
        "deluge",
        a,
        tracker_host=TRACKER_C,
        save_path=link_dir("TrackerC"),
        name="Echo Lane 2020 1080p BluRay x264-GRPA",
        added_at=now - 7 * DAY,
        seeding_time=6 * DAY + 12 * HOUR,  # added a week ago, paused for half a day
        ratio=0.3,
    )
    w.roles = {"original": a, "upgrade": b, "cross_seed_b": x_b, "cross_seed_c": x_c}
    w.notes = (
        "D37: two cross-seeds of A (superseded 10 days ago). cross_seed_b (TrackerB): 49 days seeded, ratio 1.6, "
        "eligible now. cross_seed_c (TrackerC, other top folder): 6.5 days seeded, ratio 0.3, not eligible; it "
        "reaches 14 days after 7.5 more days, so advance days=8 makes it 14.5 days (eligible) and days=7 leaves it at "
        "13.5 (waiting); never under a stricter TrackerC rule. Each follows its own rule."
    )
    return w


def _d38(w: MockWorld) -> tuple[str, str, str]:
    now = w.anchor
    _, a, b = _single_movie(w, "Fable Point", 2018, size=3_456_789_012, old_age=40 * DAY, new_age=20 * DAY)
    x = w.add_cross_seed(
        "deluge",
        a,
        tracker_host=TRACKER_STRICT,
        save_path=link_dir("TrackerStrict"),
        added_at=now - 10 * DAY,
        ratio=0.3,
    )
    assert b is not None
    return a, b, x


def d38_parent_removed_child_waiting_stage1() -> MockWorld:
    w = MockWorld()
    a, b, x = _d38(w)
    w.roles = {"original": a, "upgrade": b, "cross_seed": x}
    w.notes = (
        "D38 stage 1: A superseded 20 days ago and eligible; its cross-seed (TrackerStrict) has 10 days seeded, "
        "ratio 0.3: not eligible yet (needs 14 days). With cross_seeds_use_hardlinks on, run 1 removes A with data "
        "(the mock drops it from the listing). Then restart the app and let 5 days pass (POST /__mock__/advance "
        '{"days": 5} or load stage 2): the cross-seed stays a candidate through the persisted parent, becomes '
        "eligible on its own rule and is removed with data (no group left)."
    )
    return w


def d38_parent_removed_child_waiting_stage2() -> MockWorld:
    w = d38_parent_removed_child_waiting_stage1()
    w.remove_torrent("deluge", w.roles["original"], delete_data=True)
    w.advance(days=5)
    w.notes = "D38 stage 2: stage 1 after A was removed with data and 5 days passed; cross_seed now has 15 days."
    return w


def d39_parent_not_superseded() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    m1 = w.add_movie("Glass River", 2017)
    a1 = w.add_torrent(
        "deluge",
        "Glass.River.2017.1080p.WEB-DL-GRPA.mkv",
        size=5_234_567_890,
        added_at=now - 30 * DAY,
        trackers=_announce(TRACKER_A),
        label="radarr",
    )
    w.grab("radarr", a1, m1, at=now - 30 * DAY)  # completed, never imported, not in the queue
    _, a2, _ = _single_movie(w, "Granite Hollow", 2016, size=4_345_678_901, old_age=30 * DAY, new_age=None)
    x1 = w.add_cross_seed(
        "deluge", a1, tracker_host=TRACKER_B, save_path=link_dir("TrackerB"), added_at=now - 29 * DAY, ratio=1.5
    )
    x2 = w.add_cross_seed(
        "deluge", a2, tracker_host=TRACKER_C, save_path=link_dir("TrackerC"), added_at=now - 29 * DAY, ratio=1.5
    )
    w.roles = {
        "never_imported": a1,
        "still_current": a2,
        "cross_seed_of_never_imported": x1,
        "cross_seed_of_still_current": x2,
    }
    w.notes = (
        "D39: two cross-seeds, both seeded long enough. One's parent was grabbed but never imported, the other's "
        "parent is still the current file. Expected: both kept, cross_seed_parent_not_superseded (never_imported "
        "/ still_current)."
    )
    return w


def _d40(w: MockWorld) -> tuple[str, str, str]:
    now = w.anchor
    _, a, b = _single_movie(w, "Hidden Orchard", 2020, size=7_012_345_678, old_age=60 * DAY, new_age=20 * DAY)
    x = w.add_cross_seed(
        "deluge", a, tracker_host=TRACKER_B, save_path=link_dir("TrackerB"), added_at=now - 8 * DAY, ratio=0.2
    )
    assert b is not None
    return a, b, x


def d40_regrab_same_release_stage1() -> MockWorld:
    w = MockWorld()
    a, b, x = _d40(w)
    w.roles = {"original": a, "upgrade": b, "cross_seed": x}
    w.notes = (
        "D40 stage 1: A superseded 20 days ago, its cross-seed has 8 days seeded (waiting). Run once so the link is "
        "stored (cross_seeds_use_hardlinks on: A is removed), then load stage 2."
    )
    return w


def d40_regrab_same_release_stage2() -> MockWorld:
    w = d40_regrab_same_release_stage1()
    a, b, x = w.roles["original"], w.roles["upgrade"], w.roles["cross_seed"]
    m = w.instances["radarr"].movies[0].id
    gone = w.remove_torrent("deluge", a, delete_data=True)
    w.advance(days=10)
    now = w.anchor
    w.delete_file("radarr", m, reason="Manual", at=now - 4 * DAY)  # the user deleted the 2160p file
    c = w.add_torrent(
        "deluge",
        gone.name,  # the same release from another indexer: other hash, same file name and size
        size=gone.size,
        added_at=now - 3 * DAY,
        ratio=0.1,
        trackers=_announce(TRACKER_C),
        label="radarr",
    )
    w.grab("radarr", c, m, at=now - 3 * DAY)
    w.import_("radarr", c, m, at=now - 3 * DAY + HOUR)
    w.remove_torrent("deluge", c)  # removed after import (remove completed downloads): history only
    w.roles = {"original": a, "upgrade": b, "cross_seed": x, "regrab": c}
    w.notes = (
        "D40 stage 2: 10 days later. A is gone; the user deleted B's file and Radarr grabbed the same release again "
        "under another hash (regrab), imported it (library file size = the cross-seed's file size) and removed "
        "the torrent. The cross-seed now has 18 days seeded. Expected: kept, cross_seed_parent_not_superseded "
        "(still_current, X7b)."
    )
    return w


def d41_parent_removed_by_hand_then_upgraded_stage1() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    _, a, _ = _single_movie(w, "Iron Garden", 2015, size=2_987_654_321, old_age=40 * DAY, new_age=None)
    x = w.add_cross_seed(
        "deluge", a, tracker_host=TRACKER_B, save_path=link_dir("TrackerB"), added_at=now - 39 * DAY, ratio=1.4
    )
    w.roles = {"original": a, "cross_seed": x}
    w.notes = (
        "D41 stage 1: A is the current file; its cross-seed is kept (cross_seed_parent_not_superseded, "
        "still_current). Run once so the link is stored, then load stage 2."
    )
    return w


def d41_parent_removed_by_hand_then_upgraded_stage2() -> MockWorld:
    w = d41_parent_removed_by_hand_then_upgraded_stage1()
    a, x = w.roles["original"], w.roles["cross_seed"]
    m = w.instances["radarr"].movies[0].id
    w.remove_torrent("deluge", a)  # by hand, keeping data (the cross-seed's hardlinks stay valid either way)
    w.advance(days=7)
    now = w.anchor
    b = w.add_torrent(
        "deluge",
        "Iron.Garden.2015.2160p.WEB-DL.DDP5.1.HDR.HEVC-GRPB",
        size=18 * GB,
        added_at=now - 6 * DAY,
        ratio=0.3,
        trackers=_announce(TRACKER_A),
        label="radarr",
    )
    w.grab("radarr", b, m, at=now - 6 * DAY, quality="WEBDL-2160p")
    w.import_("radarr", b, m, at=now - 6 * DAY + HOUR, quality="WEBDL-2160p")
    w.roles = {"original": a, "cross_seed": x, "upgrade": b}
    w.notes = (
        "D41 stage 2: 7 days later. A was removed by hand while still current, then Radarr imported upgrade B "
        "6 days ago (grace over). A's hash is still in Radarr's history. Expected: the cross-seed becomes a "
        "candidate after X7 re-verification of the absent parent."
    )
    return w


CROSS_SEED_SCENARIOS = {
    "d34_single_file_cross_seed": d34_single_file_cross_seed,
    "d34_cross_client": d34_cross_client,
    "d35_pack_cross_seed_parent_current": d35_pack_cross_seed_parent_current,
    "d36_pack_cross_seed_partial_match": d36_pack_cross_seed_partial_match,
    "d37_two_cross_seeds_two_trackers": d37_two_cross_seeds_two_trackers,
    "d38_parent_removed_child_waiting_stage1": d38_parent_removed_child_waiting_stage1,
    "d38_parent_removed_child_waiting_stage2": d38_parent_removed_child_waiting_stage2,
    "d39_parent_not_superseded": d39_parent_not_superseded,
    "d40_regrab_same_release_stage1": d40_regrab_same_release_stage1,
    "d40_regrab_same_release_stage2": d40_regrab_same_release_stage2,
    "d41_parent_removed_by_hand_then_upgraded_stage1": d41_parent_removed_by_hand_then_upgraded_stage1,
    "d41_parent_removed_by_hand_then_upgraded_stage2": d41_parent_removed_by_hand_then_upgraded_stage2,
}
