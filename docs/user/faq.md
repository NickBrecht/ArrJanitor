# FAQ

**Will it delete anything as soon as I install it?**
No. It starts in *Report only* mode and only lists what it would do. Nothing is removed until you switch to
*Manual approval* (and approve something) or *Automatic*.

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
become eligible.

**Why is a torrent `not_grabbed_by_arr`?**
No Sonarr/Radarr instance has a "grabbed" history entry with its hash. Manual adds, cross-seeds and
torrents from other tools are never candidates. If Sonarr's history was cleaned up, the grab is gone too,
and the torrent is kept.

**Why did a scan do nothing in automatic mode?**
Check whether the scan was `partial`. If any instance or download client failed to answer, no action runs
in that scan, on purpose. The run lists which source failed.

**Will this affect cross-seeding?**
Only in the safe direction, and you control the one trade-off:
- Cross-seeded torrents that Sonarr/Radarr never grabbed (added by cross-seed, autobrr or by hand) are **never
  candidates**: ArrJanitor never removes them, whatever their content.
- When an original that Sonarr/Radarr grabbed is superseded, ArrJanitor removes that original only. If a
  cross-seed shares its files (same folder or same files), the **data is kept** so the cross-seed keeps seeding
  (or the original is skipped, as you choose under Rules > Global safety).
- Cross-seeds in **their own folder** (linked copies): ArrJanitor cannot see whether they are symlinks or
  hardlinks, so by default it keeps the data, which is what symlinked cross-seeds need. If your tool uses hardlinks
  or copies, you can let it delete the data (see [possible linked copies](safety-rules.md#possible-linked-copies-same-client-another-folder)).
  Hardlinked cross-seeds keep working after the original's data is deleted; the space comes back only when they
  are gone too.
- A removed original is no longer there for your cross-seed tool to search from or inject against. Cross-seeds
  that were already added keep seeding.
- Cross-seeds of media that has since been upgraded are **not cleaned up** in this version: they keep seeding
  (and keep the old data) until you remove them yourself.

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
A large client needs a few scans (3,700 torrents: 4 scans with the defaults). See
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
   [support matrix](support-matrix.md). **Transmission 4.1** is supported through its legacy RPC; a server with legacy RPC turned off is reported as
   unsupported and nothing runs against it.
6. **Radarr renames** are handled the same way as Sonarr's, but have not been checked against a real Radarr
   history record yet.
7. **Disabled Sonarr/Radarr instances are ignored.** A torrent used only by a disabled instance can look
   superseded to the others.
8. **Torrents added by hand** (no "grabbed" event in Sonarr/Radarr) are never candidates; grabbed but never
   imported torrents are kept.
9. **Login rate limit** is per client IP. Behind a reverse proxy every visitor has the proxy's IP, so the limit
   is shared. Service addresses are checked when you save them; a later DNS change is not checked again.
10. **No database downgrade.** To go back to an older version, restore the backup (see
    [Upgrading](install.md#upgrading)).
11. **One admin account**, no other users or roles.
12. **Space freed** is the torrent's size. If the files are also hardlinked into your library, the disk space
    is only freed once the library copy is gone too.
13. **Link types are invisible.** Download clients do not report whether a torrent's files are hardlinks, symlinks
    or copies, so same-client copies in another folder are protected by default ("possible linked copies") and
    space for them is shown as "up to" when you declare hardlinks.
14. **Cross-seeds of upgraded media are not removed.** Only torrents Sonarr/Radarr grabbed are candidates; their
    cross-seeds keep seeding until you remove them.
