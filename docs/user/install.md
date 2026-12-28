# Installing ArrJanitor

ArrJanitor is a single container: one HTTP port (**8484**), with all state in **`/config`**.

> No image is published yet (`ghcr.io/nickbrecht/arrjanitor` will hold it). Until then, build the image
> yourself (see the end of this page) and use your local tag in place of the ghcr.io name.

## Container settings

| Setting | Default | Notes |
|---|---|---|
| Port | `8484` | Web UI and REST API. Not used by any common *arr or download-client app. |
| `/config` | | SQLite database, logs, pre-upgrade database backups. **Contains your API keys and passwords.** |
| `PUID` / `PGID` | `99` / `100` | User and group the app runs as (Unraid: nobody/users). `0` is refused: the app never runs as root. |
| `UMASK` | `022` | umask for files the app creates. |
| `TZ` | `Etc/UTC` | Only affects log timestamps. Data is stored in UTC and the UI shows your browser's local time. |
| `ARRJANITOR_ALLOWED_HOSTS` | (empty) | Host names you open the UI with, comma separated (`tower.local,aj.example.org`; `*.example.org` = subdomains only). Needed only for host names and reverse proxies: IP addresses and `localhost` always work. Requests with any other `Host` get *400 invalid_host* (protects against DNS rebinding). `*` turns the check off (not recommended). |
| `ARRJANITOR_SECURE_COOKIES` | `false` | Set `true` only behind an HTTPS reverse proxy. |
| `ARRJANITOR_LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error`. |

At start-up the container fixes the ownership of `/config` to `PUID:PGID` where needed, then drops to that
user with no capabilities and `no_new_privs`. It also works with `--user UID:GID`, a read-only root
filesystem (`--read-only`) and `--cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add FOWNER`.

The image has a `HEALTHCHECK` on `/api/v1/health`. `docker ps` shows `healthy` within about 30 seconds.

## Unraid

The template is `unraid/arrjanitor.xml`. Until ArrJanitor is listed in Community Applications:

1. Copy the file to the flash drive: `/boot/config/plugins/dockerMan/templates-user/my-ArrJanitor.xml`.
2. **Docker** tab > **Add Container** > pick **ArrJanitor** from the *Template* list.
3. Check the defaults: port 8484, `/config` -> `/mnt/user/appdata/arrjanitor`, PUID 99, PGID 100,
   UMASK 022. Under *Show more settings*, set `TZ` to your time zone.
4. **Apply**. Open the container's **Logs** and copy the line `Setup token: ...` (the token is also in
   `/mnt/user/appdata/arrjanitor/setup-token`).
5. Use **WebUI** from the container's menu, paste the token and create the admin account
   (see [First run](first-run.md)). If you open the UI as `http://tower.local:8484` instead of by IP, add
   `tower.local` to *Allowed host names* first.

ArrJanitor does not need access to your media or download folders. It only talks to Sonarr, Radarr and
the download clients over their APIs, so it needs no other path mappings.

The template adds `--security-opt=no-new-privileges:true`. Keep `/mnt/user/appdata/arrjanitor` out of any
SMB or NFS export, because the database holds your API keys.

## Docker

```bash
docker run -d --name arrjanitor \
  -p 8484:8484 \
  -v /srv/appdata/arrjanitor:/config \
  -e PUID=1000 -e PGID=1000 -e TZ=Europe/London \
  --security-opt no-new-privileges \
  --restart unless-stopped \
  ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.4
```

Compose:

```yaml
services:
  arrjanitor:
    image: ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.4
    container_name: arrjanitor
    ports:
      - "8484:8484"            # use "127.0.0.1:8484:8484" if only a local reverse proxy should reach it
    volumes:
      - /srv/appdata/arrjanitor:/config
    environment:
      PUID: "1000"
      PGID: "1000"
      UMASK: "022"
      TZ: Europe/London
    security_opt:
      - no-new-privileges:true
    restart: unless-stopped
```

If Sonarr, Radarr and your download client run in the same Docker network, add ArrJanitor to that network
and use their container names in URLs (`http://sonarr:8989`).

## Reverse proxy

ArrJanitor serves from the root path only (no URL base yet), so give it its own (sub)domain:

- add the proxy's public name to `ARRJANITOR_ALLOWED_HOSTS` (otherwise every request gets *400 invalid_host*);
- set `ARRJANITOR_SECURE_COOKIES=true` when the proxy terminates HTTPS;
- the app does not trust `X-Forwarded-For`, so all clients appear with the proxy's IP. The login limit (10 failed
  attempts per 5 minutes) is then shared by everyone, and a stranger hammering the login page can lock you out for
  5 minutes. Put the proxy's own authentication (or a VPN) in front if it is reachable from the internet.

## Building the image yourself

From a clone of the repository:

```bash
docker build -t arrjanitor:local .
docker/smoke-test.sh arrjanitor:local     # optional: checks health, uid, /config ownership, restart
```

The build is multi-stage: Node builds the web UI from `frontend/package-lock.json`, `uv` installs the backend
from `backend/uv.lock`, and the final image is `python:3.13-slim` plus the app (about 250 MB on disk, about
60 MB compressed). Base images are pinned by digest.

## Upgrading

Pull the new image (a new version tag, e.g. `2.0.0-rc.4`; release candidates are never tagged `latest`) and
recreate the container. See [CHANGELOG.md](../../CHANGELOG.md) for what changed. Database migrations run at start-up. When a migration is
needed, the old database is first copied to `/config/backups/arrjanitor-<old revision>-<UTC time>.db`.

