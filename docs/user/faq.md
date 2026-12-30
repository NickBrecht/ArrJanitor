# FAQ

**Will it delete anything as soon as I install it?**
No. It starts in *Report only* mode and only lists what it would do. Nothing is removed until you switch to
*Manual approval* (and approve something) or *Automatic*. See [Modes and approvals](modes.md).

**Does it touch my library files?**
No. ArrJanitor only asks the download client to remove, pause or label a torrent. With "remove with data",
the client deletes the torrent's download files. Library copies that Sonarr/Radarr hardlinked stay, because
hardlinked data is only freed once the last link is gone. ArrJanitor never sends any write to Sonarr or Radarr.

**Why is my old season pack still there after an upgrade?**
At least one episode in your library still comes from it (`still_current`). Packs are removed only once
every episode has been replaced by an imported newer file.

**A torrent was upgraded, so why is it "waiting"?**
Its rule is not met yet. Either the grace period since it was replaced has not passed, or the seed time or
ratio is below the minimum. The candidate shows the reasons and, where it can be predicted, when it will
become eligible. You can [approve it in advance](modes.md#approving-in-advance), so that it is removed once it is ready,
or [force the removal now](modes.md#forcing-a-removal-now).

**A movie was upgraded an hour ago. Why is the old torrent not listed?**
Replaced torrents are found by a full scan, once a day by default. Press **Scan now** if you do not want to wait. See
[Scans and the scheduler](modes.md#scans-and-the-scheduler).

**I approved something in advance and it is still there.** The candidate shows the expected date. It is later than you
think when the limit per scan is reached (the rest follow the next night), when a torrent with the same data is not
approved yet, or when a rule changed. If the approval ended, the candidate says why.

**Why is a torrent `not_grabbed_by_arr`?**
No Sonarr/Radarr instance has a "grabbed" history entry with its hash. Manual adds, cross-seeds and
torrents from other tools are never candidates. If Sonarr's history was cleaned up, the grab is gone too,
and the torrent is kept.

**Why did a scan do nothing in automatic mode?**
Check whether the scan was `partial`. If any instance or download client failed to answer, no action runs
in that scan, on purpose. The run lists which source failed.

**Will this affect cross-seeding?**
Only in the safe direction, and you control the trade-offs. The plain-language guide is
[Cross-seeds and cross-seed cleanup](cross-seeds.md); in short:
- By default, cross-seeded torrents that Sonarr/Radarr never grabbed (added by cross-seed, autobrr or by hand) are
  **never candidates**: ArrJanitor never removes them, whatever their content. You can turn on
  [cross-seed cleanup](#can-it-clean-up-cross-seeds-of-upgraded-media) to change that.
- When an original that Sonarr/Radarr grabbed is superseded, ArrJanitor removes that original only. If a
  cross-seed shares its files (same folder or same files), the **data is kept** so the cross-seed keeps seeding
  (or the original is skipped, as you choose under Rules > Global safety).
- Cross-seeds in **their own folder** (linked copies): ArrJanitor cannot see whether they are symlinks or hardlinks, so
  by default it keeps the data, which is what symlinked cross-seeds need. If your tool uses hardlinks or copies, you can
  let it delete the data (see [possible linked
  copies](safety-rules.md#possible-linked-copies-same-client-another-folder)). Hardlinked cross-seeds keep working after
  the original's data is deleted; the space comes back only when they are gone too.
- A removed original is no longer there for your cross-seed tool to search from or inject against. Cross-seeds
  that were already added keep seeding.

<a id="can-it-clean-up-cross-seeds-of-upgraded-media"></a>
**Can it clean up cross-seeds of upgraded media?**
Yes, from 2.0.0-rc.2, if you turn on **Rules > Global safety > Clean up cross-seeds** (off by default; with it off
ArrJanitor behaves exactly as before). A torrent that Sonarr/Radarr did not grab then becomes a candidate only when
it is **proven** to hold old versions:
- every media file in it (1 MiB or larger; .nfo, small subtitles and samples under 1 MiB are ignored) has the same
  **file name and exact size** as a file of a torrent Sonarr/Radarr grabbed (in any of your download clients;
  the folder name may differ), and
- **every** one of those grabbed torrents is superseded, and none of the media is still current, listed in Plex
  or waiting in the arr queue.

One unmatched file (an extra episode, a sample of 1 MiB or more), one original that is still current or never
imported, or a file list ArrJanitor has not read yet keeps the cross-seed. It then follows **its own** tracker's
rule (seed time, ratio, grace), exclusions, approval and the cap, exactly like any candidate: a cross-seed on a
strict tracker waits for that tracker's rule even when the original is long gone. ArrJanitor remembers which
originals proved a cross-seed, so the proof survives the original being removed (by ArrJanitor or by you) and app
restarts; if the same release becomes current again (re-grabbed, imported by hand), the cross-seed is kept.

**Why is an eligible torrent "waiting for torrents with the same data"?**
With cross-seed cleanup on, torrents that hold the same data (the original and its cross-seeds) are a **group**
that is removed together, cross-seeds first and the original last, so the data is deleted once nothing uses it.
If one member still waits for its own tracker's rule, the others wait for it instead of being removed without
their data. The candidate's detail lists the group under "Removed together" and names the member it waits for.
If you told ArrJanitor your cross-seeds use hardlinks or copies, same-client copies in their own folder do not
form a group: each is removed with its own data when its rule allows (the space shows as "up to" until all are
gone). See [safety rules](safety-rules.md#cleaning-up-cross-seeds-optional) for the details and limits.

**What about cross-seeds?** See the answer above and [safety rules](safety-rules.md#cross-seeds): shared data is
detected within one client by path and by linked copies in other folders, and across clients by path or by name and
size.

**Why does a candidate say "May not free space" or the dashboard "up to"?**
You told ArrJanitor your cross-seeds use hardlinks, and a cross-seed holds the same files: the data is deleted, but
the disk space comes back only when that cross-seed is removed too. More generally, reclaimable space is always an
upper bound: library files that Sonarr/Radarr hardlinked keep the blocks as well
([details](safety-rules.md#reclaimable-space-is-an-upper-bound)).

**I approved a candidate and it went back to "pending approval".**
A later scan found that it would now do something more destructive than what you approved (for example delete data
instead of keeping it). Approvals never cover a more destructive action; check the new action and approve again.

**Why is a torrent "still in media server"?**
Plex still lists a file that came from it, often because Plex has not rescanned or keeps the deleted file in
its trash. See [Plex check](plex.md#empty-trash-in-plex).

**Why is an eligible torrent "still indexing file lists"?**
ArrJanitor is still reading the file lists of the torrents in your download client, a batch per scan, so it can
see every cross-seed before it deletes data. Until that is done, "remove with data" waits; everything else works.
A large client needs a few scans (3,700 torrents: 4 scans with the defaults). With cross-seed cleanup on,
cross-seeds are not judged until every list is known (`file_lists_incomplete`). See
[file lists](safety-rules.md#file-lists-still-indexing).

**An upgraded torrent is listed under "Kept by media server". What do I do?**
Rescan the library in Plex and empty its trash. Plex still lists the old file, or (for an upgrade that kept the
same file name) still reports the old file's size. See [Plex check](plex.md#in-place-upgrades-rescan-plex).

**Why do sizes differ slightly from my file manager?**
Sizes are shown in binary units, like Sonarr and Radarr: 1 GiB = 1,024 MiB = 1,073,741,824 bytes. A "4 GB" file
of 4,000,000,000 bytes shows as 3.7 GiB. Some file managers use decimal GB (1,000,000,000 bytes).

**Where is the setup token?**
In the container log (`Setup token: ...`) and in `/config/setup-token` until setup is done.

**The UI says "400 invalid_host".**
You opened it by a host name that is not in `ARRJANITOR_ALLOWED_HOSTS`. Use the IP address or add the name.

**A torrent says that the client reports no tracker. What now?**
Without a tracker ArrJanitor cannot tell which of your rules applies, so it never removes that torrent by itself.
Remove it by hand in the client, or exclude it.

**The dashboard says a torrent list is not trusted.**
The client listed far fewer torrents than before, or none. That usually means it is still starting. See
[When a torrent list is not trusted](modes.md#when-a-torrent-list-is-not-trusted).

**Can it remove torrents that the tracker has deleted?**
Yes, from 2.0.0-rc.5, if you turn it on, and only with your approval: [Unregistered torrents](unregistered.md).

**A deleted torrent is "held" for weeks. Why, and what can I do?** You have few torrents on that tracker, or many were
reported at once, so ArrJanitor cannot tell a deletion from an outage. Time alone does not end this unless you switch
that on. If you know the torrent is gone, release the tracker. See [A suspected
outage](unregistered.md#a-suspected-outage-the-hold).

**A tracker was down for a day. Will its torrents be removed?**
No. See [When a tracker has problems](unregistered.md#when-a-tracker-has-problems).

**Deluge says "skipping tracker announce (unreachable)" although the tracker works.**
Deluge probably announces from an address that cannot reach the tracker. One setting fixes it:
[Deluge: skipping tracker announce](unregistered.md#deluge-skipping-tracker-announce-unreachable).

**Can it remove unregistered torrents without asking me?** Not yet. With Prowlarr set up it can show you which ones it
would remove and what became of them, so that you can judge how reliable that would be: ["Show
only"](prowlarr.md#show-only-what-automatic-mode-would-remove).

**Can it leave torrents alone that hardly anybody seeds?**
It asks you before it removes them, if you switch that on: [Rare torrents](safety-rules.md#rare-torrents).

**Can I send the log to Graylog, Loki or a syslog server?**
Yes, as GELF or syslog: [Logging](logging.md).

**Is it safe to expose to the internet?**
No. Use a VPN, or a reverse proxy with its own authentication plus `ARRJANITOR_SECURE_COOKIES=true`. The
app holds API keys for all your *arr apps. See the [security review](../security/threat-model.md).

**Where are my API keys stored?**
In `/config/arrjanitor.db`, like Sonarr and Radarr store theirs. They are masked in the UI, API and logs, and
the database, its backups and logs are created readable by the app's user only (mode 0600) whatever `UMASK` is.

**I forgot the admin password / I am locked out.**
Run `docker exec -it -u 99:100 arrjanitor arrjanitor reset-password` (use your PUID:PGID instead of 99:100). It
asks for a new password, logs every browser out, and keeps all settings and history. Do not run it as root: it
refuses and prints the right `-u`. Details: [Locked out](install.md#locked-out-forgotten-password). If you only
typed the password wrong too often, wait 5 minutes.

**A Test button fails. What does the message mean?**
Each message names the problem and the setting to check, for example *"this URL is Radarr, not Sonarr"* (wrong
type or port) or *"is too old"* (Sonarr before 4 and Radarr before 5 are not supported). The full list:
[support matrix](support-matrix.md#when-a-test-button-fails).

**Which ports does it use?**
Only 8484/tcp, for the web UI and API.

**Does it support Usenet, Lidarr, Readarr, or cleaning orphaned files?**
Not in the first release.

**Can I run it without Docker?**
Yes, for development: see [docs/DEV.md](../DEV.md). Docker is the supported way to run it.

## Known limitations (first release)

1. **Plex only.** Jellyfin and Emby are not supported. Without a media server, candidates are judged on the
   Sonarr/Radarr history only.
2. **Plex trash keeps torrents.** Deleted files that Plex still has in its trash count as listed, so their
   torrents stay until the trash is emptied.
3. **In-place upgrades:** see the accepted limits in [Plex check](plex.md#in-place-upgrades-rescan-plex).
4. **First indexing takes several scans** on a large client, and data deletes wait until it is done. With more
   than one download client, an incomplete client blocks data deletes in all of them. qBittorrent needs one
   request per torrent for file lists.
5. **Supported versions:** Sonarr 4+, Radarr 5+, Deluge 2.x, qBittorrent 4.1+/5.x, Transmission 2.40+ (labels
   need 3.0+); qBittorrent and Transmission are tested against mock servers only. See the
   [support matrix](support-matrix.md). **Transmission 4.1** is supported through its legacy RPC; a server with
   legacy RPC turned off is reported as unsupported and nothing runs against it.
6. **Radarr renames** are handled the same way as Sonarr's, but have not been checked against a real Radarr
   history record yet.
7. **Disabled Sonarr/Radarr instances are ignored.** A torrent used only by a disabled instance can look
   superseded to the others.
8. **Torrents added by hand** (no "grabbed" event in Sonarr/Radarr) are never candidates; grabbed but never
   imported torrents are kept.
9. **Login rate limit** is per client IP. Behind a reverse proxy every visitor has the proxy's IP, so the limit
   is shared. Service addresses are checked when you save them; a later DNS change is not checked again.
10. **No database downgrade.** To go back to an older version, restore the backup (see
    [Upgrading](upgrading.md#going-back-to-an-older-version)).
11. **One admin account**, no other users or roles.
12. **Space freed** is the torrent's size. If the files are also hardlinked into your library, the disk space
    is only freed once the library copy is gone too.
13. **Link types are invisible.** Download clients do not report whether a torrent's files are hardlinks, symlinks
    or copies, so same-client copies in another folder are protected by default ("possible linked copies") and
    space for them is shown as "up to" when you declare hardlinks.
14. **Cross-seed cleanup is off by default and conservative.** Matching is by file name and exact size, not
    content; a cross-seed whose files were renamed is not recognised (kept). A cross-seed whose original
    ArrJanitor never saw in a download client (removed before the first scan with the setting on) cannot be
    proven and is kept. A cross-seed in a **different download client** than its original is removed without its
    data (its linked files stay on disk; ArrJanitor cannot tell whether they are the same files under another
    mount), so that space is not reclaimed. A group counts every member against the cap per run; a group larger
    than the cap waits until you raise it. If a group member stops being a candidate (it becomes current again, you
    exclude it), the other members are removed without their data as before.
15. **Disabled and removed download clients are not read, but still protect data.** ArrJanitor keeps the
    torrents it last saw in a client you disabled (and in a client you removed, for 30 days) and compares them with
    every torrent whose data would be deleted. A match is removed **without** its data ("Data may be used by a
    torrent in a client that was not read"), with or without cross-seed cleanup. Torrents added to a client after
    you disabled it are unknown and cannot protect anything; after 30 days a removed client protects nothing. Keep
    the client enabled, or exclude the original, while it still feeds cross-seeds.
16. **Odd file lists are held, not fatal.** If a download client reports a file without a name (or no file list),
    only that torrent is affected: it shows the problem ("File list unusable" on the torrent), its data is never
    deleted, it never proves a cross-seed, and it is read again every scan. A file whose size the client does not
    report usably counts as unknown: it can share data (protective) but proves nothing. Such a list is remembered
    and is only read again when the torrent changes (name, size or folder), so a cross-seed it blocks can stay
    until then even after the client reports the size correctly.
17. **Videos in archives are not seen.** The check for videos that were never imported cannot look into `.rar` archives
    or `.iso` images, so in automatic mode a partly imported pack of archives can be removed with its data without
    asking you. Use manual approval if you have such packs.
18. **Outages that touch only a few torrents are not recognised.** Trouble with 10 % or more of a tracker's torrents is
    treated as an outage and held; less than that looks like real deletions. The same goes for an outage longer than the
    days you chose, if you let holds end by time. Nothing is removed without your approval. More, and how to be more
    careful: [Outages it can miss](unregistered.md#outages-it-can-miss).
19. **Older qBittorrent with many torrents.** With a Web API before 2.11.7 and more than about 1,000 torrents, deleted
    torrents on trackers where you have few may never be offered. Nothing is removed wrongly. The way around it:
    [Older qBittorrent with many torrents](unregistered.md#older-qbittorrent-with-many-torrents).
20. **Dates of approvals in advance are estimates.** ArrJanitor cannot foresee a ratio, a paused torrent or a source
    that is down. The daily check decides on what is true at that time.
21. **A hit-and-run warning is based on your rule**, not on the tracker's: ArrJanitor does not know the tracker's rules.
22. **"Not found" on a tracker's site is no proof.** A search can miss a torrent that is there. Prowlarr's answers
    support what the tracker says; they never lead to a removal alone.
23. **Seeder numbers are as old as your client's last announce**, and a tracker may count wrongly.
24. **Log events can be lost**, above all over UDP. Activity in the app is the complete record.
