# Changelog

Release notes for ArrJanitor v2, newest first. Each release says whether it migrates the database and what
changed for you. How to upgrade, and what happens if an upgrade is interrupted, is in
[Upgrading](docs/user/upgrading.md).

Versions follow SemVer for the image, the git tag and the UI (`2.0.0-rc.1`). The Python package uses the
equivalent PEP 440 form (`2.0.0rc1`). The API compatibility promise is in [docs/SPEC.md](docs/SPEC.md) section 8
("API stability"), and the database migration policy is in section 3.

### Known limits

These are true for the current release (2.1.1). The FAQ explains each of them in more detail:
[known limitations](docs/user/faq.md#known-limitations-first-release).

- **Verification on real services is narrow.** One installation (Sonarr 4, Radarr 7, Deluge 2.2, Plex, Prowlarr) has been
  used so far. **qBittorrent and Transmission** are tested only against mock servers and their API documentation.
  The **arm64 image** is built by CI but has not been run on arm64 hardware.
- **Plex is the only media server.** Jellyfin and Emby are not supported. Files still in Plex's trash keep their
  torrents.
- **Torrent clients only.** Usenet clients, Lidarr and Readarr are not supported. There is no cleanup of orphaned
  files, so a torrent removed with "keep data" leaves its files on disk.
- **Link types are invisible.** Download clients do not report whether files are hardlinks, symlinks or copies. Data
  in another folder of the same client is therefore protected by default. Freed space is an upper bound.
- **Cross-seed matching is by file name and exact size**, not by content. A renamed cross-seed is not recognised and
  is kept. A cross-seed in a different download client than its original is removed without its data.
- **Data kept for a cross-seed is not cleaned up later.** When the last torrent that shared it goes without deleting it,
  the files stay on disk and no torrent refers to them.
- **Unregistered torrents are recognised by the tracker's free text.** Messages ArrJanitor does not know are listed for
  you to judge. Deluge shows the answer of one tracker only, so torrents with several trackers wait there. Where 9 or
  fewer other torrents of a tracker work there is little to compare an answer with; a deleted one is held there until
  you release it, or for the days you choose. Nothing of this kind is removed without your approval.
- ArrJanitor treats trouble with 10 % or more of your torrents on a tracker as an outage and holds them. **It cannot
  recognise an outage that touches only a few torrents**, or, if you let holds end by time, one that lasts longer than
  the days you chose. Torrents that still exist can then be offered as deleted. Nothing is removed without your
  approval; look at the tracker's own page before you approve several torrents of one tracker. Raising the minimum time
  to 192 hours covers small outages of up to a week; every real deletion then waits 8 days, too. See [Outages it can
  miss](docs/user/unregistered.md#outages-it-can-miss).
- **Older qBittorrent with many torrents:** with a Web API before 2.11.7 and more torrents than one scan may read (1,000
  by default), deleted torrents on trackers where you have few may never be offered. Nothing is removed wrongly. Raise
  *Settings > Requests per scan while indexing* until one scan covers all of them, or update qBittorrent.
- **Videos inside `.rar` archives or `.iso` images are not seen** by the check for videos that were never imported. In
  automatic mode a pack of archives of which only a part was imported can still be removed with its data, without
  asking you. Use manual approval if you have such packs.
- **A client's first torrent list has nothing to compare with.** Make sure the client has finished starting before you
  add it. Sonarr, Radarr and Plex are read once per scan and not again right before a removal.
- **Torrents without any tracker are never removed automatically.** Remove them by hand or exclude them.
- **The first file-list indexing takes several scans** on a large client. Data deletes wait until it is complete.
- **Disabled Sonarr/Radarr instances are ignored**, so a torrent used only by a disabled instance can look
  superseded.
- **One admin account.** There are no other users or roles. The login rate limit is per client IP, so behind a
  reverse proxy all visitors share it.
- **No database downgrade.** Going back to an older version means restoring the pre-upgrade backup. Changes made
  since that backup are lost.
- **Exit code 4 and restart policies.** If a startup needs a decision from you (exit code 4), a Docker restart
  policy restarts the container again and again. Each start stops the same way and changes nothing.
- **Not for the open internet.** Use a VPN, or a reverse proxy with its own authentication.
- **The expected date of an approval in advance is an estimate.** A ratio, a paused torrent or a source that is down
  cannot be foreseen. The hit-and-run warning of a forced removal follows your rule, not the tracker's.

- **"Not found" on a tracker's site is no proof.** Prowlarr's answers support what a tracker says and never lead to a
  removal alone. In a test one of 24 healthy torrents was missing from an answer that looked complete.
- **Seeder numbers are as old as the client's last announce.** Log events can be lost, above all over UDP; Activity is
  the complete record.

## 2.1.1 - 2026-12-30

No database migration, and nothing works differently.

### Changed

- **New logo** in the app, in the browser tab, and as the icon on Unraid and in Community Applications. The browser tab
  used to show a leftover icon of the build tool.

## 2.1.0 - 2026-12-30

**The first final release of ArrJanitor 2.** The code is that of 2.1.0-rc.2. This section says what is new since
2.0.0-rc.6; the sections of the release candidates below have the details. There was no final 2.0.0.

### Upgrade notes

- **Image tag:** `:latest` now exists and is the normal tag. Containers on `:rc` get this version as well; change to
  `:latest` if you do not want future test versions. See [Image tags](docs/user/install.md#image-tags).
- **From 2.0.0-rc.6 or older** migrations run at the first start, after a verified backup. Everything new is off after
  an upgrade, and your scan interval stays. From 2.1.0-rc.2 there is no migration and no change.
- **From 2.0.0-rc.5, rc.6 or 2.1.0-rc.1, with unregistered torrents on:** torrents that are held because of a suspected
  outage stay held. They no longer turn up by themselves after 8 or 14 days. Release them, or switch on *Let go of
  torrents after a suspected outage*.

### New since 2.0.0-rc.6

- **Prowlarr as a second opinion.** When a tracker says that a torrent is gone, ArrJanitor can look for it on the
  tracker's own site. Still listed there: it is held back. If Prowlarr does not answer, everything works as without it.
  See [Prowlarr](docs/user/prowlarr.md).
- **"Show only"** for unregistered torrents: which ones a later version could remove without asking, and what became of
  them. This version removes none of them without your approval.
- **One full scan a day and a quick check every 3 hours.** The quick check looks at the torrents already on the list, asks
  only the download clients and never removes anything. New installations start with both.
- **Rare torrents:** ask before a torrent with few seeders is removed, for all trackers or per rule.
- **Suspected tracker outages** are held until the tracker works again or you release them; by time only if you switch
  that on. **For the first run switch it on with 2 days**, go through the list, then choose 14 days or switch it off.
- **Log events for a log server** (GELF or syslog), without torrent names unless you want them, and JSON lines on the
  container output.

## 2.1.0-rc.2 - 2026-12-30

Database migration 0013 runs at the first start, after a verified backup.

### Changed

- **A suspected tracker outage no longer ends by itself after 8 or 14 days.** These limits were fixed and documented
  only in passing. Now unregistered torrents that are held because of a suspected outage stay held until the tracker's
  other torrents work again or you release them.
- **New setting, off by default:** let them go after a number of days (14 filled in, 2 to 365). They are then offered as
  usual; 48 hours, a working tracker, Prowlarr and your approval still apply.
- **First run:** switch it on with 2 days, so that torrents that were deleted long ago turn up at once, go through the
  list, and then choose 14 days or switch it off. Do this while your trackers work. See [First
  run](docs/user/unregistered.md#first-run).

### Upgrade notes

- **Torrents that are held now stay held**, with the start they have. With 2.1.0-rc.1 they would have been offered after
  8 or 14 days; now release them, or switch the setting on. Approvals and torrents that are offered already are not
  affected.
- Real deletions that come in one by one never add up to a hold; that has not changed. While a tracker is held, though,
  others that it reports are held as well.

### Fixed

- Only torrents that had trouble and work again end a hold early. Removing one of the held torrents, letting one go or
  adding new ones does not free the others.
- When a hold ends because the tracker works again, only the torrents that were held start their waiting time again, not
  every unregistered torrent of that tracker.

### Documentation

- Every fixed limit of the outage guard is listed in [Fixed limits](docs/user/unregistered.md#fixed-limits), and the
  known limit says what it really is.

## 2.1.0-rc.1 - 2026-12-30

Database migration 0012 runs at the first start, after a verified backup.

### Upgrade notes

- **Everything new is off**, and nothing is decided differently until you switch it on. Your scan interval stays as it
  is; one full scan a day and rechecks are for you to switch on (*Settings > Schedule*). New installations start with
  both.
- The local log now has a line for every entry in Activity.

### Added

- **Prowlarr as a second opinion on unregistered torrents.** ArrJanitor looks on the tracker's own site whether the
  torrent is still listed. If it is, it is held back and an approval ends. If Prowlarr does not answer, everything works
  as before. See [Prowlarr](docs/user/prowlarr.md).
- **"Show only":** which unregistered torrents could be removed without asking, and a record of what became of each of
  them, above all of those that work again. This version removes none of them by itself.
- **Rechecks:** every 3 hours ArrJanitor looks at the torrents it already knows, without asking Sonarr, Radarr or Plex
  and without removing anything. **One full scan a day**, joined with the daily check at 04:00, finds, decides and
  removes. See [Scans and the scheduler](docs/user/modes.md#scans-and-the-scheduler).
- **Rare torrents:** ask before a torrent with few seeders is removed, globally or per rule. See [Rare
  torrents](docs/user/safety-rules.md#rare-torrents).
- **Log events for a log server** as GELF or syslog, over UDP, TCP or TLS, with stable field names and without torrent
  names unless you switch them on; JSON lines on the container output with `ARRJANITOR_LOG_FORMAT=json`. See
  [Logging](docs/user/logging.md).
- API: `/prowlarr`, `/logging`, `/unregistered/would-remove`, the settings `protect_rare`, `rare_max_seeders` and
  `unregistered_auto`, `rare_max_seeders` per rule, the candidate fields `seeders`, `rare`, `listing` and
  `auto_removal`.

## 2.0.0-rc.6 - 2026-12-29

Database migration 0011 runs at the first start, after a verified backup.

### Upgrade notes

- **Nothing is approved or removed because of the upgrade.** The new daily check is on by default, but it does nothing
  (no scan, no request to any service) until you approve something in advance. Everything else is decided exactly as in
  2.0.0-rc.5.
- **Check the container's `TZ` variable.** The daily check runs at 04:00 by that clock; without `TZ` that is UTC.
- Scripts: approving a `waiting` candidate is still refused (`409`) unless the request says `in_advance: true`.

### Added

- **Approve in advance.** Waiting candidates, replaced and unregistered ones, can be approved before they are ready, one
  by one or as a selection. They show the expected date, and a **daily check** removes them once every rule and safety
  check passes. Its time can be changed and it can be switched off; the dashboard shows the next check, how many are
  due, how many of them the limit per scan allows tonight and when the rest follow. An approval ends by itself, with the
  reason, when the removal would be worse than what you approved. It can be cancelled at any time. See [Approving in
  advance](docs/user/modes.md#approving-in-advance).
- **Force a removal.** Torrents that you pick (at most 50 at a time) can be removed before their seed time, ratio, grace
  period or the waiting time of unregistered torrents is over. You see a preview with the real numbers and a warning
  about hit and run, and confirm exactly that; a fresh scan checks it again and refuses if anything got worse.
  Exclusions, files still in use, data shared with other torrents, trackers with problems and unreadable sources are
  never overridden. See [Forcing a removal now](docs/user/modes.md#forcing-a-removal-now).
- Every candidate says whether it can be approved now, in advance or by force, and why not. An approval that was not
  carried out yet can be taken back.
- API: `in_advance` on approve, the verb `cancel`, `POST /candidates/force/preview`, `POST /candidates/force`,
  `GET /candidates/force/{id}`, the filter `advance`, `daily_check` on the dashboard, `timezone` in the system status.

### Changed

- While a scan reads Sonarr, Radarr, the clients and Plex, the database stays free, so your clicks no longer wait for
  it.

### Documentation

- Deluge setting against false "skipping tracker announce (unreachable)" errors, which made healthy trackers look
  broken: [Deluge: skipping tracker announce](docs/user/unregistered.md#deluge-skipping-tracker-announce-unreachable).

## 2.0.0-rc.5 - 2026-12-28

Database migration 0010 runs at the first start, after a verified backup.

### Upgrade notes

- **Nothing becomes eligible because of the upgrade, with one exception.** A torrent that ArrJanitor had recorded as
  *gone* from the client, and that is in the client now, used to be ignored for good. It is evaluated again: its old
  approval is void, its grace period starts anew, and it needs at least one more successful scan even if your rule has
  no grace period. If you do not want that, exclude the torrent.
- Some candidates that were eligible now **wait or ask for approval**, also in automatic mode: torrents without a
  tracker, and torrents holding video files that Sonarr or Radarr never imported.
- Runs that remove something take longer: ArrJanitor lists the clients again (5 seconds apart, 30 seconds if a known
  torrent is missing) and checks each removal.

### Added

- **Unregistered torrents** (off by default: *Rules > Find torrents that their tracker has deleted*). Torrents that the
  tracker says it deleted become candidates of their own kind. Every one needs your approval, in automatic mode too; you
  can approve a selection, and see before you confirm how many keep their data and how many do not. Seed time, ratio and
  grace do not apply, because the tracker no longer has the torrent. The message must be there in at least 3 scans and
  for 48 hours, and if many torrents of one tracker are reported at once they are held back. While a tracker has
  problems (part of its torrents time out or report errors) none of its torrents is offered, an approval already given
  is withdrawn, and the waiting time starts again when it works. How every tracker answered is shown. Tracker messages
  ArrJanitor does not know are listed, and you can mark them as *means removed* or *ignore*. Addresses, passkeys and IP
  addresses are cut out of messages before they are stored. See [Unregistered torrents](docs/user/unregistered.md).
- **One sentence per candidate** says what happened and what it waits for, with the real values; the same text in the
  UI and the API (`summary`).
- A note when the client's seeding clock seems to have started over. It never changes a decision.

### Changed

- **A torrent list is checked before it is trusted.** An empty list, a list missing many known torrents (at least 10 and
  10 %, or all of them), or a Deluge Web UI connected to another daemon stops every action. If the torrents are
  really gone, accept the new count on the download client.
- **Right before anything is removed the clients are listed again** until two lists agree, and everything is decided
  once more. A cross-seed added while the scan was running now protects its data.
- **Removals are confirmed.** A torrent the client still lists after its removal is reported as failed and not counted
  as freed space. In a group of cross-seeds the next removal waits for the confirmation of the previous one.
- **A torrent that disappears from a client keeps protecting the data it shared for 24 hours.** Deleting that data
  waits, an approval already given is withdrawn, and the candidate says why and until when.
- **Torrents holding video files that no recorded import accounts for** (for example a season pack of which only some
  episodes were imported) need your approval, in automatic mode too.
- **Torrents without a tracker wait** instead of falling under the default rule.
- Deluge: with several daemons configured and none connected, ArrJanitor no longer picks one.
- qBittorrent 5.2 and later: login works with the new answers.

### Fixed

- A malformed entry in a client's torrent list, or a Sonarr/Radarr queue that is read incompletely, is an error now. It
  was dropped silently before, and with it the protection that torrent or download gave.
- An approval never carries over when the reason for the removal changes.

## 2.0.0-rc.4 - 2026-12-27

No database migration: a 2.0.0-rc.2 or 2.0.0-rc.3 database (revision 0009) starts as it is; a 2.0.0-rc.1 database
(0006) migrates to 0009.

### Changed

- **An upgrade that stops half way continues instead of restoring.** Every migration step is one transaction, so a
  stopped migration leaves the database at the last step that completed, with nothing half-written. At the next
  start the app checks that (integrity check, every table, column and index of that step present, none of a later
  one), makes a fresh backup and migrates on from there. Nothing is restored, so nothing you changed in between is
  lost. 2.0.0-rc.3 restored the pre-upgrade backup instead, and stopped with exit code 4 when history or settings
  had changed since.
- A backup is restored automatically only for a **half-written database**, as builds before 2.0.0-rc.3 could leave
  (2.0.0-rc.2 on a full disk: an error such as `duplicate column name` in its log): the same checks as in rc.3
  apply (verified backup of that revision or older, no newer runs, Activity entries, settings, sources, rules or
  password), else exit code 4 with the database unchanged.
- A **stale migration marker** (`/config/arrjanitor.db.migrating` left after a completed upgrade, after going back
  to an older version by hand, or empty or unreadable) no longer stops the app with exit code 4: next to a
  consistent database it is renamed to `arrjanitor.db.stale-marker-<UTC time>` for the log and the app starts. A
  leftover `arrjanitor.db.migrating.tmp` is removed.
- **Loop guard:** a migration that fails twice in a row with nothing new in between stops with exit code 4; the log
  says the database is fine and to delete the marker after fixing the cause (for example disk space), not to
  restore a backup. A Docker restart loop then changes nothing.
- `restore-backup` compares settings one by one: settings the new version added with their default values are no
  change, so restoring the pre-upgrade backup after a completed upgrade no longer needs `--force` unless you changed
  something since.

### Known limits

- `restore-backup --force` and an automatic restore of a half-written database still lose what changed after the
  backup (it stays in the `arrjanitor.db.failed-<UTC time>` copy); without `--force` both refuse first.
- With a Docker restart policy, exit code 4 makes Docker restart the container again and again; each start stops the
  same way and changes nothing.
- On a file system without `flock` the check for a second container on the same `/config` is skipped with a
  warning. Two containers on one `/config` folder are not supported.
- `arrjanitor.db.stale-marker-*` files are kept for the log; delete them at any time.

## 2.0.0-rc.3 - 2026-12-27

No database migration: a 2.0.0-rc.2 database (revision 0009) starts as it is; a 2.0.0-rc.1 database (0006) migrates
to 0009 as with rc.2.

### Fixed

- A database migration that stops half way (the disk fills up during the migration, or the container is killed in
  that second) no longer leaves a database that does not start (`duplicate column name` / `table ... already exists`).
  Every migration step now commits together with its version number or not at all. While a migration runs,
  `/config/arrjanitor.db.migrating` names the verified backup made just before it; in rc.3, if the next start found
  that file, it kept the database aside as `arrjanitor.db.failed-<UTC time>`, restored the backup into it and ran
  the migration once more (2.0.0-rc.4 continues from the last completed step instead and restores nothing). A
  database that 2.0.0-rc.2 left half-migrated is recovered from the clean backup in the backups folder.

### Added

- `arrjanitor restore-backup [FILE] [--force]`: lists the backups (each checked by SQLite) or restores one while the
  app is stopped, keeping the current database aside (`docs/user/install.md`, "Upgrading").
- Exit code 4 when an interrupted migration cannot be recovered automatically (missing or damaged backup, history or
  settings changed since the backup, the second attempt failed too, no space for the copy kept aside, another
  container using the same `/config`); the database is left as it is and the log gives the steps. In 2.0.0-rc.4
  exit code 4 is limited to half-written databases, the loop guard and a second container. Exit code 3 stays
  "startup failed" for other reasons.
- The app holds a lock on `/config/arrjanitor.db.lock` while it runs; `restore-backup` refuses while it is held.

### Changed

- `reset-password` refuses while a migration marker exists (a migration is running or did not finish).
- Free space to have before an upgrade: three times the database size (was twice): backup, migration, and the copy
  kept aside if a migration has to be recovered.

### Known limits

- The automatic restore never discards changes: when the database has runs, Activity entries, settings, sources,
  rules or a password changed after the backup, it stops with exit code 4 (in rc.3 also after an ordinary
  interrupted upgrade and with a stale marker; fixed in 2.0.0-rc.4). `restore-backup --force` then restores
  anyway and those changes are lost (they stay in the `.failed-` copy).
- With a Docker restart policy (`--restart unless-stopped`), exit code 4 makes Docker restart the container again and
  again; each start stops the same way and changes nothing. Stop the container before `restore-backup`.
- On a file system without `flock` (some network shares) the check for a second container on the same `/config` is
  skipped with a warning in the log. Two containers on one `/config` folder are not supported.
- A database half-migrated by 2.0.0-rc.2 one step after its only clean backup (0006 -> 0007 committed, then 0008
  stopped) is restored from the 0006 backup; nothing is lost because such a database never started, and the history
  and settings checks above still apply.

## 2.0.0-rc.2 - 2026-12-27

### Added

- Optional cleanup of superseded cross-seeds (setting **Clean up cross-seeds**, `clean_cross_seeds`, off by default).
  A torrent that no Sonarr/Radarr grabbed becomes a candidate only when every media file in it matches a file
  (name and size) of an arr-grabbed torrent and every one of those torrents is superseded. It then follows its own
  tracker's rule, grace, exclusions, approval and cap. The proof is stored, so it survives removal of the original;
  if the same release becomes current again, the cross-seed is kept. Torrents in one client that hold the same data
  are removed together and the data is deleted once, when all of them are eligible (see `docs/SPEC.md` 5.6). Space
  is not always freed: see the limits below. With the setting off, cross-seed detection does not run.
- API: `clean_cross_seeds` setting; `is_cross_seed` and `cross_seed_parents` on candidates and torrents;
  `GET /candidates?cross_seed=` and `GET /torrents?cross_seed=`; `data_group` on candidates (the torrents removed
  together with it, their status and which of them the group waits for); data group ids on action audit entries
  (`group`, `GET /audit?group=`), a `group_aborted` audit entry naming the cause when a group stops, and
  `groups` / `groups_aborted` in run stats; `cross_seeds` in run stats; `shares_data_with_unread_clients` on
  candidates. Database migrations 0007, 0008 and 0009 (applied at start, with a verified backup).

### Changed

- Disabled or removed download clients still protect data: their last-seen torrents (removed clients: for 30 days)
  are compared with every torrent whose data would be deleted, and a match removes the torrent without its data
  (reason "Data may be used by a torrent in a client that was not read"). This applies whether or not cross-seed
  cleanup is on. A client whose read fails still makes the scan partial, so nothing runs.
- Download-client file lists are read strictly: a file whose size the client does not give usably counts as unknown
  (protective: it can share data, it never proves a cross-seed); a torrent whose list is unusable as a whole (a
  file without a name) is shown with the problem, its data is never deleted, and it is checked again every scan. The
  rest of the client is read normally. API: `file_list_problem` on torrents.
- Run stats count actions that were not attempted (an earlier failure stopped their client or data group) as
  `actions_aborted`, no longer as `actions_failed`.
- `RunStats.arr_grabbed` counts torrents an arr grabbed, by the grab check. Cross-seeds are never counted here; they
  have their own count, `cross_seeds`.

### Fixed

- **Database damage after an upgrade (also in rc.1).** The pre-migration backup copied the live database file
  inside the server process, which dropped SQLite's file locks; the next process that opened the database (the
  documented `reset-password` while the container runs, or a `sqlite3` read) could then damage it ("database disk
  image is malformed", the container no longer starts). The backup now uses SQLite's online backup API and is
  verified with `integrity_check`; the migration runs on its own connection pool, closed before serving. Every start
  checks the database first and refuses to serve a damaged one, naming the newest backup in the log.
  `reset-password` refuses a damaged database. Upgrading from rc.1 is safe: the fixed code is what runs the
  migration.
- Action entries of a data group in the audit log are in execution order, also across clients.
- A pre-migration backup that fails (full disk) no longer leaves an empty file in the backups folder; the backup is
  written as `.part`, checked, then renamed. The "newest backup" named in error messages is the newest one that is
  an intact database.
- A file list in which the client did not report a file's size is fetched again every scan (no longer kept from
  the cache), so a size reported later is picked up; torrents show how many sizes are unknown
  (`file_sizes_unknown`).
- Starting a scan right after the previous one shows as finished no longer fails with "a run is in progress".

### Known limits

- Cross-seed matching is by file name and exact size; renamed files are not matched.
- An original that ArrJanitor never saw in a client proves nothing: its cross-seeds stay.
- A cross-seed in another download client is removed without its data (its files may be the original's files under
  another mount); its space is not freed. Library hardlinks (the arr imported by hardlink) keep blocks in use too.
- The action cap counts every member of a data group; a group larger than the cap waits until the cap is raised.
- If one member of a data group stops being a candidate, the other members are removed without their data at once.
- Torrents added to a client after it was disabled are unknown to ArrJanitor and cannot protect data.
- A database migration that stops half way (the disk fills up during the migration itself, or the container is
  killed in that second) leaves a database that does not start again (`duplicate column name` / `table ... already
  exists` in the log). Have free space of at least twice the database size before upgrading; if it happens, restore
  the pre-upgrade backup from the backups folder (`docs/user/install.md`, "Going back to an older version") and start
  again. Fixed in 2.0.0-rc.3.


## 2.0.0-rc.1 - 2026-12-27

First release candidate of ArrJanitor v2.

### What it does

ArrJanitor finds torrents that Sonarr or Radarr have **superseded** (every episode or movie they fed was
replaced by an imported newer file) and removes them from the download client once your private-tracker
seeding rules allow it.

- Any number of Sonarr (v4) and Radarr (v5 and later) instances; download clients Deluge 2.x, qBittorrent and
  Transmission.
- Safety rules matched by tracker: minimum seed time, minimum ratio ("both" or "either"), grace period from
  the moment of replacement; label and hash exclusions; a cap on actions per run.
- Cross-seeds: data that another torrent still uses (same or other client) is never deleted; the torrent is
  removed without data, or skipped (global setting).
- Optional Plex check: a torrent stays while Plex still lists a file from it, including in-place upgrades
  until Plex has rescanned; torrents kept this way are listed and counted.
- Modes: report only (default, changes nothing), manual approval, automatic. Actions: remove with data,
  remove and keep data, pause, add a label/tag. Dry runs everywhere.
- A scan with any unreadable source (arr, client, Plex) executes nothing.
- File lists are fetched in small batches over several scans and cached; no data is deleted until all file
  lists are known.
- Web UI, REST API under `/api/v1` (`X-Api-Key`), audit log of every decision and action, scheduled and
  on-demand scans.
- Docker image (PUID/PGID/UMASK/TZ) and Unraid template; everything is stored in `/config`.
- Security: one-time setup token for the first account, Host allow-list, strict browser security headers,
  owner-only file permissions, masked secrets, login rate limit.
- Cross-seeds in another directory of the same client with the same files (a possible symlink copy) keep their
  data by default; a setting declares that your cross-seed tool uses hardlinks or copies, after which the data is
  deleted and the space shown is "up to" (the other hardlink may keep it). This changes earlier test builds, which
  treated such copies as separate data.
- An approval covers only the action shown when you approved it (or a less destructive one); if the action later
  becomes more destructive, the candidate asks for approval again.
- `arrjanitor reset-password` inside the container for a locked-out owner (`docker exec -it -u <PUID>:<PGID>
  <container> arrjanitor reset-password`).

### Breaking

- **Complete rewrite** of the 2020 script (`ArrJanitor.py`, kept for reference in `legacy/`). Nothing from
  the script is reused or imported: its settings at the top of the file (URLs, API keys, `days_to_seed`) must
  be entered again in the web UI, where seeding rules are per tracker instead of a single day count.
- The script removed replaced torrents (with their data) automatically after `days_to_seed`. v2 starts in
  **report only** mode and deletes nothing until you change the mode.

### Known limitations

See `docs/RELEASE_CHECKLIST.md` section 3 and `docs/user/faq.md`. In short: Transmission servers that only
accept JSON-RPC 2.0 are not supported; Radarr rename records are not yet checked against a real sample;
qBittorrent file lists cost one request per torrent; Plex is the only media server; Plex trash keeps
torrents until emptied; no database downgrade (restore the pre-upgrade backup instead); link types (symlink,
hardlink, copy) cannot be detected, so same-client copies are kept unless you declare hardlinks; reclaimable space
is an upper bound.

### Known issues

- The candidate detail and approval screens show the raw action value in the eligibility reason (for example
  "action: remove_with_data; may not free space ...") instead of the label "Remove torrent and data". Cosmetic; the
  planned action itself is shown correctly above it.
