"""Canonical scenarios (SPEC 5.3 cases) built in code; the JSON files in scenarios/ are generated from these.

Regenerate after a change:  cd backend && uv run python -m arrjanitor_mocks.scenarios
(tests/integrations/test_scenarios.py fails when a file is stale).

All dates are relative to ``world.anchor`` (2026-12-01 12:00 UTC); the CLI rebases them to "now" so grace
periods behave the same whenever the demo is started. Torrent names, titles and paths are synthetic.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from . import worlds
from .cross_seed_scenarios import CROSS_SEED_SCENARIOS
from .safety_scenarios import SAFETY_SCENARIOS
from .world import MockWorld

GB = 1_000_000_000
DIR = Path(__file__).parent / "scenarios"


def _ago(w: MockWorld, **delta: float):  # noqa: ANN202
    return w.anchor - timedelta(**delta)


def d1_movie_upgrade() -> MockWorld:
    """D1: movie imported from A, later upgraded by B (current file from B). A is superseded at B's import."""
    w = MockWorld()
    m = w.add_movie("Paper Lanterns", 2019)
    a = w.add_torrent(
        "deluge",
        "Paper.Lanterns.2019.720p.WEB-DL.DDP5.1.H.264-SYNTH",
        size=3 * GB,
        added_at=_ago(w, days=40),
        label="radarr",
        ratio=1.2,
    )
    b = w.add_torrent(
        "deluge",
        "Paper.Lanterns.2019.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-SYNTH",
        size=25 * GB,
        added_at=_ago(w, days=20),
        label="radarr",
        ratio=0.3,
    )
    w.grab("radarr", a, m, at=_ago(w, days=40))
    w.import_("radarr", a, m, at=_ago(w, days=40, minutes=-6), quality="WEBDL-720p")
    w.grab("radarr", b, m, at=_ago(w, days=20), quality="Remux-1080p")
    w.import_("radarr", b, m, at=_ago(w, days=20, minutes=-30), quality="Remux-1080p")
    return w


def d2_season_pack() -> MockWorld:
    """D2: season pack P (10 episodes); 9 upgraded by single-episode torrents, episode 10 still from P."""
    w = MockWorld()
    s = w.add_series("Harbor Lights", year=2024)
    eps = w.add_episodes(s, 1, 10)
    p = w.add_torrent(
        "deluge",
        "Harbor.Lights.S01.720p.WEB-DL.DDP5.1.H.264-SYNTH",
        files=[(f"Harbor.Lights.S01E{n:02d}.720p.WEB-DL-SYNTH.mkv", 700_000_000) for n in range(1, 11)],
        added_at=_ago(w, days=50),
        label="tv-sonarr",
        ratio=2.1,
    )
    w.grab("sonarr", p, eps, at=_ago(w, days=50))
    for e in eps:
        w.import_("sonarr", p, e, at=_ago(w, days=50, minutes=-20), quality="WEBDL-720p")
    for n, e in enumerate(eps[:9], start=1):
        t = w.add_torrent(
            "deluge",
            f"Harbor.Lights.S01E{n:02d}.1080p.WEB-DL.DDP5.1.H.264-SYNTH.mkv",
            size=2 * GB,
            added_at=_ago(w, days=30 - n),
            label="tv-sonarr",
        )
        w.grab("sonarr", t, e, at=_ago(w, days=30 - n))
        w.import_("sonarr", t, e, at=_ago(w, days=30 - n, minutes=-15))
    return w


def d4_replacement_not_imported() -> MockWorld:
    """D4: newer release grabbed but (a) download failed, (b) still downloading in the queue,
    (c) completed but import blocked (in queue). The old torrents stay current."""
    w = MockWorld()
    titles = [("Quiet Orchard", 2018), ("Copper Valley", 2021), ("Night Ferry", 2015)]
    old = {}
    for title, year in titles:
        m = w.add_movie(title, year)
        dotted = title.replace(" ", ".")
        a = w.add_torrent("deluge", f"{dotted}.{year}.720p.WEB-DL-SYNTH", added_at=_ago(w, days=60), label="radarr")
        w.grab("radarr", a, m, at=_ago(w, days=60))
        w.import_("radarr", a, m, at=_ago(w, days=60, minutes=-10), quality="WEBDL-720p")
        old[title] = (m, dotted, year)
    m, dotted, year = old["Quiet Orchard"]
    b = w.add_torrent(
        "deluge",
        f"{dotted}.{year}.1080p.BluRay-SYNTH",
        state="downloading",
        progress=0.1,
        added_at=_ago(w, days=10),
        label="radarr",
    )
    w.grab("radarr", b, m, at=_ago(w, days=10))
    w.fail_download("radarr", b, m, at=_ago(w, days=9))
    m, dotted, year = old["Copper Valley"]
    b = w.add_torrent(
        "deluge",
        f"{dotted}.{year}.1080p.BluRay-SYNTH",
        state="downloading",
        progress=0.45,
        added_at=_ago(w, hours=6),
        label="radarr",
    )
    w.grab("radarr", b, m, at=_ago(w, hours=6))
    w.queue("radarr", b, m, status="downloading")
    m, dotted, year = old["Night Ferry"]
    b = w.add_torrent("deluge", f"{dotted}.{year}.1080p.BluRay-SYNTH", added_at=_ago(w, days=3), label="radarr")
    w.grab("radarr", b, m, at=_ago(w, days=3))
    w.queue("radarr", b, m, status="completed")
    return w


