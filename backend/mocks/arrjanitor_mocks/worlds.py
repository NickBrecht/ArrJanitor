"""Realistic demo world and a large-library scale world (first written as docker/dev/demo_world.py; now the
built-in scenarios ``demo`` and ``scale``).

    python -m arrjanitor_mocks --scenario demo    # owner(): a few hundred torrents, every candidate status
    python -m arrjanitor_mocks --scenario scale   # scale(): ~3,700 torrents / ~49k history / 21k Plex items

``owner`` is built with the world builder, so every record is what the mocks' own scenarios produce.
``scale`` writes the same record shapes directly (the builder's lookups are linear and would take hours at
50k history records). Both are deterministic. Dates are relative to the world anchor; the mock CLI rebases them
to "now" at start.

Paths: Sonarr/Radarr see /media/tv and /media/movies; Plex sees /data/tv and /data/movies (path mappings
/data/movies -> /media/movies and /data/tv -> /media/tv). Deluge saves to /downloads/complete, qBittorrent to
/data/torrents/complete (another container, another mount point).
"""

from __future__ import annotations

import hashlib
import random
from datetime import timedelta

from .world import (
    Episode,
    HistoryRecord,
    LibraryFile,
    MockWorld,
    PlexItem,
    PlexPart,
    Series,
    Torrent,
    TorrentFile,
)

GB = 1_000_000_000
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
QBIT_SAVE = "/data/torrents/complete"
PRIVATE = "tracker.privatehd.example"  # gets its own rule in the demo walk-through (30 days AND ratio 2.0)
PUBLIC = "tracker.example.org"
OTHER = "announce.opentracker.example"
PLEX_PREFIX = {"/media/movies": "/data/movies", "/media/tv": "/data/tv"}

TITLES = [
    "Amber",
    "Coast",
    "Arctic",
    "Ballad",
    "Brass",
    "Harbor",
    "Cinder",
    "Vale",
    "Copper",
    "Moon",
    "Crimson",
    "Tide",
    "Dust",
    "Signal",
    "Echo",
    "Lane",
    "Ember",
    "Falls",
    "Fable",
    "Point",
    "Glass",
    "River",
    "Granite",
    "Hollow",
    "Harbor",
    "Lights",
    "Hidden",
    "Orchard",
    "Iron",
    "Garden",
    "Juniper",
    "Road",
    "Kestrel",
    "Night",
    "Lantern",
    "Bay",
    "Linen",
    "Sky",
    "Marble",
    "Hill",
    "Midnight",
    "Ferry",
    "Northern",
    "Gate",
    "Oak",
    "Street",
    "Paper",
    "Crown",
    "Quiet",
    "Meadow",
    "Raven",
    "Pier",
    "Salt",
    "Road",
    "Silver",
    "Field",
    "Stone",
    "Circle",
    "Summer",
    "Static",
    "Tidal",
    "Grove",
    "Umber",
    "Lake",
    "Velvet",
    "Storm",
    "Willow",
    "Creek",
    "Winter",
    "Pass",
]


def _title(i: int) -> str:
    return f"{TITLES[i % len(TITLES)]} {TITLES[(i * 7 + 3) % len(TITLES)]}"


def _tracker(host: str, seed: str) -> str:
    key = hashlib.sha256(f"pk:{host}:{seed}".encode()).hexdigest()[:32]
    return f"https://{host}/{key}/announce"


def _sync_plex(w: MockWorld, stale: dict[int, list[tuple[str, int]]]) -> None:
    w.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"), extra_paths=stale)
    w.plex_sync_from_arr("sonarr", prefix=("/media/tv", "/data/tv"))


