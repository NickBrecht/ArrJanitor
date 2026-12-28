# First run

> Each step names the UI screen and the REST call that does the same. Interactive API docs:
> `http://<host>:8484/api/v1/docs`.

## 1. Create the admin account with the setup token

A fresh install only accepts the first-run setup with a **one-time setup token**, so nobody else on your network
can claim the admin account before you do. Get it from either place:

- the container log: `docker logs arrjanitor 2>&1 | grep "Setup token"` (Unraid: the container's **Logs**);
- the file `/config/setup-token` (Unraid: `/mnt/user/appdata/arrjanitor/setup-token`).

Open `http://<host-ip>:8484`, paste the token, and pick a username and a password of at least 8 characters.
The token stays the same across restarts until setup is done, then the file is deleted and the token stops
working. Ten wrong tokens or passwords from one address lock that address out for 5 minutes.

If the page only shows *400 invalid_host*, you opened it by a host name that is not in
`ARRJANITOR_ALLOWED_HOSTS`: use the IP address, or add the name (see [Install](install.md)).

API: `POST /api/v1/auth/setup {"setup_token": "...", "username": "...", "password": "..."}`.

## 2. Get an API key (only for scripts)

The UI uses a login session. Scripts and other tools use the `X-Api-Key` header. A key is generated at first
start, but it is shown only when you regenerate it: **Settings > API key > Regenerate**. The new key is
displayed once.

API: `POST /api/v1/settings/api-key/regenerate` (from a logged-in session).

## 3. Add Sonarr and Radarr

**Instances** screen: name, type, URL (for example `http://192.168.1.10:8989`, or `http://sonarr:8989`
inside a Docker network) and the API key from *Sonarr > Settings > General*. Use **Test** before saving.
Add as many as you have, such as `sonarr`, `sonarr-anime` and `radarr-4k`.

API: `POST /api/v1/instances {"name","kind":"sonarr|radarr","url","api_key"}`, then
`POST /api/v1/instances/{id}/test`.

URLs must be plain `http(s)://host[:port][/base]`, with no user:password, query string or fragment.
Link-local and cloud-metadata addresses are refused.

## 4. Add your download client

**Download clients** screen: Deluge 2.x (Web UI URL, usually port 8112, and the Web UI password), qBittorrent
(Web UI URL and login) or Transmission (RPC URL and login).

API: `POST /api/v1/download-clients {"name","kind":"deluge|qbittorrent|transmission","url","username","password"}`.

## 4b. Optional: add Plex

**Media servers** screen. With a Plex server added, a torrent is never removed while Plex still lists a file
that came from it. See [Plex check and path mappings](plex.md).

## 5. Look at the default rule

**Rules** screen. The default rule applies to every tracker that no other rule matches:

| Setting | Default |
|---|---|
| Minimum seed time | 336 h (14 days) |
| Minimum ratio | 1.0 |
| Requirement | **either** one is enough |
| Grace period after being replaced | 96 h (4 days) |
| Action | remove torrent **and data** |

Add a rule per private tracker with that tracker's real requirements. See
[How the safety rules work](safety-rules.md).

## 6. Scan in report mode

ArrJanitor starts in **Report only** mode: it never changes anything. Press **Scan now** (or
`POST /api/v1/runs {}`) and open **Candidates**. Each superseded torrent is listed with its status and the
reasons:

- `waiting`: superseded, but the rule is not met yet (grace period, seed time or ratio). Shows when it
  becomes eligible, if that can be predicted.
- `eligible`: would be acted on in automatic mode.
- `kept`: superseded but protected for good (a label exclusion, or the cross-seed "skip" policy).
- `waiting` with *"Waiting for torrents with the same data"*: only with cross-seed cleanup on (below); the torrent
  is removed together with the cross-seeds that hold the same data, once they meet their own rules.

The **Torrents** view explains why every other torrent is kept: `still_current`, `not_grabbed_by_arr`,
`never_imported`, `not_complete`, `in_arr_queue`, and so on.

**Cross-seeds** (torrents Sonarr/Radarr did not grab) are kept by default. If you want superseded cross-seeds
cleaned up too, turn on **Rules > Global safety > Clean up cross-seeds** after your first scans: a cross-seed is
then removed only when every file in it is proven to be an old version, under its own tracker's rule, together with
the torrents that share its data. Read [Cross-seeds and cross-seed cleanup](cross-seeds.md)
first, and look at the candidates in report mode before you switch to automatic.

Use **Dry run** on the dashboard (`POST /api/v1/runs {"dry_run": true}`) to see exactly which actions automatic mode
would take. It is recorded in the audit log as a dry run and calls nothing.

## 7. Choose a mode

**Settings > Mode** (details and the approval rules: [Modes and approvals](modes.md)):

- **Manual approval**: eligible torrents become `pending_approval`. You approve, skip or exclude each one
  (or in bulk), and approving runs the action straight away.
- **Automatic**: eligible torrents are acted on during each scan, up to *max actions per run*.

Turn on **Settings > Schedule** and set the scan interval (5 minutes to 7 days). Everything that happens is in
**Activity** (`GET /api/v1/audit`).

**A removal is final**: ArrJanitor cannot bring back a torrent or its files, so look at the candidates before you
leave report mode. Torrents that their tracker has deleted can be listed too, once you know the basics:
[Unregistered torrents](unregistered.md).

Scripts can do all of this through the API: [API quick guide](api.md).