def d12_cross_seed() -> MockWorld:
    """D12: D1 plus a cross-seed of A (different hash and tracker, same files, never grabbed by Radarr)."""
    w = d1_movie_upgrade()
    a = w.clients["deluge"].torrents[0].hash
    w.add_cross_seed("deluge", a, tracker_host="tracker.other-site.example.net", label="cross-seed")
    return w


def _old_import(w: MockWorld, instance: str, h: str) -> tuple[str, int]:
    """(library path, size) that torrent ``h`` was imported to (the file that is now deleted from disk)."""
    for r in w.instances[instance].history:
        if r.event_type == "downloadFolderImported" and r.download_id == h.upper():
            return str(r.data["importedPath"]), int(r.data["size"] or 0)
    raise KeyError(h)


def d17_plex_still_lists_old() -> MockWorld:
    """D17: D1, but Plex has not rescanned yet: it lists the new file AND still the old file from A.
    A must be kept (STILL_IN_MEDIA_SERVER) until Plex drops the old file. Plex paths are in Plex's own
    namespace ("/data/movies" for Radarr's "/media/movies"): configure the path mapping /data/movies ->
    /media/movies, or the check cannot match by path (it may still match by name + size)."""
    w = d1_movie_upgrade()
    a = w.clients["deluge"].torrents[0].hash
    movie = w.instances["radarr"].movies[0].id
    w.plex_sync_from_arr(
        "radarr", prefix=("/media/movies", "/data/movies"), extra_paths={movie: [_old_import(w, "radarr", a)]}
    )
    return w


def d18_plex_only_new() -> MockWorld:
    """D18: D1 with Plex up to date: only the new file is listed, so A can be removed as in D1.
    Same path mapping as D17 (/data/movies -> /media/movies). D20 (Plex down) = this world + a fault on "plex"."""
    w = d1_movie_upgrade()
    w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
    return w


def _inplace_upgrade() -> MockWorld:
    """Radarr movie and Sonarr episode, each upgraded IN PLACE: torrent B's import wrote the same library path as
    torrent A's (naming scheme without a quality token). History: A grab+import (path P, 3 GB, fileId f1), then B
    grab, ``*FileDeleted`` (Upgrade) for f1 and B import (same path P, 6 GB, new fileId f2). Current file = f2 at P."""
    w = MockWorld()
    m = w.add_movie("Quiet Harbor", 2021)
    s = w.add_series("Lantern Street", year=2022)
    (ep,) = w.add_episodes(s, 1, 1)
    movie_path = "/media/movies/Quiet Harbor (2021)/Quiet Harbor (2021).mkv"
    ep_path = "/media/tv/Lantern Street/Season 01/Lantern Street - S01E01.mkv"
    for inst, media, path, stem in (
        ("radarr", m, movie_path, "Quiet.Harbor.2021"),
        ("sonarr", ep, ep_path, "Lantern.Street.S01E01"),
    ):
        a = w.add_torrent("deluge", f"{stem}.720p.WEB-DL-SYNTH.mkv", size=3 * GB, added_at=_ago(w, days=40))
        b = w.add_torrent("deluge", f"{stem}.1080p.BluRay-SYNTH.mkv", size=6 * GB, added_at=_ago(w, days=20))
        w.grab(inst, a, media, at=_ago(w, days=40))
        w.import_(inst, a, media, path=path, size=3 * GB, at=_ago(w, days=40, minutes=-6), quality="WEBDL-720p")
        w.grab(inst, b, media, at=_ago(w, days=20), quality="Bluray-1080p")
        w.import_(inst, b, media, path=path, size=6 * GB, at=_ago(w, days=20, minutes=-30), quality="Bluray-1080p")
    return w


