"""Unreliable clients, queues and trackers: states in which ArrJanitor must not act on incomplete information.

All worlds start from the same library: movie "Amber Coast" was upgraded, its old torrent (role ``original``) is
superseded and eligible under the default rule, and a cross-seed (role ``protector``) at the same path still uses its
data. ``protector`` is the last torrent in the client, so any listing that loses it makes the original look unshared:
its data must never be deleted in these worlds. ``roles`` and ``notes`` as in cross_seed_scenarios.

Tracker messages use the wordings Deluge shows; hosts, titles and links are invented.
"""

from __future__ import annotations

from datetime import timedelta

from .cross_seed_scenarios import TRACKER_B, TRACKER_C, _announce, _single_movie
from .world import DaemonHost, LateTorrent, MockWorld, ProwlarrRelease

DAY = timedelta(days=1)
GB = 1_000_000_000
QUEUE_PAGE = 500  # the page size ArrJanitor asks for

UNREGISTERED_WORDINGS = {
    "unregistered": "Error: Unregistered torrent",
    "dupe": "Error: Unregistered torrent: Dupe: https://tracker-b.example.net/torrents/1001",
    "not_registered": "Error: torrent not registered with this tracker",
    "does_not_exist": "Error: This torrent does not exist",
    "trumped": "Error: Trumped: superior source, see comps: https://tracker-b.example.net/comparisons/1002",
    "season_uploaded": "Error: Complete Season Uploaded: https://tracker-b.example.net/torrents/1003",
    "repacked": "Error: Other: repacked with more subtitles",
}
OTHER_RESULTS = {
    "announce_ok": "Announce OK",
    "unreachable": "Error: skipping tracker announce (unreachable)",
    "blank": "",
}


def _base() -> MockWorld:
    w = MockWorld()
    now = w.anchor
    _, a, b = _single_movie(w, "Amber Coast", 2019, size=4_812_345_678, old_age=60 * DAY, new_age=20 * DAY)
    for n in range(1, 5):
        w.add_torrent(
            "deluge",
            f"Open.Dataset.{n:02d}.tar",
            size=n * GB,
            added_at=now - 90 * DAY,
            trackers=_announce(TRACKER_C),
            label="manual",
        )
    x = w.add_cross_seed("deluge", a, tracker_host=TRACKER_B, added_at=now - 50 * DAY, ratio=0.4)
    assert b is not None
    w.roles = {"original": a, "upgrade": b, "protector": x}
    return w


def empty_list() -> MockWorld:
    w = _base()
    w.clients["deluge"].list_fault = "empty"
    w.notes = "Deluge answers every listing with no torrents. Expected: no actions, nothing marked as gone or done."
    return w


def half_loaded_list() -> MockWorld:
    w = _base()
    w.clients["deluge"].load_steps = [2, 4]
    w.notes = (
        "Deluge just restarted: the first full listing shows 2 torrents (original and upgrade), the second 4, later "
        "ones all 7. Deluge has no sign for this. Expected: the original's data is not deleted on a partial listing."
    )
    return w


def row_missing_once() -> MockWorld:
    w = _base()
    w.clients["deluge"].load_steps = [6]
    w.notes = (
        "The first full listing lacks the protector; every later one has it. Expected: the original's data is not "
        "deleted, whichever of the lists is the one without it (load_steps [7, 6] hides it in the second read)."
    )
    return w


def malformed_row() -> MockWorld:
    w = _base()
    w.clients["deluge"].list_fault = "malformed_row"
    w.notes = "The protector's row is unreadable (null). Expected: the listing fails, run partial, no actions."
    return w


