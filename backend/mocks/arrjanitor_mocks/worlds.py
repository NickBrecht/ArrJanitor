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
    LINK_DIR,
    QBIT_LINK_DIR,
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
    first_copy: dict[int, tuple[str, str]] = {}  # movie index -> (client, hash of its first torrent)
    packs: dict[int, str] = {}  # series index -> season pack hash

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
        first_copy[i] = (client, a)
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
        packs[s] = p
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
    _link_dir_cross_seeds(w, first_copy, packs)
    _sync_plex(w, stale)
    return w


def _link_dir_cross_seeds(w: MockWorld, first_copy: dict[int, tuple[str, str]], packs: dict[int, str]) -> None:
    """Cross-seeds injected into link folders by a cross-seed tool (other trackers, label cross-seed, no arr
    history), one per outcome with clean_cross_seeds on."""
    now = w.anchor

    def xseed(client: str, of: tuple[str, str], tracker: str, host: str, **kw: object) -> str:
        src_client, h = of
        base = QBIT_LINK_DIR if client == "qbittorrent" else LINK_DIR
        return w.add_cross_seed(
            client,
            h,
            source_client=src_client,
            tracker_host=host,
            save_path=f"{base}/{tracker}",
            tags=["cross-seed"] if client == "qbittorrent" else None,
            **kw,  # type: ignore[arg-type]
        )

    old_movie = w.torrent(*first_copy[22])  # upgraded movie (flavour 2): superseded, eligible
    # candidate: seeded since shortly after the original
    xseed(
        "deluge", first_copy[22], "TrackerB", "tracker-b.example.net", added_at=old_movie.added_at + 3 * HOUR, ratio=1.1
    )
    # waiting on its own rule: the private tracker's rule (30 days AND ratio 2.0) is not met yet
    xseed("deluge", first_copy[32], "PrivateHD", PRIVATE, added_at=now - 5 * DAY, ratio=0.4)
    # kept: the parent is the only copy of its movie (still current); cross-client, in qBittorrent
    xseed("qbittorrent", first_copy[7], "TrackerB", "tracker-b.example.net", added_at=now - 20 * DAY, ratio=0.9)
    # candidate with many files: a fully replaced season pack (series 6)
    xseed("deluge", ("deluge", packs[6]), "TrackerC", "tracker-c.example.com", added_at=now - 60 * DAY, ratio=2.2)
    # kept, unmatched: TrackerC's version of a fully replaced pack (series 3) has two extra episodes
    dotted = w.torrent("deluge", packs[3]).name.split(".S01.")[0]
    xseed(
        "deluge",
        ("deluge", packs[3]),
        "TrackerC",
        "tracker-c.example.com",
        name=f"{dotted}.S01.1080p.WEB-DL.COMPLETE",
        extra_files=[(f"{dotted}.S01E{n:02d}.1080p.WEB-DL.mkv", 1_512_345_678) for n in (11, 12)],
        added_at=now - 50 * DAY,
        ratio=1.7,
    )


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

    def add_torrent(
        name: str,
        files: list[tuple[str, int]],
        age: timedelta,
        ratio: float,
        *,
        h: str | None = None,
        label: str | None = "sonarr",
        save_path: str = "/downloads/complete",
        host: str | None = None,
    ) -> str:
        h = h or hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest()
        deluge.torrents.append(
            Torrent(
                hash=h,
                name=name,
                save_path=save_path,
                files=[TorrentFile(path=p, size=s) for p, s in files],
                added_at=now - age,
                completed_at=now - age + HOUR,
                seeding_time_s=int((age - HOUR).total_seconds()),
                ratio=ratio,
                uploaded=int(sum(s for _, s in files) * ratio),
                trackers=[_tracker(host or (PUBLIC if len(name) % 2 else PRIVATE), name)],
                label=label,
            )
        )
        return h

    packs: list[tuple[int, str]] = []  # (series number, pack hash)
    singles: list[str] = []  # single-episode torrents still in the client
    in_history = 0  # torrents Sonarr grabbed (all in history; only some still in the client)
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
            packs.append((s, p))
            in_history += 1
            for ep in eps:
                grab(p, ep, base, pname)
            for ep in eps:
                imp(p, ep, series, base + HOUR, 1_500_000_000, "WEBDL-1080p", pname)
            # Series 1-10: every episode later upgraded by a single (40 fully replaced packs -> candidates).
            # Others: 2-3 episodes per pack upgraded (pack still current).
            # Singles stop at 3,600 grabbed torrents (packs continue: ~3,700 in history). Still in the client: every
            # pack, the singles of series 1-10 and the first 100 others (removed after seeding, history only).
            k = per if s <= 10 else (3 if (s + season) % 3 else 2)
            for ep in eps[:k]:
                if in_history >= 3600:
                    break
                in_history += 1
                sname = f"{dotted}.S{season:02d}E{ep.episode:02d}.2160p.WEB-DL-SINGLE"
                at = base + timedelta(days=20 + ep.episode)
                if s <= 10 or len(singles) < 500:
                    h = add_torrent(sname, [(f"{sname}.mkv", 4 * GB)], now - at, 0.4)
                    singles.append(h)
                else:
                    h = hashlib.sha1(sname.encode(), usedforsecurity=False).hexdigest()
                grab(h, ep, at, sname)
                imp(h, ep, series, at + HOUR, 4 * GB, "WEBDL-2160p", sname)
    _scale_not_grabbed(add_torrent, deluge, packs, singles)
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


