# Changelog

Versions follow SemVer for the image, the git tag and the UI (`2.0.0-rc.1`); the Python package uses the
equivalent PEP 440 form (`2.0.0rc1`). The API compatibility promise is in `docs/SPEC.md` section 8 ("API
stability"), the database migration policy in section 3.

## 2.0.0-rc.3 - 2026-12-27

No database migration: a 2.0.0-rc.2 database (revision 0009) starts as it is; a 2.0.0-rc.1 database (0006) migrates
to 0009 as with rc.2.

### Fixed

- A database migration that stops half way (the disk fills up during the migration, or the container is killed in
  that second) no longer leaves a database that does not start (`duplicate column name` / `table ... already exists`).
  Every migration step now commits together with its version number or not at all. While a migration runs,
  `/config/arrjanitor.db.migrating` names the verified backup made just before it; if the next start finds that
  file, it keeps the database aside as `arrjanitor.db.failed-<UTC time>`, restores the backup into it and runs the
  migration once more. A database that 2.0.0-rc.2 left half-migrated is recovered the same way from the clean backup
  in the backups folder.

### Added

- `arrjanitor restore-backup [FILE] [--force]`: lists the backups (each checked by SQLite) or restores one while the
  app is stopped, keeping the current database aside (`docs/user/install.md`, "Upgrading").
- Exit code 4 when an interrupted migration cannot be recovered automatically (missing or damaged backup, history or
  settings changed since the backup, the second attempt failed too, no space for the copy kept aside, another
  container using the same `/config`); the database is left as it is and the log gives the steps. Exit code 3 stays
  "startup failed" for other reasons.
- The app holds a lock on `/config/arrjanitor.db.lock` while it runs; `restore-backup` refuses while it is held.

### Changed

- `reset-password` refuses while a migration marker exists (a migration is running or did not finish).
- Free space to have before an upgrade: three times the database size (was twice): backup, migration, and the copy
  kept aside if a migration has to be recovered.

### Known limits

- The automatic restore never discards changes: when the database has runs, Activity entries, settings, sources,
  rules or a password changed after the backup, it stops with exit code 4. `restore-backup --force` then restores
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