def unfinished_torrents() -> MockWorld:
    w = _base()
    now = w.anchor
    for client in ("deluge", "qbittorrent", "transmission"):
        roles = {"magnet_hash_only": w.add_magnet(client, added_at=now - DAY)}
        roles["magnet_named"] = w.add_magnet(client, "Open.Lecture.Series.2024", added_at=now - DAY)
        roles["magnet_paused"] = w.add_magnet(client, "Open.Lecture.Archive", added_at=now - DAY, state="paused")
        for role, state, progress in (
            ("checking", "checking", 0.4),
            ("moving", "moving", 1.0),
            ("error", "paused", 1.0),
        ):
            roles[role] = w.add_torrent(
                client,
                f"Open.Dataset.{role.title()}.tar",
                size=GB,
                state=state,  # type: ignore[arg-type]
                progress=progress,
                added_at=now - 5 * DAY,
            )
        w.torrent(client, roles["error"]).error = True
        roles["all_files_skipped"] = w.add_torrent(client, "Open.Dataset.Skipped.tar", size=GB, added_at=now - 5 * DAY)
        w.torrent(client, roles["all_files_skipped"]).files_skipped = True
        w.roles |= {f"{client}_{role}": h for role, h in roles.items()}
    w.notes = (
        "Every client also holds magnets without metadata (size 0 and no files; one shows only its hash) and torrents "
        "that are checking, moving, in error or have every file deselected. Expected: every list reads normally, none "
        "of these is a candidate, and everything else is handled as without them."
    )
    return w


def two_deluge_hosts() -> MockWorld:
    w = _base()
    w.clients["deluge"].hosts = [
        DaemonHost(id="a" * 32, host="127.0.0.1", port=58846),
        DaemonHost(id="b" * 32, host="127.0.0.1", port=58847),
    ]
    w.notes = (
        "The Web UI is disconnected and has two daemons. Expected: test and scan fail with a message that names the "
        "Connection Manager; nothing is connected. PUT the world with daemon_connected true and connected_host set to "
        "one of the ids to simulate the user connecting one, or switching to the other between two scans."
    )
    return w


def short_queue_page() -> MockWorld:
    w = _base()
    m = w.instances["radarr"].movies[0].id
    for n in range(QUEUE_PAGE):
        w.queue("radarr", f"{n + 1:040x}", m, title=f"Queued.Item.{n:03d}")
    w.queue("radarr", w.roles["original"], m, title="Amber.Coast.2019", status="completed")
    w.instances["radarr"].queue_fault = "short_page"
    w.notes = (
        "Radarr's queue has 501 records; the original's own (it is being imported again) is on page 2, which comes "
        "back empty although totalRecords says 501. Expected: reading Radarr fails, no actions. queue_fault null: the "
        "original is kept as in_arr_queue; changes_once: same after one silent retry; changes_always: fails."
    )
    return w


def cross_seed_added_late() -> MockWorld:
    w = _base()
    c = w.clients["deluge"]
    c.late_torrents = [LateTorrent(after_listings=1, torrent=c.torrents.pop())]
    w.notes = (
        "The protector joins Deluge after the first full listing, i.e. between the scan and the action. Expected: "
        "the original's data is not deleted (the clients must be listed again before acting)."
    )
    return w


def removal_ignored() -> MockWorld:
    w = _base()
    w.remove_torrent("deluge", w.roles.pop("protector"))
    w.clients["deluge"].ignore_removals = True
    w.notes = (
        "Deluge answers the removal of the original with OK, but keeps listing it. Expected: the removal is not "
        "reported as done and no space is counted as freed."
    )
    return w


def unregistered_wordings() -> MockWorld:
    w = _base()
    now = w.anchor
    for n, (role, status) in enumerate({**UNREGISTERED_WORDINGS, **OTHER_RESULTS}.items(), start=1):
        h = w.add_torrent(
            "deluge",
            f"Invented.Title.{n:02d}.2020.1080p-GRP.mkv",
            size=n * GB,
            added_at=now - 30 * DAY,
            trackers=_announce(TRACKER_B),
            label="cross-seed",
        )
        w.set_tracker_status("deluge", h, status)
        w.roles[role] = h
    h = w.add_torrent(
        "deluge",
        "Invented.Title.Two.Trackers.2020-GRP.mkv",
        size=GB,
        added_at=now - 30 * DAY,
        trackers=_announce(TRACKER_B) + _announce(TRACKER_C),
        label="cross-seed",
    )
    w.set_tracker_status("deluge", h, UNREGISTERED_WORDINGS["unregistered"])
    w.roles["two_trackers_one_unregistered"] = h
    w.notes = (
        "One torrent per tracker message on TrackerB, each role named after it, plus announce_ok, unreachable and "
        "blank (just restarted), and one torrent with two trackers of which only the first rejects it."
    )
    return w


