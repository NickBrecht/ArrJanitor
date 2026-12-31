# Upgrading

How to move to a new version, what ArrJanitor does with its database while it upgrades, and what to do if an
upgrade stops half way. The short version: check free space, pull the new tag, recreate the container, read the
log once.

## Steps

1. Read the release notes in [CHANGELOG.md](../../CHANGELOG.md).
2. Check that `/config` has enough [free space](#free-space).
3. Get the new image and recreate the container.
   - On a moving tag such as `:latest` (the Unraid template's default): Unraid shows *update ready* on the Docker tab; click
     it, or pull the image and recreate the container.
   - On a pinned version such as `:2.1.1`: change the tag to the new version (Unraid: edit the container,
     change *Repository*, **Apply**).

   From `:rc` you can change to `:latest` at any time while the newest version is a final release. The tags are explained in [Install](install.md#image-tags).
4. Watch the log for the first start. If the database needs a migration you see
   `database backed up to /config/backups/... before migration` and then `database migrated <old> -> <new>`.

Do not copy `/config/arrjanitor.db` with a file backup job while the container runs (the copy can be incomplete):
stop the container first, or use the files in the backups folder. At every start the app checks the database; if
it is damaged, it does not start and its log names the newest backup to restore (see
[Going back to an older version](#going-back-to-an-older-version)).

Release notes that need your attention are under *Upgrade notes* in the [CHANGELOG](../../CHANGELOG.md).

## Free space

Have free space of at least **three times the database size** in `/config` before upgrading: one copy for the
backup, room for the migration itself, and one more copy in case an interrupted migration has to be recovered. If
the backup cannot be written (disk full), the app does not migrate and does not start, and leaves no partial backup
file; free some space and start it again. On Unraid, `/mnt/user/appdata` usually lives on the cache pool: check the
cache pool's free space, not the array's.

## Backups

Before a migration the database is copied with SQLite's own backup function, and the copy is checked
(`integrity_check`) before the migration starts; a copy that fails the check is deleted and the app does not
migrate. The copies stay in `/config/backups/` (`arrjanitor-<revision>-<UTC time>.db`) until you delete them. A start
that needs no migration makes no backup.

## If an upgrade stops half way

For example the disk fills up during the migration, or the container is killed in that second. Since 2.0.0-rc.3
every migration step is one transaction: a step either completes together with its version number or leaves no
trace. While a migration runs, the file `/config/arrjanitor.db.migrating` names the backup made just before it.

At the next start, if that file is there and the database checks ok (every table, column and index of the last
completed step present, nothing of a later one), **nothing is restored**: the app renames the file to
`arrjanitor.db.stale-marker-<UTC time>` for the log, makes a fresh backup and migrates on from the last completed
step. The same happens with an empty or unreadable marker file, and when you went back to an older version by hand
and left the file in place. Nothing you changed in the meantime is lost.

A backup is restored automatically only for a **half-written database**, which builds before 2.0.0-rc.3 could leave
(2.0.0-rc.2 on a full disk; its log shows `duplicate column name` or `table ... already exists`). The app then checks
the clean backup in the backups folder, keeps the database as it is in `/config/arrjanitor.db.failed-<UTC time>`,
restores the backup and runs the migration again, once. The log says what was done.

A leftover `arrjanitor.db.migrating.tmp` (a marker that was being written when the container stopped) is removed at
the next start. You can delete `arrjanitor.db.stale-marker-*` files at any time.

## Exit code 4 and `restore-backup`

The app stops with **exit code 4**, and leaves the database exactly as it is, when it cannot go on safely:

- a half-written database whose backup is missing or damaged, or that has runs, Activity entries, settings,
  sources, rules or a password changed after the backup was made (restoring would lose them);
- not enough space to keep the current database aside before a restore;
- another ArrJanitor container using the same `/config` folder;
- a migration that failed twice in a row with nothing new in between. Here the database is fine and the log says
  so: free space if the log says the disk is full, delete `/config/arrjanitor.db.migrating` and start again. **Do
  not restore a backup** in this case.

Otherwise the log names the reason and these steps:

1. Stop the container. With a restart policy such as `--restart unless-stopped` (or `restart: unless-stopped` in
   Compose), Docker keeps restarting it; every start stops the same way and changes nothing, but stop it before the
   next steps. The Unraid template sets no restart policy: there the container stays stopped.
2. Free disk space if the log says the disk is full.
3. List the backups, each checked by SQLite (run as the app user; `99:100` on Unraid):

   ```bash
   docker run --rm -u 99:100 -v /mnt/user/appdata/arrjanitor:/config --entrypoint arrjanitor \
     ghcr.io/nickbrecht/arrjanitor:latest restore-backup
   ```

   Use the same image tag as your container (`:latest`, or the version you pinned).

4. Restore the newest backup marked `ok` of the revision you upgraded from (the file name holds the revision,
   `arrjanitor-<revision>-<UTC time>.db`): the same command with the path at the end, for example
   `... restore-backup /config/backups/arrjanitor-0006-20261227T120000Z.db`. The current database is kept as
   `arrjanitor.db.failed-<UTC time>`. `restore-backup` refuses while the app is running, and refuses when the
   database has newer runs or Activity entries, or settings, sources, rules or a password changed since the backup,
   unless you add `--force` (those changes are then lost; they are still in the `.failed-` copy). Settings that a
   new version added with their default values do not count as changes.
5. Start the container again: it backs up and migrates once more.

Exit code 3 means the start failed for another reason (for example a damaged database with no migration involved);
the log says which. You can delete the `arrjanitor.db.failed-*` copies once the app runs again as it should.

## Going back to an older version

The app does not downgrade its database. To roll back:

1. Stop the container.
2. Restore the backup made before the upgrade with `restore-backup` ([above](#exit-code-4-and-restore-backup)),
   which keeps the current database aside and checks the backup first. By hand instead: move
   `/config/arrjanitor.db`, `arrjanitor.db-wal` and `arrjanitor.db-shm` out of the way (keep them; never leave an
   old `-wal` file next to a restored database), delete `/config/arrjanitor.db.migrating` if it exists, and copy the
   backup to `/config/arrjanitor.db`.
3. Start the older image. A moving tag such as `:latest` points at the new version, so pin the older version's tag
   (for example `:2.1.0-rc.2`; Unraid: change *Repository*).

Changes made after the upgrade (settings, decisions, Activity entries) are not in the backup.
