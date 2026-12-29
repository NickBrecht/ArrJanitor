# Supported versions and "Test failed" messages

What ArrJanitor works with, which versions, and how well each part has been checked. "Verified against real
samples" means checked against sanitized responses captured from real installations. "Mock-only" or "assumed" means
tested only against our own mock servers or taken from the app's documentation and source, not yet seen in a real
response. Report anything that does not match at the project's issue tracker.

**Real-service verification so far** is one installation: Sonarr 4, Radarr 7, Deluge 2.2 and Plex, running 2.0.0-rc.4 in
manual-approval mode with cross-seed cleanup on, its first real removals checked by hand. qBittorrent and Transmission
are verified only against our mock servers and their API documentation. The arm64 image is built by CI but has not been
run on arm64 hardware. Everything new in 2.0.0-rc.5 and 2.0.0-rc.6 (tracker states and messages, checking torrent lists,
confirming removals) is verified against mock servers only.

This page is copied from the developers' matrix in `backend/src/arrjanitor/integrations/README.md`; the table of
Test messages must stay word-for-word in sync with it.

## Summary

| Integration | Targeted versions | Verified against real samples | Mock-only / assumed |
|---|---|---|---|
| Sonarr | 4.x (API v3); newer majors accepted | history records of every event type (grab, import, failed, deleted, renamed, ignored), integer eventType filters, `system/status`, queue page envelope, `episodefile` | queue record fields (the real queue was empty); disk-scan imports writing no history (from source) |
| Radarr | 5.x-7.x (API v3; real samples from 7.0.3); newer majors accepted | history: grab, import, failed, deleted, ignored; integer eventType filters; `system/status`; queue envelope; `movie` + `movieFile` | **rename records** (`movieFileRenamed`: no real record; same keys as Sonarr assumed); queue record fields |
| Deluge | 2.x Web UI JSON-RPC (1.x refused) | `core.get_torrents_status` keys and value types (progress in percent, `completed_time`, float ratio, label) | error codes/messages, `{"id": [...]}` filter on a real daemon, `trackers` for ~3,600 torrents in one call |
| qBittorrent | 4.1+ and 5.x (Web API v2) | none (no real instance) | everything: login answers, `/sync/maindata` tracker map (believed 4.5+, per-torrent fallback otherwise), `completion_on` sentinel, tags format |
| Transmission | 2.40+ legacy RPC; labels need 3.0+ (RPC 16) | none (no real instance) | everything; Transmission 4.1 JSON-RPC 2.0 dialect is **detected, not spoken** |
| Plex | Plex Media Server (JSON API, token auth) | `/identity`, `/library/sections`, movie and episode pages (Metadata/Media/Part, int sizes, string ratingKey) | `totalSize` only on paged requests; `/identity` needing no token |

## Per integration

### Sonarr / Radarr
- **Reads**: `system/status`; history paged at 1,000 records (incremental after the first read, persisted across
  restarts, full resync every 24 h); queue (including unknown items); library (Radarr: one `/movie` call; Sonarr: per
  series, re-read only when its history or `/series` statistics changed, all series every 6 h; 4 series at a time).
- **Writes**: none. ArrJanitor never changes Sonarr/Radarr.
- **Event types** are read from the `eventType` string; the integer filter enums differ between the apps.
- **History consistency**: a read that cannot be proven complete against `totalRecords` (records deleted while
  paging) is retried once and then fails the run. A partial history is never used.
- **Limitations**: versions before Sonarr 4 / Radarr 5 are refused by Test. A Sonarr disk-scan import writes no
  history; ArrJanitor sees it through the series statistics (file count/size) or the 6-hour full refresh.

### Deluge
- Web UI JSON-RPC (`/json`, port 8112). The Web UI must be connected to a daemon; ArrJanitor connects it to the first
  online host if needed.
- **Listing**: one `core.get_torrents_status` call; file lists only on demand, at most 100 torrents per call.
- **Writes**: `core.remove_torrent(hash, delete_data)`, `core.pause_torrent(hash)`, labels via the **Label plugin**
  (`label.add` if missing, then `label.set_torrent`). Without the plugin, tag/label actions fail (Test says so).
  Deluge has **one label per torrent**: tagging replaces the existing label (for example `sonarr`).
- Labels must be lowercase `a-z 0-9 _ -`.

### qBittorrent
- Web API v2 (`/api/v2`, port 8080), cookie login.
- **Listing**: one `/sync/maindata` request (torrents + tracker map). Older builds without the tracker map: one
  `/torrents/trackers` request per torrent (logged as a warning).
- **File lists**: one `/torrents/files` request **per torrent** (qBittorrent has no bulk endpoint). The runner asks
  only for the few torrents it needs.
- **Writes**: `/torrents/delete` (deleteFiles), `/torrents/stop` (5.x) or `/torrents/pause` (4.x, detected),
  `/torrents/addTags`. Tags may not contain commas.
- Five failed logins get the IP banned by qBittorrent for a while.