Do not copy `/config/arrjanitor.db` with a file backup job while the container runs (the copy can be incomplete);
stop the container first, or use the files in the backups folder. `reset-password` is safe while the container
runs. At every start the app checks the database; if it is damaged it does not start and its log names the newest
backup to restore (see "Going back to an older version" for the steps).

**Free space.** Make sure `/config` has free space of at least **three times the database size** before upgrading:
one copy for the backup, room for the migration itself, and one more copy in case an interrupted migration has to
be recovered (below). If the backup cannot be written (disk full), the app does not migrate and does not start, and
leaves no partial backup file; free some space and start it again. On Unraid, `/mnt/user/appdata` usually lives on
the cache pool: check its free space, not the array's.

**An upgrade that stops half way** (the disk fills up during the migration, or the container is killed in that
second). From 2.0.0-rc.3 every migration step is one transaction: a step either completes with its version number or
leaves no trace. While a migration runs, the file `/config/arrjanitor.db.migrating` names the backup made just before
it. If the app finds that file at the next start and the database checks ok, nothing needs restoring: the database
is at the last step that completed, so the app keeps the file as `arrjanitor.db.stale-marker-<UTC time>` for the
log and, if the upgrade is not complete yet, makes a fresh backup and migrates on from there. The same happens with an empty or unreadable marker file, and
when you went back to an older version by hand and left the file in place. Nothing you changed in the meantime is
lost.

A backup is restored automatically only when the database holds tables or columns of a migration that did not
finish, which 2.0.0-rc.2 left behind (an error such as `duplicate column name` or `table ... already exists` in its
log): the app checks the clean backup in the backups folder, keeps the database as it is in
`/config/arrjanitor.db.failed-<UTC time>`, restores the backup and runs the migration again, once. The log says what
was done.

The app stops instead, with **exit code 4**, and leaves the database as it is when it cannot do the above safely:
such a half-migrated database whose backup is missing or damaged, or that has runs, Activity entries, settings,
sources, rules or a password changed after the backup was made (restoring would lose them); not enough space to
keep the current database aside; another ArrJanitor container using the same `/config` folder; or a migration that
failed twice in a row. In the last case the database is fine and the log says so: free space if the log says the
disk is full, delete `/config/arrjanitor.db.migrating` and start again; do not restore a backup. In the other cases
the log names the reason and these steps:

1. Stop the container. With a restart policy such as `--restart unless-stopped` (or `restart: unless-stopped` in
   Compose), Docker keeps restarting it; every start stops the same way and changes nothing, but stop it before the
   next steps. The Unraid template sets no restart policy: there the container stays stopped.
2. Free disk space if the log says the disk is full.
3. List the backups, each checked by SQLite (run as the app user; `99:100` on Unraid):

   ```bash
   docker run --rm -u 99:100 -v /mnt/user/appdata/arrjanitor:/config --entrypoint arrjanitor \
     ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.4 restore-backup
   ```

4. Restore the newest backup marked `ok` of the revision you upgraded from (the file name holds the revision:
   `arrjanitor-<revision>-<UTC time>.db`): the same command with the path at the end, for example
   `... restore-backup /config/backups/arrjanitor-0006-20261227T120000Z.db`. The current database is kept as
   `arrjanitor.db.failed-<UTC time>`. It refuses while the app is running, and refuses a database with newer history
   or changed settings unless you add `--force` (those changes are then lost; they are still in the `.failed-` copy).
5. Start the container again: it backs up and migrates once more.

A leftover `arrjanitor.db.migrating.tmp` (a marker that was being written when the container stopped) is removed at
the next start. You can delete `arrjanitor.db.stale-marker-*` files at any time.

Exit code 3 means the start failed for another reason (for example a damaged database with no migration involved);
the log says which. You can delete the `arrjanitor.db.failed-*` copies once the app runs again as it should.

**Going back to an older version.** The app does not downgrade its database. To roll back:

1. Stop the container.
2. Move `/config/arrjanitor.db`, `arrjanitor.db-wal` and `arrjanitor.db-shm` out of the way (keep them; never
   leave an old `-wal` file next to a restored database), and delete `/config/arrjanitor.db.migrating` if it exists.
3. Copy the backup made before the upgrade to `/config/arrjanitor.db`. From 2.0.0-rc.3, `restore-backup` (above)
   does steps 2 and 3 for you, with the checks. Settings the new version added with their default values do not
   count as changes; if you changed anything since the upgrade (settings, sources, rules, the password, or new runs
   and Activity entries), it asks for `--force`, and those changes are then only in the
   `arrjanitor.db.failed-<time>` copy.
4. Start the older image.

Changes made after the upgrade (settings, decisions, audit entries) are not in the backup.

## Locked out (forgotten password)

Set a new admin password from inside the container, **as the app user** (the PUID/PGID you configured; 99:100 on
Unraid). The server can keep running:

```bash
docker exec -it -u 99:100 arrjanitor arrjanitor reset-password
```

It asks for the new password twice (8 to 256 characters), logs every browser out and records the change in
Activity. For scripts, pipe the password in with `--password-stdin`; `--username NAME` picks the account (by default
the only one). On Unraid, use the container's *Console* only if it runs as the app user; otherwise use the command
above from the Unraid terminal.

- Run as **root** (plain `docker exec` without `-u`), it refuses and prints the exact `-u <uid>:<gid>` to use, because
  files root creates in `/config` would lock the app out of its own database.
- Before first-run setup there is no account to reset: use the setup token from the log instead.
- After too many wrong logins, the login lockout ends by itself within 5 minutes.

## Uninstalling

Remove the container and delete the `/config` folder. ArrJanitor stores nothing anywhere else, and it does
not change Sonarr, Radarr or your download client except for the removals, pauses or labels it performed.