# ------------------------------------------------------------------------------------------------ owner
def owner() -> MockWorld:
    rnd = random.Random(42)  # noqa: S311 - deterministic test data
    w = MockWorld()
    now = w.anchor
    w.add_client("deluge", "deluge")
    w.add_client("qbittorrent", "qbittorrent")
    w.add_plex()
    stale: dict[int, list[tuple[str, int]]] = {}

    def torrent(
        client: str,
        name: str,
        *,
        size: int,
        age: timedelta,
        host: str,
        label: str,
        ratio: float,
        seeding: timedelta | None = None,
        files: list[tuple[str, int]] | None = None,
    ) -> str:
        return w.add_torrent(
            client,
            name,
            size=size,
            files=files,
            added_at=now - age,
            ratio=ratio,
            seeding_time=seeding,
            trackers=[_tracker(host, name)],
            label=label,
            save_path=QBIT_SAVE if client == "qbittorrent" else "/downloads/complete",
        )

    # --- Radarr: 120 movies, half upgraded, in five flavours
    for i in range(120):
        title, year = _title(i), 1990 + i % 34
        dotted = title.replace(" ", ".")
        m = w.add_movie(title, year)
        client = "qbittorrent" if i % 4 == 3 else "deluge"
        host = PRIVATE if i % 5 == 0 else PUBLIC
        flavour = i % 10  # 0-4 upgraded (different reasons), 5-9 only copy
        old_age = timedelta(days=40 + rnd.randint(0, 200))
        a = torrent(
            client,
            f"{dotted}.{year}.1080p.WEB-DL-GRP",
            size=rnd.randint(3, 9) * GB,
            age=old_age,
            host=host,
            label="radarr",
            ratio=round(rnd.uniform(0.1, 0.9), 2),
        )
        w.grab("radarr", a, m, at=now - old_age)
        w.import_("radarr", a, m, at=now - old_age + HOUR)
        if flavour >= 5:
            continue
        if flavour == 0:  # replaced 1-2 days ago: waiting for the 96 h grace period
            new_age = timedelta(hours=rnd.randint(20, 60))
        elif flavour == 1:  # added a week ago and already replaced: waiting for 14 days of seed time
            new_age = 4 * DAY
            w.torrent(client, a).seeding_time_s = int((6 * DAY).total_seconds())
            w.torrent(client, a).ratio = 0.2
        else:
            new_age = timedelta(days=rnd.randint(8, 30))
        b = torrent(
            client,
            f"{dotted}.{year}.2160p.BluRay.REMUX-GRP",
            size=rnd.randint(30, 60) * GB,
            age=new_age,
            host=host,
            label="radarr",
            ratio=0.05,
        )
        w.grab("radarr", b, m, at=now - new_age)
        new_file = w.import_("radarr", b, m, at=now - new_age + HOUR)
        del new_file
        if flavour == 3 and i < 60:  # Plex has not rescanned / still has the old file in its trash
            for r in w.instances["radarr"].history:
                if r.event_type == "downloadFolderImported" and r.download_id == a.upper():
                    stale[m] = [(str(r.data["importedPath"]), int(r.data["size"] or 0))]
        if flavour == 4 and i < 50:  # cross-seed of the old copy in the *other* client (other mount point)
            other = "deluge" if client == "qbittorrent" else "qbittorrent"
            xs = w.add_cross_seed(other, a, source_client=client, tracker_host=OTHER, label="cross-seed")
            w.torrent(other, xs).save_path = QBIT_SAVE if other == "qbittorrent" else "/downloads/complete"
        if flavour == 2 and i in (2, 12):  # cross-seed in the same client
            w.add_cross_seed(client, a, tracker_host=OTHER, label="cross-seed")

    # --- Sonarr: 18 series with a 10-episode season pack each
    for s in range(18):
        title = _title(200 + s)
        dotted = title.replace(" ", ".")
        sid = w.add_series(title)
        eps = w.add_episodes(sid, 1, 10)
        files = [(f"{dotted}.S01E{n:02d}.1080p.WEB-DL.mkv", 1_500_000_000) for n in range(1, 11)]
        pack_age = timedelta(days=60 + s * 5)
        host = PRIVATE if s % 3 == 0 else PUBLIC
        p = torrent(
            "deluge",
            f"{dotted}.S01.1080p.WEB-DL-PACK",
            size=0,
            files=files,
            age=pack_age,
            host=host,
            label="sonarr",
            ratio=round(rnd.uniform(0.2, 0.9), 2),
        )
        w.grab("sonarr", p, eps, at=now - pack_age)
        for e in eps:
            w.import_("sonarr", p, e, at=now - pack_age + HOUR)
        replaced = 10 if s % 3 == 0 else (6 if s % 3 == 1 else 0)  # fully / partly / not replaced
        for n, e in enumerate(eps[:replaced], start=1):
            age = timedelta(days=20 - n)
            client = "qbittorrent" if n % 3 == 0 else "deluge"
            h = torrent(
                client,
                f"{dotted}.S01E{n:02d}.2160p.WEB-DL-SINGLE",
                size=4 * GB,
                age=age,
                host=PUBLIC,
                label="sonarr",
                ratio=0.1,
            )
            w.grab("sonarr", h, e, at=now - age)
            # s % 6 == 0: the upgrade lands on the same file name (naming scheme without quality, an in-place
            # upgrade); otherwise the new file name carries the new quality.
            w.import_("sonarr", h, e, at=now - age + HOUR, quality="WEBDL-1080p" if s % 6 == 0 else "WEBDL-2160p")

    # --- not grabbed by any arr: manual adds and other labels
    for i in range(45):
        client = "qbittorrent" if i % 3 == 0 else "deluge"
        torrent(
            client,
            f"Linux.Distro.{i:02d}.netinst.iso",
            size=rnd.randint(1, 4) * GB,
            age=timedelta(days=rnd.randint(1, 300)),
            host=OTHER,
            label="manual" if i % 2 else "lidarr",
            ratio=round(rnd.uniform(0.0, 5.0), 2),
        )
    _sync_plex(w, stale)
    return w