def _plex_inplace(w: MockWorld) -> None:
    w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
    w.plex_sync_from_arr("sonarr", prefix=("/media/tv", "/data/tv"))


def d28_inplace_upgrade_plex_rescanned() -> MockWorld:
    """D28 (SPEC 5.5 R12) in-place upgrade, Plex rescanned: Plex lists path P with the NEW size (6 GB).
    A is superseded and Plex lists
    only B's file, so A must be removable (regression case). Path mappings: /data/movies -> /media/movies,
    /data/tv -> /media/tv."""
    w = _inplace_upgrade()
    _plex_inplace(w)
    return w


def d29_inplace_upgrade_plex_stale() -> MockWorld:
    """D29 (SPEC 5.5 R12) in-place upgrade, Plex NOT rescanned: Plex lists path P with the OLD size (3 GB,
    A's file). A must be kept
    (still in Plex) until Plex rescans. Same mappings as the rescanned variant."""
    w = _inplace_upgrade()
    _plex_inplace(w)
    for srv in w.plex:
        for sec in srv.sections:
            for item in sec.items:
                for media in item.media:
                    for part in media:
                        part.size = 3 * GB
    return w


def d33_inplace_pack_one_not_rescanned() -> MockWorld:
    """D33: season pack P (4 episodes, 2 GB each) fully replaced IN PLACE by singles (same library paths, 3 GB
    each); Plex rescanned 3 episodes (3 GB) but still lists episode 4 with P's size (2 GB): P must be kept.
    Mapping /data/tv -> /media/tv."""
    w = MockWorld()
    s = w.add_series("Copper Moon", year=2023)
    eps = w.add_episodes(s, 1, 4)
    p = w.add_torrent(
        "deluge",
        "Copper.Moon.S01.720p.WEB-DL-SYNTH",
        files=[(f"Copper.Moon.S01E0{n}.720p.mkv", 2 * GB) for n in range(1, 5)],
        added_at=_ago(w, days=50),
    )
    w.grab("sonarr", p, eps, at=_ago(w, days=50))
    paths = {}
    for n, e in enumerate(eps, start=1):
        paths[e] = f"/media/tv/Copper Moon/Season 01/Copper Moon - S01E0{n}.mkv"
        w.import_("sonarr", p, e, path=paths[e], size=2 * GB, at=_ago(w, days=50, minutes=-10), quality="WEBDL-720p")
    for n, e in enumerate(eps, start=1):
        h = w.add_torrent(
            "deluge", f"Copper.Moon.S01E0{n}.1080p.BluRay-SYNTH.mkv", size=3 * GB, added_at=_ago(w, days=10)
        )
        w.grab("sonarr", h, e, at=_ago(w, days=10), quality="Bluray-1080p")
        w.import_("sonarr", h, e, path=paths[e], size=3 * GB, at=_ago(w, days=10, minutes=-20), quality="Bluray-1080p")
    w.plex_sync_from_arr("sonarr", prefix=("/media/tv", "/data/tv"))
    for srv in w.plex:
        for sec in srv.sections:
            for item in sec.items:
                for media in item.media:
                    for part in media:
                        if part.file.endswith("S01E04.mkv"):
                            part.size = 2 * GB
    return w


