# Integrations: support matrix

What ArrJanitor talks to, which versions it targets, how well each part is verified, and what to check when a
**Test** button fails. "Real samples" means sanitized responses captured from the owner's live services (kept outside
the repository, checked by `tests/integrations/test_real_sample_shapes.py`). "Mocks" means our localhost mock
servers (`backend/mocks/arrjanitor_mocks`), which every test uses. "Assumed" means taken from the app's source or
documentation and not yet seen in a real response.

## Summary

| Integration | Targeted versions | Verified against real samples | Mock-only / assumed |
|---|---|---|---|
| Sonarr | 4.x (API v3); newer majors accepted | history records of every event type (grab, import, failed, deleted, renamed, ignored), integer eventType filters, `system/status`, queue page envelope, `episodefile` | queue record fields (the real queue was empty); disk-scan imports writing no history (from source) |
| Radarr | 5.x-7.x (API v3; owner runs 7.0.3); newer majors accepted | history: grab, import, failed, deleted, ignored; integer eventType filters; `system/status`; queue envelope; `movie` + `movieFile` | **rename records** (`movieFileRenamed`: no real record; same keys as Sonarr assumed); queue record fields |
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
- Web UI JSON-RPC (`/json`, port 8112). The Web UI must be connected to a daemon; when it is
  disconnected, ArrJanitor connects it only if exactly one daemon is configured. With several it refuses and asks you
  to connect the right one in the Connection Manager.
- **Tracker messages**: part of the listing. Deluge keeps one text per torrent, the latest announce result of whichever
  tracker answered last; the host is known only when the torrent has one tracker. Blank after a daemon restart until
  the first announce.
- After a daemon restart Deluge adds its torrents one by one, and its API has no "still loading" sign: a listing
  taken meanwhile is short but looks normal.
- **Listing**: one `core.get_torrents_status` call; file lists only on demand, at most 100 torrents per call.
- **Writes**: `core.remove_torrent(hash, delete_data)`, `core.pause_torrent(hash)`, labels via the **Label plugin**
  (`label.add` if missing, then `label.set_torrent`). Without the plugin, tag/label actions fail (Test says so).
  Deluge has **one label per torrent**: tagging replaces the existing label (for example `sonarr`).
- Labels must be lowercase `a-z 0-9 _ -`.

### qBittorrent
- Web API v2 (`/api/v2`, port 8080), cookie login (5.2+: empty 204 answer on success, 401 on failure).
- **Listing**: one `/sync/maindata` request (torrents + tracker map). Older builds without the tracker map: one
  `/torrents/trackers` request per torrent (logged as a warning).
- **Tracker messages**: one `/torrents/trackers` request **per torrent**. From Web API 2.11.7 the listing flags torrents
  with a tracker error, so only those need it; older versions give no hint (their `tracker` field is the last tracker
  that ever worked, not one that works now), so every torrent has to be asked.
- **File lists**: one `/torrents/files` request **per torrent** (qBittorrent has no bulk endpoint). The runner asks
  only for the few torrents it needs.
- **Writes**: `/torrents/delete` (deleteFiles), `/torrents/stop` (5.x) or `/torrents/pause` (4.x, detected),
  `/torrents/addTags`. Tags may not contain commas.
- Five failed logins get the IP banned by qBittorrent for a while.

### Transmission
- RPC at `<web address>/transmission/rpc` (port 9091), with the 409 session-id handshake; optional basic auth.
- **Listing**: one `torrent-get`; file lists on demand, at most 100 torrents per call.
- **Tracker messages**: `trackerStats` in the listing, one state per tracker. Backup trackers have not been asked.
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

### Prowlarr (optional)
- API v1 (port 9696), key in the `X-Api-Key` header, read-only: indexers, their state, text searches, and its own
  history. ArrJanitor never contacts a tracker's site itself and never downloads a .torrent.
- Prowlarr reports a failed search as an empty one. An answer counts only if Prowlarr's history has a successful record
  of that very search and the indexer is not switched off afterwards.
- Results are never complete for sure on an indexer set to *freeleech only*; such an answer can only find a torrent.
- Searches on one indexer are at least 5 s apart and are not repeated on errors. They count towards the tracker's and
  Prowlarr's own query limits.
- Prowlarr's indexer status describes its access to the site, not the tracker's announce server.

### Seeders
- The number the tracker told the client, normally including yourself: Deluge `total_seeds`, qBittorrent `num_complete`,
  Transmission `trackerStats[].seederCount`; the highest one with several trackers. No extra request.