# Owner shape: ~60 % of the client's torrents were not grabbed by an arr (3,633 torrents, 2,198 not grabbed).
SCALE_CROSS_SEEDS = 350
SCALE_OTHERS = {"music": 700, "audiobooks": 300, "ebooks": 400, "video": 300, "software": 150}


def _scale_not_grabbed(add_torrent, deluge, packs: list[tuple[int, str]], singles: list[str]) -> None:  # noqa: ANN001
    """Not-grabbed torrents for the scale world: ~350 cross-seeds of grabbed torrents in link folders (packs of
    series 1-10 are superseded, the rest current) and ~1,850 others with realistic file lists that match nothing
    (music, audiobooks, ebooks, unmanaged video, software)."""
    by_hash = {t.hash: t for t in deluge.torrents}
    trackers = [("TrackerB", "tracker-b.example.net"), ("TrackerC", "tracker-c.example.com")]
    sources = [h for s, h in packs if s <= 10]  # 40 superseded packs: one cross-seed each, 20 of them two
    sources += [h for s, h in packs if s <= 10][:20]
    sources += [h for s, h in packs if s > 10][:200]  # current packs
    sources += singles[: SCALE_CROSS_SEEDS - len(sources)]
    first: dict[str, int] = {}
    for n, h in enumerate(sources):
        src = by_hash[h]
        i0 = first.setdefault(h, n)
        tname, host = trackers[(i0 + (n != i0)) % 2]  # a second cross-seed of the same torrent: the other tracker
        age = timedelta(days=5 + (n * 37) % 300)
        add_torrent(
            src.name,
            [(f.path, f.size) for f in src.files],
            age,
            round(0.2 + (n * 13 % 40) / 10, 2),
            h=hashlib.sha1(f"xseed:{tname}:{h}".encode(), usedforsecurity=False).hexdigest(),
            label="cross-seed",
            save_path=f"{LINK_DIR}/{tname}",
            host=host,
        )
    n = 0
    for kind, count in SCALE_OTHERS.items():
        for i in range(count):
            n += 1
            name = f"{_title(i)} {kind.title()} {i:04d}".replace(" ", ".")
            if kind == "music":
                files = [
                    (f"{name}/{t:02d} - Track {t:02d}.flac", 25_000_000 + (i * 7919 + t * 104729) % 20_000_000)
                    for t in range(1, 13)
                ] + [(f"{name}/cover.jpg", 350_000)]
            elif kind == "audiobooks":
                files = [
                    (f"{name}/Part {t:02d}.mp3", 28_000_000 + (i * 6151 + t * 3571) % 9_000_000) for t in range(1, 21)
                ]
            elif kind == "ebooks":
                files = [(f"{name}/{name}.epub", 600_000 + (i * 4099) % 4_000_000)]
            elif kind == "video":
                files = [(f"{name}.1080p.mkv", 4 * GB + (i * 1_000_003) % GB)]
            else:
                files = [(f"{name}.iso", 700_000_000 + (i * 999_983) % (3 * GB))]
            add_torrent(
                name,
                files,
                timedelta(days=1 + (n * 53) % 700),
                round((n * 17 % 50) / 10, 2),
                h=hashlib.sha1(f"other:{kind}:{i}".encode(), usedforsecurity=False).hexdigest(),
                label={"music": "lidarr", "audiobooks": "audiobooks", "ebooks": "books"}.get(kind),
                host=("tracker-music.example.org" if kind == "music" else OTHER),
            )