def demo_small() -> MockWorld:
    """Mixed library for UI work: Sonarr + Radarr + Deluge, with torrents that end up in every status
    (eligible, waiting for grace / seed time / ratio, kept for several reasons, cross-seed, excluded label),
    a Plex server listing the library (plus one stale file), and a few qBittorrent and Transmission torrents
    so those client pages have data."""
    w = MockWorld()

    # --- Radarr
    def movie_upgrade(
        title: str,
        year: int,
        *,
        old_days: float,
        new_days: float,
        ratio: float = 1.5,
        seed_days: float | None = None,
        label: str = "radarr",
        tracker: str = "tracker.example.org",
    ):
        m = w.add_movie(title, year)
        dotted = title.replace(" ", ".")
        a = w.add_torrent(
            "deluge",
            f"{dotted}.{year}.720p.WEB-DL-SYNTH",
            size=4 * GB,
            added_at=_ago(w, days=old_days),
            label=label,
            ratio=ratio,
            seeding_time=timedelta(days=seed_days) if seed_days is not None else None,
            trackers=[f"https://{tracker}/0123456789abcdef0123456789abcdef/announce"],
        )
        w.grab("radarr", a, m, at=_ago(w, days=old_days))
        w.import_("radarr", a, m, at=_ago(w, days=old_days, minutes=-8), quality="WEBDL-720p")
        b = w.add_torrent(
            "deluge",
            f"{dotted}.{year}.2160p.BluRay.REMUX-SYNTH",
            size=40 * GB,
            added_at=_ago(w, days=new_days),
            label="radarr",
            ratio=0.2,
        )
        w.grab("radarr", b, m, at=_ago(w, days=new_days), quality="Remux-2160p")
        w.import_("radarr", b, m, at=_ago(w, days=new_days, minutes=-40), quality="Remux-2160p")
        return m, a, b

    movie_upgrade("Paper Lanterns", 2019, old_days=90, new_days=30)  # eligible
    movie_upgrade("Silver Harbor", 2022, old_days=60, new_days=1)  # waiting: grace (96 h)
    movie_upgrade("Glass Meadow", 2021, old_days=8, new_days=6, ratio=0.4, seed_days=8)  # waiting: seed/ratio
    _, a, _ = movie_upgrade("Long Winter", 2017, old_days=120, new_days=40)  # eligible + cross-seed
    w.add_cross_seed("deluge", a, tracker_host="tracker.other-site.example.net")
    movie_upgrade("Keep Me", 2016, old_days=100, new_days=50, label="keep")  # excluded label (if configured)
    movie_upgrade(
        "Strict Tracker",
        2020,
        old_days=20,
        new_days=12,
        ratio=0.8,
        seed_days=20,
        tracker="private.strict-tracker.example.com",
    )  # tracker-specific rule
    # still current / never imported / in queue / incomplete
    m = w.add_movie("Only Copy", 2023)
    a = w.add_torrent("deluge", "Only.Copy.2023.1080p.WEB-DL-SYNTH", added_at=_ago(w, days=70), label="radarr")
    w.grab("radarr", a, m, at=_ago(w, days=70))
    w.import_("radarr", a, m, at=_ago(w, days=70, minutes=-5))
    m = w.add_movie("Blocked Import", 2024)
    a = w.add_torrent("deluge", "Blocked.Import.2024.1080p.WEB-DL-SYNTH", added_at=_ago(w, days=5), label="radarr")
    w.grab("radarr", a, m, at=_ago(w, days=5))
    w.queue("radarr", a, m, status="completed")
    m = w.add_movie("Still Downloading", 2025)
    a = w.add_torrent(
        "deluge",
        "Still.Downloading.2025.2160p.WEB-DL-SYNTH",
        state="downloading",
        progress=0.62,
        added_at=_ago(w, hours=3),
        label="radarr",
    )
    w.grab("radarr", a, m, at=_ago(w, hours=3))
    w.queue("radarr", a, m)
    w.add_torrent("deluge", "Linux.Distro.Netinst.iso", size=700_000_000, added_at=_ago(w, days=200), label=None)
    # --- Sonarr: season pack partly upgraded (current) + fully upgraded pack (superseded)
    s = w.add_series("Harbor Lights", year=2024)
    eps = w.add_episodes(s, 1, 6)
    p = w.add_torrent(
        "deluge",
        "Harbor.Lights.S01.720p.WEB-DL-SYNTH",
        files=[(f"Harbor.Lights.S01E{n:02d}.720p-SYNTH.mkv", 900_000_000) for n in range(1, 7)],
        added_at=_ago(w, days=80),
        label="tv-sonarr",
        ratio=3.0,
    )
    w.grab("sonarr", p, eps, at=_ago(w, days=80))
    for e in eps:
        w.import_("sonarr", p, e, at=_ago(w, days=80, minutes=-12), quality="WEBDL-720p")
    for n, e in enumerate(eps[:5], start=1):
        t = w.add_torrent(
            "deluge",
            f"Harbor.Lights.S01E{n:02d}.1080p.WEB-DL-SYNTH.mkv",
            size=2 * GB,
            added_at=_ago(w, days=40 - n),
            label="tv-sonarr",
        )
        w.grab("sonarr", t, e, at=_ago(w, days=40 - n))
        w.import_("sonarr", t, e, at=_ago(w, days=40 - n, minutes=-10))
    s2 = w.add_series("Tidal Station", year=2022)
    eps2 = w.add_episodes(s2, 2, 4)
    p2 = w.add_torrent(
        "deluge",
        "Tidal.Station.S02.1080p.HDTV-SYNTH",
        files=[(f"Tidal.Station.S02E{n:02d}.1080p.HDTV-SYNTH.mkv", 1_500_000_000) for n in range(1, 5)],
        added_at=_ago(w, days=150),
        label="tv-sonarr",
        ratio=1.1,
    )
    w.grab("sonarr", p2, eps2, at=_ago(w, days=150))
    for e in eps2:
        w.import_("sonarr", p2, e, at=_ago(w, days=150, minutes=-15), quality="HDTV-1080p")
    p3 = w.add_torrent(
        "deluge",
        "Tidal.Station.S02.2160p.WEB-DL-SYNTH",
        files=[(f"Tidal.Station.S02E{n:02d}.2160p.WEB-DL-SYNTH.mkv", 6 * GB) for n in range(1, 5)],
        added_at=_ago(w, days=25),
        label="tv-sonarr",
        ratio=0.5,
    )
    w.grab("sonarr", p3, eps2, at=_ago(w, days=25))
    for e in eps2:
        w.import_("sonarr", p3, e, at=_ago(w, days=25, minutes=-30), quality="WEBDL-2160p")
    # renamed after import (D7) and multi-episode file (D15)
    s3 = w.add_series("Lantern Road", year=2020)
    e1, e2 = w.add_episodes(s3, 1, 2)
    a = w.add_torrent("deluge", "Lantern.Road.S01E01E02.720p.HDTV-SYNTH.mkv", added_at=_ago(w, days=200))
    w.grab("sonarr", a, [e1, e2], at=_ago(w, days=200))
    w.import_("sonarr", a, [e1, e2], at=_ago(w, days=200, minutes=-5), quality="HDTV-720p")
    b = w.add_torrent("deluge", "Lantern.Road.S01E01E02.1080p.WEB-DL-SYNTH.mkv", added_at=_ago(w, days=100))
    w.grab("sonarr", b, [e1, e2], at=_ago(w, days=100))
    w.import_("sonarr", b, [e1, e2], at=_ago(w, days=100, minutes=-5))
    w.rename(
        "sonarr",
        e1,
        "/media/tv/Lantern Road/Season 1/Lantern Road - S01E01-E02 - Pilot WEBDL-1080p.mkv",
        at=_ago(w, days=90),
    )
    # --- Plex lists every current file (same paths as the arrs) plus one stale entry for "Silver Harbor"
    silver = next(m for m in w.instances["radarr"].movies if m.title == "Silver Harbor")
    old_silver = next(t.hash for t in w.clients["deluge"].torrents if t.name.startswith("Silver.Harbor.2022.720p"))
    w.plex_sync_from_arr("radarr", extra_paths={silver.id: [_old_import(w, "radarr", old_silver)]})
    w.plex_sync_from_arr("sonarr")
    # --- other clients (not grabbed by any arr in this demo)
    w.add_torrent(
        "qbittorrent",
        "Community.Dataset.2025.tar",
        size=12 * GB,
        label="misc",
        tags=["manual"],
        added_at=_ago(w, days=30),
    )
    w.add_torrent(
        "transmission", "Open.Movie.Project.2008.1080p.mkv", size=900_000_000, tags=["open"], added_at=_ago(w, days=400)
    )
    return w