- It is as old as the last successful announce and stays when announces fail.
- Unknown: a negative number, or 0 while you are seeding yourself. qBittorrent hides "unknown": it shows the seeders among
  the peers it knows instead.

### Log servers (optional)
- GELF or syslog (RFC 5424), over UDP or TCP, TLS for TCP. Example Graylog: a *GELF UDP* input (port 12201).
- UDP: a lost packet goes unnoticed. TCP: events wait (10,000 at most, then the oldest go).
- One event is at most 32 KB with GELF (cut texts end with `[cut]`), 2 KB with syslog over UDP and 8 KB over TCP; there the
  longest fields are left out first.
- Syslog over TCP sends the length first (octet counting, RFC 6587): in syslog-ng use the `syslog()` driver, not
  `network()`.
- All own fields start with `aj_`. The host shown is the container's host name.

## Common to all
- Only `http://` / `https://` URLs; redirects are never followed (a redirect is reported, so credentials are not sent
  to another host); proxy environment variables are ignored.
- Secrets (API keys, passwords, tokens, cookies, tracker passkeys) never appear in logs or error messages. Tracker URLs
  are reduced to `scheme://host[:port]` inside the adapters.
- Writes act on exactly one torrent: the hash must be 40 or 64 hex characters (so client wildcards such as `all`,
  `a|b` or `recently-active` can never reach the client), the torrent must exist (otherwise "not found", nothing
  written), and a write is retried only when the request never reached the client.
- Torrent lists and the Sonarr/Radarr queue are complete or an error. One unreadable torrent row (not an object, no
  info-hash, name, save path or size), a partial qBittorrent update, or a queue that ends before its own
  `totalRecords` fails the read (the queue is read once more first, because it may change meanwhile).
- A magnet still fetching its metadata is a normal row: named after its display name or info-hash, size 0 (unknown),
  no files yet. So are torrents that are checking, moving or in error.
- Tracker messages lose URLs, addresses, passkeys and long tokens inside the adapter; the raw text is never logged,
  raised or returned. What a message means is not decided here.
- File lists (all three clients): each file's path relative to the save path (top folder included for multi-file
  torrents, only the file name for single-file torrents, `\` turned into `/`) and its **exact size in bytes**, as
  the client reports it (Deluge `files[].size`, qBittorrent `/torrents/files` `size`, Transmission `files[].length`;
  all are whole byte counts, also above 4 GB). Names are not Unicode-normalised by the adapters. Bad data stays on
  its torrent and is never read as size 0: a file whose size is missing, negative or not a whole number keeps its
  name with an unknown size (None); a file without a name, or no list at all, makes that torrent's list unusable
  (`TorrentFiles.problem`, empty list). The rest of the client is read normally; one warning per torrent names the
  hash and the file index, never a file name. Files the user chose not to
  download (priority "skip", common in partial cross-seeds) are still listed with their full size; the adapters do
  not report priorities. File-list shapes are checked against the mocks only (the real samples carry no file
  lists).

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
| **login rejected (HTTP 401)** (qBittorrent) | 5.2+ answers this for a wrong username or password; behind a reverse proxy also for Host header validation / CSRF protection (Options > Web UI). |
| **has N configured** (Deluge) | The Web UI knows several daemons and is connected to none: connect the right one in its Connection Manager. |
| **torrent list unusable** | The client sent a row ArrJanitor cannot read; nothing is acted on. Check that torrent in the client. |
| **could not read the whole queue** (Sonarr/Radarr) | The queue kept changing or ended early; the next scan tries again. |
| **rpc-username / rpc-password** (Transmission) | Credentials in Transmission's `settings.json` (or the GUI's remote access settings). |
| **rpc-whitelist** (Transmission) | Add ArrJanitor's IP to `rpc-whitelist` or turn off `rpc-whitelist-enabled`. |
| **only accepts JSON-RPC 2.0** (Transmission) | Not supported yet; re-enable the legacy RPC if your build allows it. |
| **Plex token rejected** | Get a current token: Plex Web > an item > Get Info > View XML; the URL ends in `X-Plex-Token=...`. |
| **no Plex Media Server at this URL** | Use `http://host:32400`. |

Every message ends with a short technical code in brackets (for example `[HTTP 404]`, `[got an HTML page]`,
`[connection refused]`) for bug reports.