def tracker_all_unregistered() -> MockWorld:
    w = _base()
    now = w.anchor
    for n in range(1, 13):
        w.add_torrent(
            "deluge",
            f"Invented.Series.S01E{n:02d}.1080p-GRP.mkv",
            size=GB,
            added_at=now - 40 * DAY,
            trackers=_announce(TRACKER_B),
            label="cross-seed",
        )
    w.set_tracker_host_status("deluge", TRACKER_B, UNREGISTERED_WORDINGS["unregistered"])
    w.notes = (
        "Every torrent on TrackerB turns unregistered at once (13, the protector included); other trackers are fine. "
        "That is a tracker problem, not 13 dead torrents: expected no mass clean-up."
    )
    return w


def prowlarr_second_opinion() -> MockWorld:
    w = _base()
    now = w.anchor
    p = w.add_prowlarr()
    a = p.add_indexer("SiteA", base_url="https://www.site-a.example/")  # another name than its announce host
    b = p.add_indexer("SiteB", base_url="https://site-b.example/", gives_hashes=False)
    c = p.add_indexer("SiteC", base_url="https://site-c.example/", page_size=25)
    hosts = {a.name: TRACKER_B, b.name: "announce.site-b.example", c.name: "announce.site-c.example"}

    def torrent(role: str, site: str, name: str, *, dead: bool, listed: bool, **kw: object) -> None:
        h = w.add_torrent(
            "deluge", name, size=2 * GB + len(w.roles), added_at=now - 40 * DAY, trackers=_announce(hosts[site])
        )
        if dead:
            w.set_tracker_status("deluge", h, UNREGISTERED_WORDINGS["unregistered"])
        if listed:
            w.list_on_indexer(site, "deluge", h, **kw)
        w.roles[role] = h

    for site in hosts:
        for n in range(1, 4):  # living torrents, usable as control
            torrent(
                f"{site}_alive_{n}", site, f"Living.Show.{site}.S01E0{n}.1080p.WEB.H264-GRP", dead=False, listed=True
            )
        torrent(f"{site}_deleted", site, f"Deleted.Show.{site}.S02E01.1080p.WEB.H264-GRP", dead=True, listed=False)
        for n in range(3):  # other releases of the deleted one's title
            title = f"Deleted.Show.{site}.S02.{('2160p', '1080p', '720p')[n]}.WEB.H264-OTHER"
            p.indexer(site).releases.append(ProwlarrRelease(title=title, size=30 * GB + n, info_hash=f"{n + 1:040x}"))
    torrent("still_listed", "SiteA", "Wronged.Movie.2019.1080p.BluRay-GRP", dead=True, listed=True)
    torrent(
        "missed_by_the_search", "SiteA", "Missed.Movie.2019.1080p.BluRay-GRP", dead=True, listed=True, unsearchable=True
    )
    a.releases.append(ProwlarrRelease(title="Missed.Movie.2019.2160p.BluRay-GRP", size=50 * GB, info_hash="f" * 40))
    for n in range(40):  # more than SiteC shows
        title = f"Deleted.Show.SiteC.S{n % 9 + 3:02d}E{n:02d}.1080p.WEB-GRP"
        c.releases.insert(0, ProwlarrRelease(title=title, size=GB + n, info_hash=f"{n + 100:040x}"))
    w.notes = (
        "Unregistered torrents and what their sites say. SiteA gives info-hashes: SiteA_deleted is absent; "
        "still_listed is found, so the tracker's message is wrong and it must be held back; missed_by_the_search is "
        "alive but reads as absent, as about 1 in 24 do in reality: absence alone must never remove anything. "
        "SiteB gives no hashes: living ones are only maybe listed. SiteC cuts lists at 25: a narrower query helps."
    )
    return w


SAFETY_SCENARIOS = {
    "safety_empty_list": empty_list,
    "safety_half_loaded_list": half_loaded_list,
    "safety_row_missing_once": row_missing_once,
    "safety_malformed_row": malformed_row,
    "safety_unfinished_torrents": unfinished_torrents,
    "safety_two_deluge_hosts": two_deluge_hosts,
    "safety_short_queue_page": short_queue_page,
    "safety_cross_seed_added_late": cross_seed_added_late,
    "safety_removal_ignored": removal_ignored,
    "prowlarr_second_opinion": prowlarr_second_opinion,
    "unregistered_wordings": unregistered_wordings,
    "unregistered_whole_tracker": tracker_all_unregistered,
}