SCENARIOS: dict[str, Callable[[], MockWorld]] = {
    "d1_movie_upgrade": d1_movie_upgrade,
    "d2_season_pack": d2_season_pack,
    "d4_replacement_not_imported": d4_replacement_not_imported,
    "d12_cross_seed": d12_cross_seed,
    "d17_plex_still_lists_old": d17_plex_still_lists_old,
    "d18_plex_only_new": d18_plex_only_new,
    "d28_inplace_upgrade_plex_rescanned": d28_inplace_upgrade_plex_rescanned,
    "d29_inplace_upgrade_plex_stale": d29_inplace_upgrade_plex_stale,
    "d33_inplace_pack_one_not_rescanned": d33_inplace_pack_one_not_rescanned,
    "demo_small": demo_small,
    **CROSS_SEED_SCENARIOS,
    **SAFETY_SCENARIOS,
}


# Built on demand only, no JSON file (demo ~1.5 MB, scale ~49k history records): ``--scenario demo|scale``.
# demo = the realistic walk-through world (worlds.py); deterministic.
BUILD_ONLY: dict[str, Callable[[], MockWorld]] = {"demo": worlds.owner, "scale": worlds.scale}


def write_all(directory: Path = DIR) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for name, build in SCENARIOS.items():
        path = directory / f"{name}.json"
        build().save(path)
        out.append(path)
    return out


if __name__ == "__main__":
    for p in write_all(Path(sys.argv[1]) if len(sys.argv) > 1 else DIR):
        print(p)