### Transmission
- RPC at `<web address>/transmission/rpc` (port 9091), with the 409 session-id handshake; optional basic auth.
- **Listing**: one `torrent-get`; file lists on demand, at most 100 torrents per call.
- **Writes**: `torrent-remove` (delete-local-data), `torrent-stop`, labels via `torrent-set` (read, append, write;
  RPC 16+ only). Transmission has no categories.
- **Transmission 4.1+ builds that accept only JSON-RPC 2.0** are reported clearly by Test and are not supported yet.

### Plex
- Token in the `X-Plex-Token` header only; JSON; paged at 1,000 items per request; all-or-nothing (a listing that
  changes while it is read fails the run instead of returning a partial list).
- Only movie and show libraries are read. Plex paths usually differ from Sonarr/Radarr paths: configure path
  mappings.
- Every scan reads every movie/show library (about 22 requests for 21k items). Skipping unchanged libraries via
  `contentChangedAt` is not done until it is proven to change on in-place replacements and deletions.

### File lists (all three clients)
- Each file's path relative to the save path (top folder included for multi-file torrents, only the file name for
  single-file torrents, `\` turned into `/`) and its **exact size in bytes** as the client reports it (Deluge
  `files[].size`, qBittorrent `/torrents/files` `size`, Transmission `files[].length`; whole byte counts, also above
  4 GB). Names are not Unicode-normalised by the adapters; cross-seed matching compares them normalised and
  case-folded.
- A file without a name or a whole, non-negative size **fails that client's file lists** (the scan is partial and
  nothing runs) rather than being read as size 0. The failure names the torrent's hash.
- Files you chose not to download (priority "skip", common in partial cross-seeds) are still listed with their
  full size; priorities are not reported.
- File-list shapes are checked against the mock servers only.

## Common to all
- Only `http://` / `https://` URLs; redirects are never followed (a redirect is reported, so credentials are not sent
  to another host); proxy environment variables are ignored.
- Secrets (API keys, passwords, tokens, cookies, tracker passkeys) never appear in logs or error messages. Tracker URLs
  are reduced to `scheme://host[:port]` inside the adapters.
- Writes act on exactly one torrent: the hash must be 40 or 64 hex characters (so client wildcards such as `all`,
  `a|b` or `recently-active` can never reach the client), the torrent must exist (otherwise "not found", nothing
  written), and a write is retried only when the request never reached the client.

## When a Test button fails

Read the message first: it names the problem and the setting to check. By message:

| Message says | Check |
|---|---|
| **API key rejected** (Sonarr/Radarr) | Copy the key from Settings > General > Security > API Key. |
| **no Sonarr/Radarr API at this URL** | Port (8989 / 7878) and URL base: if the app has one (Settings > General > URL Base), include it, e.g. `http://host:8989/sonarr`. |
| **this URL is Radarr, not Sonarr** (or reverse) | Wrong type or wrong port. |
| **is too old** | Update Sonarr to 4+ / Radarr to 5+. |
| **cannot connect** | Is the app running; host and port right? In Docker, `localhost` is ArrJanitor's own container: use the host's LAN IP or the container name. |
| **did not answer within N s** | App overloaded or a firewall drops packets; raise the timeout. |
| **TLS certificate not trusted** | Fix the certificate, use `http://`, or turn off "Verify TLS". |
| **Web UI password rejected** (Deluge) | The Web UI password (Preferences > Interface), not the daemon auth file. |
| **no Deluge Web UI at this URL** | Use the Web UI port (8112), not the daemon port 58846. |
| **not connected to a daemon** / **no daemon configured** (Deluge) | Start deluged; connect it once in the Web UI's Connection Manager. |
| **Label plugin is not enabled** (Deluge, Test still passes) | Preferences > Plugins > Label, if you use tag/label actions. |
| **username or password rejected** (qBittorrent) | Tools > Options > Web UI > Authentication. |
| **banned this IP** (qBittorrent) | Too many failed logins: wait for the ban or restart qBittorrent, then fix the password. |
| **login rejected (HTTP 401) without a qBittorrent answer** | Not the qBittorrent Web UI address, or (behind a reverse proxy) Host header validation / CSRF protection; adjust them in Options > Web UI. |
| **rpc-username / rpc-password** (Transmission) | Credentials in Transmission's `settings.json` (or the GUI's remote access settings). |
| **rpc-whitelist** (Transmission) | Add ArrJanitor's IP to `rpc-whitelist` or turn off `rpc-whitelist-enabled`. |
| **only accepts JSON-RPC 2.0** (Transmission) | Not supported yet; re-enable the legacy RPC if your build allows it. |
| **Plex token rejected** | Get a current token: Plex Web > an item > Get Info > View XML; the URL ends in `X-Plex-Token=...`. |
| **no Plex Media Server at this URL** | Use `http://host:32400`. |

Every message ends with a short technical code in brackets (for example `[HTTP 404]`, `[got an HTML page]`,
`[connection refused]`) for bug reports.