# ------------------------------------------------------------------------------------------------ scale
def scale() -> MockWorld:
    """Owner scale: one Deluge with ~3,700 torrents, Sonarr with ~49k history records, Plex with 21k items."""
    w = MockWorld()
    now = w.anchor
    son = w.add_instance("sonarr", "sonarr")
    deluge = w.add_client("deluge", "deluge")
    plex = w.add_plex()
    ids = {"hist": 1000, "file": 5000, "ep": 1}

    def hist(event: str, at, h: str | None, ep: Episode, data: dict[str, str | None], title: str) -> None:
        ids["hist"] += 1
        son.history.append(
            HistoryRecord(
                id=ids["hist"],
                event_type=event,
                date=at,
                source_title=title,
                download_id=h.upper() if h else None,
                episode_id=ep.id,
                series_id=ep.series_id,
                data=data,
            )
        )

    def new_file(ep: Episode, series: Series, at, size: int, q: str) -> LibraryFile:
        ids["file"] += 1
        f = LibraryFile(
            id=ids["file"],
            path=f"{series.path}/Season {ep.season}/{series.title} - "
            f"S{ep.season:02d}E{ep.episode:02d} - {ep.title} {q}.mkv",
            size=size,
            date_added=at,
            quality=q,
            series_id=series.id,
            season=ep.season,
        )
        son.files.append(f)
        return f

    def imp(h: str | None, ep: Episode, series: Series, at, size: int, q: str, title: str) -> LibraryFile:
        if ep.file_id:
            hist("episodeFileDeleted", at - timedelta(seconds=1), None, ep, {"reason": "Upgrade"}, title)
        f = new_file(ep, series, at, size, q)
        hist(
            "downloadFolderImported",
            at,
            h,
            ep,
            {
                "fileId": str(f.id),
                "importedPath": f.path,
                "droppedPath": f"/downloads/complete/{title}/{f.path.rsplit('/', 1)[-1]}",
                "size": str(size),
            },
            title,
        )
        ep.file_id = f.id
        return f

    def grab(h: str, ep: Episode, at, title: str) -> None:
        hist("grabbed", at, h, ep, {"downloadClient": "Deluge", "torrentInfoHash": h.upper(), "size": "1"}, title)

    def add_torrent(name: str, files: list[tuple[str, int]], age: timedelta, ratio: float) -> str:
        h = hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest()
        deluge.torrents.append(
            Torrent(
                hash=h,
                name=name,
                save_path="/downloads/complete",
                files=[TorrentFile(path=p, size=s) for p, s in files],
                added_at=now - age,
                completed_at=now - age + HOUR,
                seeding_time_s=int((age - HOUR).total_seconds()),
                ratio=ratio,
                trackers=[_tracker(PUBLIC if len(name) % 2 else PRIVATE, name)],
                label="sonarr",
            )
        )
        return h

    n_series, seasons, per = 250, 4, 10  # 10,000 episodes in 1,000 season packs
    for s in range(1, n_series + 1):
        title = f"{_title(s)} {s}"
        series = Series(id=s, title=title, path=f"/media/tv/{title}")
        son.series.append(series)
        for season in range(1, seasons + 1):
            eps = []
            for e in range(1, per + 1):
                ep = Episode(id=ids["ep"], series_id=s, season=season, episode=e, title=f"Episode {e}")
                ids["ep"] += 1
                son.episodes.append(ep)
                eps.append(ep)
            dotted = title.replace(" ", ".")
            base = now - timedelta(days=400 - season * 60)
            # an older release of every episode, long removed from the client (history only)
            for ep in eps[: int(per * 0.7)]:
                old_h = hashlib.sha1(f"old:{ep.id}".encode(), usedforsecurity=False).hexdigest()
                grab(old_h, ep, base - 30 * DAY, f"{dotted}.S{season:02d}E{ep.episode:02d}.720p.HDTV")
                imp(old_h, ep, series, base - 30 * DAY + HOUR, 700_000_000, "HDTV-720p", f"{dotted}.720p")
            pname = f"{dotted}.S{season:02d}.1080p.WEB-DL-PACK"
            p = add_torrent(
                pname,
                [(f"{pname}/{dotted}.S{season:02d}E{e:02d}.mkv", 1_500_000_000) for e in range(1, per + 1)],
                now - base,
                1.3,
            )
            for ep in eps:
                grab(p, ep, base, pname)
            for ep in eps:
                imp(p, ep, series, base + HOUR, 1_500_000_000, "WEBDL-1080p", pname)
            # Series 1-10: every episode later upgraded by a single (40 fully replaced packs -> candidates).
            # Others: 2-3 episodes per pack upgraded (pack still current).
            # Singles stop at 3,600 torrents (packs continue: ~3,700).
            k = per if s <= 10 else (3 if (s + season) % 3 else 2)
            for ep in eps[:k]:
                if len(deluge.torrents) >= 3600:
                    break
                sname = f"{dotted}.S{season:02d}E{ep.episode:02d}.2160p.WEB-DL-SINGLE"
                at = base + timedelta(days=20 + ep.episode)
                h = add_torrent(sname, [(f"{sname}.mkv", 4 * GB)], now - at, 0.4)
                grab(h, ep, at, sname)
                imp(h, ep, series, at + HOUR, 4 * GB, "WEBDL-2160p", sname)
    # Plex: every current episode file, plus ~11k movies it serves that no arr manages
    files_by_id = {f.id: f for f in son.files}
    series_by_id = {s.id: s for s in son.series}
    tv = plex.section("TV Shows")
    movies = plex.section("Movies")
    key = 50000
    for ep in son.episodes:
        f = files_by_id[ep.file_id]
        key += 1
        tv.items.append(
            PlexItem(
                rating_key=key,
                type="episode",
                title=ep.title,
                grandparent_title=series_by_id[ep.series_id].title,
                parent_index=ep.season,
                index=ep.episode,
                media=[[PlexPart(file=f.path.replace("/media/tv", "/data/tv", 1), size=f.size)]],
            )
        )
    for i in range(11_000):
        key += 1
        t = f"{_title(i)} Archive {i}"
        movies.items.append(
            PlexItem(
                rating_key=key,
                type="movie",
                title=t,
                year=1950 + i % 70,
                media=[[PlexPart(file=f"/data/movies/{t}/{t}.mkv", size=5 * GB)]],
            )
        )
    return w
