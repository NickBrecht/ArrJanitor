# Changelog

Versions follow SemVer for the image, the git tag and the UI (`2.0.0-rc.1`); the Python package uses the
equivalent PEP 440 form (`2.0.0rc1`). The API compatibility promise is in `docs/SPEC.md` section 8 ("API
stability"), the database migration policy in section 3.

## 2.0.0-rc.2 - 2026-12-27

### Added

- Optional cleanup of superseded cross-seeds (setting **Clean up cross-seeds**, `clean_cross_seeds`, off by default).
  A torrent that no Sonarr/Radarr grabbed becomes a candidate only when every media file in it matches a file
  (name and size) of an arr-grabbed torrent and every one of those torrents is superseded. It then follows its own
  tracker's rule, grace, exclusions, approval and cap. The proof is stored, so it survives removal of the original;
  if the same release becomes current again, the cross-seed is kept. Torrents that hold the same data are removed
  together, so the space is actually freed (see `docs/SPEC.md` 5.6). With the setting off nothing changes.
- API: `clean_cross_seeds` setting; `is_cross_seed` and `cross_seed_parents` on candidates and torrents;
  `GET /candidates?cross_seed=` and `GET /torrents?cross_seed=`; `data_group` on candidates (the torrents removed
  together with it, their status and which of them the group waits for); data group ids on action audit entries
  (`group`, `GET /audit?group=`), a `group_aborted` audit entry naming the cause when a group stops, and
  `groups` / `groups_aborted` in run stats. Database migrations 0007 and 0008 (applied at start, with a backup).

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
