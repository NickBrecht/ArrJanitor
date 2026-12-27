"""World builders for the starred SPEC 5.3 cases (D1, D2, D4, D12), built with the Integrations world builder.

Times are relative to ``world.anchor``; the harness rebases the world to "now" before starting the mocks, so
ages (seed time, grace since replacement) are what they say here. Default rule: grace 96 h, 14 d seed time OR
ratio 1.0, remove with data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


@dataclass
class Built:
    world: Any
    h: dict[str, str] = field(default_factory=dict)  # role -> lowercase hash
    media: dict[str, int] = field(default_factory=dict)


def upgraded_movie(
    b: Built, title: str, year: int, key: str, *, old_age: timedelta = 30 * DAY, replaced_age: timedelta = 10 * DAY
) -> None:
    """D1 core: A grabbed+imported long ago, B grabbed+imported ``replaced_age`` ago; current file is B's."""
    w, now = b.world, b.world.anchor
    m = w.add_movie(title, year)
    a = w.add_torrent("deluge", f"{title}.{year}.1080p.WEB-DL-GRPA", added_at=now - old_age, ratio=1.5)
    w.grab("radarr", a, m, at=now - old_age)
    w.import_("radarr", a, m, at=now - old_age + HOUR)
    bh = w.add_torrent("deluge", f"{title}.{year}.2160p.BluRay-GRPB", added_at=now - replaced_age, ratio=0.2)
    w.grab("radarr", bh, m, at=now - replaced_age)
    w.import_("radarr", bh, m, at=now - replaced_age + HOUR)
    b.h[f"{key}_old"], b.h[f"{key}_new"], b.media[key] = a, bh, m


def d1(world_cls: Any) -> Built:
    b = Built(world_cls())
    upgraded_movie(b, "Dune", 2021, "dune")
    return b


def d2(world_cls: Any) -> Built:
    """Season pack P (10 eps); 9 episodes upgraded by single-episode torrents, episode 10 still from P."""
    b = Built(world_cls())
    w, now = b.world, b.world.anchor
    sid = w.add_series("Show")
    eps = w.add_episodes(sid, 1, 10)
    files = [(f"Show.S01E{n:02d}.1080p.mkv", 1_000_000_000) for n in range(1, 11)]
    p = w.add_torrent("deluge", "Show.S01.1080p.WEB-DL-PACK", files=files, added_at=now - 40 * DAY, ratio=2.0)
    w.grab("sonarr", p, eps, at=now - 40 * DAY)
    for e in eps:
        w.import_("sonarr", p, e, at=now - 40 * DAY + HOUR)
    for n, e in enumerate(eps[:9], start=1):
        s = w.add_torrent("deluge", f"Show.S01E{n:02d}.2160p.WEB-DL-SINGLE", added_at=now - 20 * DAY)
        w.grab("sonarr", s, e, at=now - 20 * DAY + n * HOUR)
        w.import_("sonarr", s, e, at=now - 20 * DAY + n * HOUR + timedelta(minutes=5))
        b.h[f"single{n}"] = s
    b.h["pack"] = p
    return b


def d4(world_cls: Any) -> Built:
    """Newer release grabbed but (a) download failed, (b) still in the arr queue, (c) completed, never imported."""
    b = Built(world_cls())
    w, now = b.world, b.world.anchor
    for key, title in (("failed", "Alien"), ("queued", "Brazil"), ("blocked", "Casablanca")):
        m = w.add_movie(title, 1980)
        a = w.add_torrent("deluge", f"{title}.1980.1080p-OLD", added_at=now - 30 * DAY, ratio=3.0)
        w.grab("radarr", a, m, at=now - 30 * DAY)
        w.import_("radarr", a, m, at=now - 30 * DAY + HOUR)
        if key == "queued":
            n = w.add_torrent(
                "deluge", f"{title}.1980.2160p-NEW", added_at=now - 2 * HOUR, state="downloading", progress=0.4
            )
            w.grab("radarr", n, m, at=now - 2 * HOUR)
            w.queue("radarr", n, m)
        else:
            n = w.add_torrent("deluge", f"{title}.1980.2160p-NEW", added_at=now - 10 * DAY)
            w.grab("radarr", n, m, at=now - 10 * DAY)
            if key == "failed":
                w.fail_download("radarr", n, m, at=now - 10 * DAY + HOUR)
            else:
                w.ignore_download("radarr", n, m, at=now - 10 * DAY + HOUR)
        b.h[f"{key}_old"], b.h[f"{key}_new"], b.media[key] = a, n, m
    return b


def d12(world_cls: Any) -> Built:
    """D1 plus a cross-seed of the old torrent (same data, other tracker, not grabbed by any arr)."""
    b = d1(world_cls)
    b.h["xseed"] = b.world.add_cross_seed("deluge", b.h["dune_old"])
    return b


def two_upgrades(world_cls: Any) -> Built:
    """Two independent D1 movies, both eligible: for the per-run action cap."""
    b = Built(world_cls())
    upgraded_movie(b, "Dune", 2021, "dune", replaced_age=10 * DAY)
    upgraded_movie(b, "Heat", 1995, "heat", replaced_age=9 * DAY)
    return b


# ------------------------------------------------------------------------------------ media server (SPEC 5.5)
PLEX_MAPPING = {"plex": [{"server_prefix": "/data/movies", "arr_prefix": "/media/movies"}]}


def imported_path(world: Any, instance: str, h: str) -> tuple[str, int]:
    """(library path, size) that torrent ``h`` was imported to."""
    for r in world.instances[instance].history:
        if r.event_type == "downloadFolderImported" and r.download_id == h.upper():
            return str(r.data["importedPath"]), int(r.data["size"] or 0)
    raise KeyError(h)


def d17(world_cls: Any) -> Built:
    """D1, Plex not rescanned: lists B's file and still A's old library path (Plex namespace /data/movies)."""
    b = d1(world_cls)
    old = imported_path(b.world, "radarr", b.h["dune_old"])
    b.world.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"), extra_paths={b.media["dune"]: [old]})
    b.h["plex_old_path"] = "/data/movies" + old[0][len("/media/movies") :]
    return b


def d18(world_cls: Any) -> Built:
    """D1, Plex up to date: lists only B's file."""
    b = d1(world_cls)
    b.world.plex_sync_from_arr("radarr", prefix=("/media/movies", "/data/movies"))
    return b


def two_clients_same_data(world_cls: Any) -> Built:
    """F3: D1 in Deluge, plus a cross-seed of A in qBittorrent whose container sees the same files under another
    mount point (/data/torrents/complete instead of /downloads/complete)."""
    b = d1(world_cls)
    h = b.world.add_cross_seed("qbittorrent", b.h["dune_old"], source_client="deluge")
    b.world.torrent("qbittorrent", h).save_path = "/data/torrents/complete"
    b.h["qbit_xseed"] = h
    return b
