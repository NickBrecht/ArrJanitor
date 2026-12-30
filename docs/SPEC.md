# ArrJanitor v2: technical specification

Status: 2.1.0-rc.2, 2026-12-30 (what is new in 2.1, and was in 2.0.0-rc.5 and rc.6, is marked). This
document is the source of requirements for ArrJanitor v2; user-visible changes are listed in `CHANGELOG.md`. This
document plus the committed code it points to is the contract. Where code and prose disagree, the **code in
`backend/src/arrjanitor/contracts/` and `backend/src/arrjanitor/api/schemas.py` wins**, and the disagreement is a bug:
please open a GitHub issue. Changes to the contracts or the API go through a pull request that updates this document,
the code and `docs/api/openapi.json` together.

Section index: 1 Stack, 2 Repository layout, 3 Data model, 4 Python interfaces, 5 Superseded detection,
6 Safety rules, planning, modes, 7 Runs and scheduler, 8 REST API, 9 Mock servers, 10 Testing,
11 Runtime config, 12 Delivery status, 13 Later, 14 Design decisions.

---

## 1. Stack and decisions

| Area | Choice | Why |
|---|---|---|
| Language | Python 3.13 (requires >=3.12) | VM has 3.13; image uses `python:3.13-slim` |
| Packaging | `uv` + `pyproject.toml` + `uv.lock` (hatchling) | single static binary, no pip on the VM, reproducible lock |
| Web | FastAPI + uvicorn, pydantic v2 | generates OpenAPI for the frontend |
| DB | SQLite (WAL) via SQLAlchemy 2.x ORM, Alembic migrations run at startup | boring, one file in `/config`; Alembic is the standard versioned-migration tool |
| HTTP clients | `httpx.Client` (synchronous) | Engine and adapters are sync; runs execute in one worker thread, so no async needed in libraries |
| Scheduler | one asyncio task in the app (no APScheduler) | only "every N minutes" + "scan now"; one run at a time |
| Auth | stdlib `hashlib.scrypt` passwords, server-side session table, `X-Api-Key` | no crypto deps; sessions revocable |
| Tests | pytest, FastAPI TestClient, in-memory fakes (`contracts/testing.py`), localhost mock servers | no real services in tests |
| Lint | ruff (lint + format), line length 120 | one tool |
| Frontend | React 19 + TypeScript + Vite 8, types generated from OpenAPI with `openapi-typescript` | frontend never hand-writes API types |
| Node | v26 LTS | current active LTS |
| Contracts | stdlib frozen dataclasses + `typing.Protocol` | Engine stays dependency-free and trivially fakeable |

Rules that apply to all code:
- All datetimes are timezone-aware UTC. API emits ISO-8601 with offset. UI converts to browser local time.
- Hashes / download ids are lowercase everywhere (`contracts.models.normalize_hash`).
- Sizes in integer bytes. Durations in `timedelta` inside Python; hours (float) in the API.
- Secrets never appear in logs, exceptions, audit details, or API responses (section 8.5).
- Tracker announce URLs contain passkeys: they are secrets. Only hostnames leave the adapter layer's
  in-memory objects (DB and API store `tracker_hosts`).

## 2. Repository layout

```
arrjanitor/
  README.md, CHANGELOG.md, LICENSE
  Dockerfile, .dockerignore, docker/   image, entrypoint (PUID/PGID/UMASK/TZ), smoke and dev scripts
  unraid/arrjanitor.xml                Unraid template
  .github/workflows/                   CI
  legacy/ArrJanitor.py                 the 2020 script, read-only reference
  docs/
    SPEC.md, DEV.md                    this specification, developer setup
    api/openapi.json                   generated: backend/scripts/export_openapi.py (checked in CI)
    user/                              user documentation
    security/                          threat model and security review
  backend/
    pyproject.toml, uv.lock            dependencies (locked; image builds use `uv sync --frozen`)
    scripts/                           OpenAPI export
    src/arrjanitor/
      __init__.py __main__.py app.py config.py scheduler.py
      contracts/                       shared interfaces between the layers below, plus test fakes
      api/                             schemas.py = API contract, routes/, deps.py, errors.py
      auth/  db/  services/            auth, models + migrations, runner/bootstrap/audit
      web/__init__.py                  web/static/ is filled at image build with frontend/dist
      engine/                          detect, evaluate, plan, execute: pure library, no HTTP/DB/clock
      integrations/                    Sonarr/Radarr clients, Deluge/qBittorrent/Transmission adapters, Plex, factory.py
    mocks/arrjanitor_mocks/            mock servers and scenario builder (test-only package, not in the image)
    tests/
      conftest.py                      shared fixtures: env, client, admin
      api/  engine/  integrations/     unit and component tests per layer
      e2e/                             mocks + backend wired together, marker `e2e`
  frontend/                            React + TS + Vite UI; src/api/schema.d.ts is generated, do not hand-edit
```

Layers talk only through `contracts/` (dataclasses and protocols): `engine` never does I/O, `integrations` never
decides, `services/runner.py` wires them to the database and the API. A change to a contract updates its fakes in
`contracts/testing.py` and the tests of every layer that uses it.

## 3. Domain model and database schema

Source of truth: `backend/src/arrjanitor/db/models.py`, migration `db/migrations/versions/0001_initial_schema.py`.
SQLite file `/config/arrjanitor.db`, WAL, `foreign_keys=ON`. Migrations run at startup; before upgrading an
existing DB to a newer revision it is backed up to `/config/backups/arrjanitor-<oldrev>-<UTC>.db`.

**Database file safety (2.0.0-rc.2).** Inside the app process the database, its `-wal` and `-shm` are opened only
by SQLite: closing any other descriptor of the file drops every POSIX lock the process holds on it, and the next
process that opens the database (`reset-password`, a `sqlite3` read) can then checkpoint and delete the WAL under the
server ("database disk image is malformed"; rc.1's `shutil.copy2` backup did this). Rules: the pre-migration backup
uses the SQLite online backup API through one of the engine's own connections, and the copy must pass
`PRAGMA integrity_check` (else it is deleted and the migration does not run); migration runs on its own engine,
disposed before the serving engine is created; at every start `integrity_check` runs before any migration or write,
and a damaged database stops startup with an error log line naming the newest file in `/config/backups/`;
`reset-password` refuses a database that fails `quick_check`. File-system helpers (permissions hardening, the
entrypoint's `chown`) only `stat`/`chmod`/`chown`, never open the files. Regression tests:
`tests/api/test_db_safety.py` (lock probe without Docker), `docker/dev/upgrade-world-test.sh` (image upgrade with
`reset-password` while serving).
Datetimes stored as UTC (`UTCDateTime` type, rejects naive values).

**Migration policy (from 2.0.0-rc.1).**
- Alembic revisions in `db/migrations/versions/` (0001-0010 today), applied forward to head at every start,
  in one transaction per revision. The pre-migration copy above is made only when an existing database is behind.
  Before 2.0.0-rc.3 the "one transaction" did not hold (Python's sqlite3 runs DDL outside the transaction); from
  rc.3 the migration engine (only that engine, never the serving one) uses the pysqlite recipe
  (`isolation_level = None`, `BEGIN IMMEDIATE` on begin) with `transaction_per_migration`, so a revision and its
  version bump commit together or not at all (`db/recovery.py`).
- **Interrupted migrations (2.0.0-rc.3; rules as of 2.0.0-rc.4).** After the verified backup and before the first
  step, `arrjanitor.db.migrating` (JSON: from, to, backup, attempt, aside, activity = highest run and audit ids) is
  written atomically next to the database and removed after the last step; a leftover `.migrating.tmp` is deleted
  at start. At start, before the server listens and while it holds `flock` on `arrjanitor.db.lock` (a separate
  file: the database file safety rules above still hold):
  - A **consistent** database (integrity ok, every table, column and index of its revision present, none that only
    a later revision creates; the owner's own extra objects do not count) is never restored, whatever the marker
    says (also empty, unreadable, or left by a hand rollback): the marker is renamed to
    `arrjanitor.db.stale-marker-<UTC>` and the start goes on (at head: nothing to do; behind: a fresh backup, then
    the migration from the last committed step). Loop guard: a marker with `attempt` 2 and the same run/audit ids
    as the database stops with exit code 4 and the advice to delete the marker, not to restore.
  - A database that is **not consistent** (objects of later revisions, left by rc.2-era builds or a step outside a
    transaction; or, with a marker, objects of its own revision missing) is restored. The backup (the marker's;
    without a readable marker the newest clean backup of the database's revision or an older one) must pass
    `integrity_check`, be exactly its revision, and match the database: same highest run and audit ids, same admin
    account / sources / rules (row count and last change), every setting of the backup unchanged (a setting only
    the database has counts only if it differs from its built-in default). The database is copied aside once
    (`arrjanitor.db.failed-<UTC>`), the backup is copied into it with the online backup API, and the migration
    runs once more.
  - Any refusal leaves the database unchanged and exits with code 4 (`EXIT_RESTORE_NEEDED`) with manual steps.
    `arrjanitor restore-backup [FILE] [--force]` lists and restores backups while the server is stopped (the same
    comparison without `--force`); `reset-password` refuses while a marker exists.
  - Migrations never end or bypass their transaction: no VACUUM, PRAGMA, COMMIT/BEGIN/SAVEPOINT, autocommit blocks
    or commits by hand (checked statically and at run time).
  Tests: `tests/api/test_migration_recovery.py`, `tests/api/test_restore_backup_cli.py`.
- A revision that has shipped in any tagged release (including release candidates) is never edited, renamed or
  deleted; every schema change is a new revision on top of head. One head only (no branches).
- No downgrades: the app never runs `alembic downgrade`, and revisions need no working `downgrade()`. Going back
  to an older version = stop, restore the pre-upgrade backup, start the older image (user steps in
  `docs/user/install.md`, "Going back to an older version"). A database newer than the image (unknown revision)
  fails startup with Alembic's error rather than being touched.
- Owner data (settings, rules, exclusions, decisions, audit, secrets) is never dropped by a migration within a
  major version: columns are added with defaults or backfilled; removing one waits for the next major version and
  is listed in `CHANGELOG.md`. Caches (torrent snapshot, file lists, history blobs) may be cleared by a migration;
  they rebuild on the next scan.
- Every new revision ships with a test that upgrades a database created at the previous head with data in it
  (pattern: `tests/api/test_app.py::test_upgrade_from_0001_backs_up_and_migrates`; the newer-database refusal is
  `test_database_newer_than_the_image_is_refused_untouched`) and with a `CHANGELOG.md` line.
- `arrjanitor reset-password` (8.2) and other offline commands refuse a database that is not at head; they never
  migrate.

| Table | Purpose | Key columns |
|---|---|---|
| `settings` | key/value JSON runtime settings | keys: `mode`, `scheduler_enabled`, `scan_interval_minutes`, `max_actions_per_run`, `cross_seed_policy`, `session_ttl_hours`, `file_fetch_batch_size`, `file_fetch_pause_ms`, `file_fetch_max_batches` (4.4), `cross_seeds_use_hardlinks` (6.4), `clean_cross_seeds` (5.6), `clean_unregistered` / `unregistered_min_scans` / `unregistered_min_hours` / `outage_hold_expires` / `outage_hold_days` (5.7), `daily_check_enabled` / `daily_check_time` (6.7), `api_key` (secret). Defaults in `api/schemas.py::SETTINGS_DEFAULTS` |
| `admin_user` | the single admin | `username`, `password_hash` (`scrypt$n$r$p$salt$hash`) |
| `auth_session` | UI sessions | `token_hash` (sha256 of cookie), `csrf_token`, `expires_at` |
| `arr_instance` | Sonarr/Radarr instances | `name` unique, `kind`, `url`, `api_key` (secret), `enabled`, `verify_tls`, `timeout_s`, `last_sync_at`, `last_error` |
| `download_client` | Deluge/qBit/Transmission | `name` unique, `kind`, `url`, `username`, `password` (secret), `enabled`, ... |
| `rule` | safety rules | `is_default`, `priority`, `tracker_patterns` JSON, `min_seed_time_hours`, `min_ratio`, `seed_requirement`, `grace_hours`, `action`, `action_tag`, `enabled` |
| `exclusion` | global exclusions | `kind` (`label`/`hash`), `value` (lowercase), unique (kind, value) |
| `run` | one scan/apply | `trigger`, `mode`, `dry_run`, `status`, `stats` JSON (`RunStats`), `failures` JSON |
| `torrent` | latest snapshot per (client_id, hash) | client fields + `tracker_hosts`, `arr_instance_ids`, `superseded`, `superseded_at`, `headline_reason`, `reasons`, `cross_seed_parents` JSON (0007), file-list cache `files`, `file_sizes`, `files_for_name`, `files_for_size`, `files_fetched_at` (4.4, migration 0004) |
| `arr_history_state` | incremental history blob per arr instance (4.5) | `instance_id` PK (cascade), `blob`, `updated_at` |
| `cross_seed_link` | cross-seed -> parent links (5.6 X6, migration 0007) | PK (`child_client_id`, `child_hash`, `parent_client_id`, `parent_hash`); `parent_name`, `parent_size`, `parent_files` / `parent_file_sizes` JSON, `parent_instance_ids` / `parent_media` JSON, `parent_superseded`, `parent_superseded_at`, `parent_last_seen_at`, `created_at`, `updated_at`; child/parent client FKs cascade |
| `retired_torrent` | last-seen torrents of removed download clients (6.4b, migration 0009), kept 30 days | PK (`former_client_id`, `hash`); `client_name`, `name`, `size_bytes`, `save_path`, `content_path`, `files` / `file_sizes` JSON (only a list valid for name + size), `last_seen_at`, `retired_at`; no FK |
| `candidate` | superseded torrent + review lifecycle | unique (client_id, hash); `status` (section 6.6), `decision`, `rule_id`, `planned_action`, `delete_data`, `reclaimable_bytes`, `possible_linked_copies` JSON + `reclaimable_uncertain` (0005, 6.4), `approval_revoked` JSON (0006, 6.6), `cross_seed_parents` JSON (0007, 5.6), `data_group` / `group_waiting_for` JSON `[[client_id, hash]]` (0008, 5.6 X9), `shares_data_with_unread` JSON (0009, 6.4b), `media` JSON, `reasons` JSON, `decided_by/at`, `executed_at`, `result_message` |
| rc.5, migration 0010 | | `download_client`: `list_hold`, `list_accepted` JSON, `daemon_identity` (4.6). `torrent`: `tracker_status` JSON, `tracker_count`, `trackers_read_at` (5.7). `candidate`: `kind`, `unregistered` JSON, `owner_delete_data`, `shares_data_with_vanished` JSON, `reappeared_at`, `absent_since`, `removal_confirmed`, `requires_approval`, `unaccounted_files` (5.8). New tables `vanished_torrent` (6.4c; PK client_id, hash; columns as `retired_torrent`), `unregistered_watch` (5.7 U4; PK client_id, hash; `since`, `scans`, `baseline`, `guard_released`), `tracker_message_mark` (5.7 U3), `tracker_host_state` (5.7 U5b). Additive only |
| rc.6, migration 0011 | | `candidate`: `advance_approval`, `unmet`, `force_blockers` JSON, `hit_and_run` (6.7, 6.8). New tables `job_state` (PK `name`; `last_due_at`, `pending_due_at`, `attempts`, `next_attempt_at`, `last_run_id`, `last_at`, `last_result`; 6.7 V3) and `force_request` (`token_hash` = sha256, `status`, `created_at`, `expires_at`, `requested_by`, `requested_at`, `items` / `orders` / `results` JSON, `run_id`, `message`, `next_id`; 6.8). Additive only |
| 2.1, migration 0012 | | `torrent.seeders`, `rule.rare_max_seeders`, `candidate`: `seeders`, `rare`, `auto_removal` JSON (5.10, 6.9). New tables `would_remove` (5.10 A2), `prowlarr` (one row; `url`, `api_key` secret, `enabled`, `verify_tls`, `timeout_s`, `searches_per_day`, `last_ok_at`, `last_error`), `indexer_pair` (PK `tracker_host`; 5.9 P2), `listing_search` (5.9 P6), `log_target` (one row; 11.1). Additive only |
| 2.1.0-rc.2, migration 0013 | | `tracker_host_state.hold_state` JSON (5.7 U5). Torrents held at the upgrade stay held. Additive only |
| `media_server` | Plex servers (Addendum 1) | `name` unique, `kind` (`plex`), `url`, `token` (secret), `path_mappings` JSON `[{server_prefix, arr_prefix}]`, `enabled`, `verify_tls`, `timeout_s`, `last_sync_at`, `last_error`, `last_file_count` |
| `audit_log` | every decision change and action | `ts`, `run_id`, `actor`, `event`, `result`, `dry_run`, client/torrent/rule identity copied by value (no FK, survives deletes), `size_bytes`, `bytes_freed`, `reasons`, `message`, `details`, `group` (data group id, 0008, 5.6 X10) |

Seeded on first start: all settings defaults, a random 32-hex `api_key`, and the default rule:
min seed time 336 h (14 days), min ratio 1.0, requirement `any`, grace 96 h (legacy's 4 days),
action `remove_with_data`, no tracker patterns, priority 10000. Mode starts as `report`.

Secrets are stored in plaintext in the DB, like Sonarr/Radarr do; protecting `/config` is the host's job.
Encrypting them at rest is listed in section 13.

## 4. Python interfaces between layers

All in `backend/src/arrjanitor/contracts/` (stdlib only). Read the docstrings; they are normative.

- `models.py`: enums (`ArrKind`, `ClientKind`, `HistoryEventType`, `TorrentState`, `RuleAction`,
  `SeedRequirement`, `Mode`, `CrossSeedPolicy`, `ExclusionKind`, `MediaStatus`, `DecisionStatus`,
  `ReasonCode`, `ActionStatus`), configs (`ArrInstanceConfig`, `DownloadClientConfig`, secrets hidden from
  `repr`), arr data (`MediaRef`, `ArrHistoryEvent`, `MediaFile`, `LibraryItem`, `ArrSnapshot`), client data
  (`TorrentInfo`, `ClientCapabilities`, `ClientSnapshot`), `ScanSnapshot`, policy (`Rule`, `Exclusion`, `Policy`).
- `arr.py`: `ArrClient` protocol: `test_connection()`, `fetch_history()`, `fetch_library()`,
  `fetch_queue_download_ids()`, `snapshot()`, `close()`.
- `media_server.py`: `MediaServerClient` protocol: `test_connection()`, `list_files()`, `close()`; models
  `MediaServerKind`, `MediaServerConfig` (token hidden from `repr`), `PathMapping`, `apply_path_mappings()`,
  `MediaServerFile`, `MediaServerSnapshot`; engine results `MediaServerCheck`, `MediaServerMatch`,
  constant `MEDIA_SERVER_CHECK`. Factory `integrations.factory.make_media_server_client(MediaServerConfig)`;
  client code in `integrations/media/` (Integrations). Fake: `contracts.testing.FakeMediaServerClient`.
- `models.tracker_host(url)` / `tracker_hosts(urls)`: the one way to turn announce URLs into persistable hosts.
- `download_client.py`: `DownloadClientAdapter` protocol: `capabilities`, `test_connection()`,
  `list_torrents()`, `remove(hash, delete_data=)`, `pause(hash)`, `add_tag(hash, tag)`, `close()`.
- `engine.py`: result types (`Reason`, `MediaAssessment`, `TorrentAssessment`, `CandidateDecision`,
  `PlannedAction`, `DeferredAction`, `ActionPlan`, `ActionResult`) and `EngineProtocol` with
  `detect`, `evaluate`, `plan`, `execute`. `arrjanitor.engine` exports these four as module functions with
  identical signatures (enforced by `tests/api/test_contracts.py`).
- `download_client.py` optional protocols (rc.5): `TrackerStatusReader.fetch_trackers(hashes)` (5.7),
  `DaemonIdentifier.daemon_identity()` (4.6). 2.1: `prowlarr.py` (`ProwlarrClient`, 5.9), `events.py` (`LogEvent`,
  `LogSink`, 11.1); factories `make_prowlarr_client`, `make_log_sink`; fakes `FakeProwlarrClient`, `FakeLogSink`.
  `engine.py` (rc.5): `classify_message`, `classify_trackers`, `tracker_holds` (5.7). `tracker_messages.py`:
  `sanitize_tracker_message`, `tracker_message_key`.
- `errors.py`: `IntegrationError` > `ServiceUnreachableError`, `AuthenticationError`, `ProtocolError`,
  `TorrentNotFoundError`. Adapters raise nothing else.
- `testing.py`: `FakeArrClient`, `FakeDownloadClient` (records `calls`, applies removals, injectable failures).

Integrations factory (fixed signatures, `integrations/factory.py`): `make_arr_client(ArrInstanceConfig) -> ArrClient`,
`make_download_client(DownloadClientConfig) -> DownloadClientAdapter`.

Data mapping that Integrations must implement (Sonarr 4 / Radarr 5+ API v3). **Checked against sanitized real
samples** (Sonarr 4.0.20, Radarr 7.0.3, kept outside the repo). Findings: every value inside `record.data` is a
**string** (e.g. `"fileId": "12345"`, `"size": "1000"`), parse defensively; import records carry `data.fileId`,
which equals the library file id (`episodefile.id` / `movieFile.id`) and the file's `dateAdded` equals the import
`date` to the second; `episodeFileDeleted`/`movieFileDeleted` records have no `downloadId` and no `fileId`;
the upgrade-delete is recorded ~1 s before the replacing import; `grabbed.data.torrentInfoHash` exists but
`record.downloadId` (uppercase hex) is the id to use. Radarr 7 must be accepted (never hard-reject newer majors).
Renames (verified 2026-12-27 against two sanitized Sonarr `episodeFileRenamed` records; no Radarr
`movieFileRenamed` sample yet, Radarr uses the same HistoryService keys): `data.sourcePath` (old) and `data.path`
(new) are both **absolute** library paths and differ; `data.sourceRelativePath` / `data.relativePath` are the same
paths relative to the series folder (ignored); `data.size` is a string; the record has `episodeId` but **no
`downloadId`** (so `download_id` is None) and no `fileId`. One sample moved the file to another directory, not just
another name, so chains must not assume the directory is unchanged (5.1 compares whole paths; Engine's orphan-rename
rule, 5.5 R8, covers moves without a history event).

| Contract field | Sonarr | Radarr |
|---|---|---|
| `ArrHistoryEvent.event_id` | `record.id` | `record.id` |
| `occurred_at` | `record.date` | `record.date` |
| `media` | `MediaRef(instance, EPISODE, record.episodeId)` | `MediaRef(instance, MOVIE, record.movieId)` |
| `download_id` | `normalize_hash(record.downloadId)` | same |
| `imported_file_id` | `int(data.fileId)` (string in the API; None if absent/unparsable) | same |
| `imported_path` / `dropped_path` | `data.importedPath` / `data.droppedPath` | same |
| `renamed_from` / `renamed_to` | `normalize_path(data.sourcePath)` / `normalize_path(data.path)` (verified, Sonarr) | same keys (no sample yet) |
| `delete_reason` | `data.reason` | same |
| `LibraryItem.title` | `"{series.title} - S{ss}E{ee} - {episode.title}"` | `"{title} ({year})"` |
| `MediaFile` | `/episodefile?seriesId=` `id`, `path`, `size`, `dateAdded` (no episode ids in it: join via `episode.episodeFileId`) | `movie.movieFile` `id`, `path`, `size`, `dateAdded` (`movie.movieFileId` == `movieFile.id`) |
| `TorrentInfo.content_path` | Deluge `save_path/name`; qBit `content_path` (single-file: the file); Transmission `downloadDir/name` | |
| `seeding_time` | Deluge `seeding_time`; qBit `seeding_time`; Transmission `secondsSeeding` | |
| `completed_at` | Deluge `completed_time` (0 = None); qBit `completion_on` (<=0 = None); Transmission `doneDate` (0 = None) | |
| `ratio` | Deluge `ratio` (<0 = None); qBit `ratio`; Transmission `uploadRatio` (<0 = None) | |
| `category` / `tags` | Deluge `label` / (); qBit `category` / `tags` split on ","; Transmission None / `labels` | |
| `file_sizes` | Deluge `files[].size`; qBit `/torrents/files` `size`; Transmission `files[].length` (same order as `files`) | |
| `seeders` (2.1) | Deluge `total_seeds` (<0 = None); qBit `num_complete` (<0 = None); Transmission highest `trackerStats[].seederCount` (<0 = None). Ourselves included; never the connected peers | |
| `is_complete` | progress == 1.0 and state not checking (Deluge `is_finished`, qBit `progress==1`, Transmission `percentDone==1 and leftUntilDone==0`) | |


### 4.4 Two-phase torrent file lists (runner + Integrations + Engine)
Listing every torrent's files in one request is expensive (a real Deluge with ~3,600 torrents has choked on it),
yet a missing file list can **remove protection**: Engine is monotonic (5.5), so knowing more files only ever finds
more sharers and more media-server matches. A torrent whose list is unknown may be a sharer the engine cannot see
(Engine hole 1: a same-client cross-seed whose top folder was renamed so that its files sit outside its reported
`content_path`). Therefore:
1. `DownloadClientAdapter.list_torrents()` is one cheap request and leaves `files`/`file_sizes` None.
2. **Cache.** The runner keeps each torrent's last fetched list on its torrent row, valid while `name`, `size_bytes`,
   `content_path` and `save_path` are all unchanged; a changed torrent's list is void until refetched.
3. **Indexing (every client, one or many).** Every torrent without a valid cached list is fetched with
   `fetch_files`, phase-1-superseded torrents first, in **sequential** calls of `file_fetch_batch_size` (<= 100,
   default 100) hashes, `file_fetch_pause_ms` (default 250) apart, at most `file_fetch_max_batches` (default 10)
   calls per client per run. The first runs on a large client warm the cache (3,600 torrents: 4 runs); afterwards
   only new or changed torrents are fetched.
4. **Incomplete index blocks deletes.** While any torrent of a client has no known list, no `delete_data` action
   executes for that client; with more than one client enabled, an incomplete client blocks `delete_data` actions in
   **every** client (its unknown lists may be cross-client sharers, 6.4). The planned action is deferred with reason
   `FILE_LISTS_INCOMPLETE` ("still indexing file lists (deluge 1,200 of 3,600); data is not deleted until every
   torrent's file list is known"), shown on the candidate; candidates are still detected and listed; non-deleting
   actions (pause, tag, remove keeping data) are not blocked. In **every mode** (report, manual and dry runs too)
   each eligible delete-data candidate of a blocked client carries `FILE_LISTS_INCOMPLETE` instead of its planning
   reason, so the queue shows what automatic mode would do; `DashboardOut.ready_bytes` excludes those candidates and
   `ready_after_indexing_bytes` sums them; `RunStats.waiting_for_indexing` counts them. Progress:
   `ClientOut.file_lists_indexed/_total`, `DashboardOut.file_indexing`.
5. **Complete answers only** (Engine hole 2). A requested hash missing from the `fetch_files` answer fails the
   client (run `partial`, `last_error` "file list fetch failed: no file list for N torrent(s) the client still
   lists") unless a fresh `list_torrents()` in the same run confirms it is gone; gone torrents are dropped from the
   run's snapshot. Any `fetch_files` exception also fails the client.
6. **Fresh lists before acting** (Engine hole 3; extended in rc.5, see "Before acting" in section 7). Before a real
   (non-dry) run executes anything, the runner refetches, bypassing the cache, the lists of every planned torrent and of
   its known sharers (`shares_data_with`, `shares_data_with_other_clients`), then re-runs `detect`, `evaluate` and
   `plan` on that snapshot and executes the new plan. A failure there is a client failure (`before acting: ...`):
   partial, nothing executes. Accepted residual: a torrent that is not a known sharer and whose files were renamed
   inside the client without changing name, size or paths keeps a stale cached list until it changes.
7. Adapters without `fetch_files` (older code) keep working: whatever `list_torrents` returned is used.
8. **Unknown parts of a list (2.0.0-rc.2).** One odd torrent never stops the client:
   - a file whose size the client did not give usably (missing, negative, not an integer) has size `None` in
     `TorrentFiles.sizes` / `TorrentInfo.file_sizes` / `PersistedParent.file_sizes`; the rest of the list is kept
     with the `None` (never coerced to 0). Such a list is stored but never served from the cache: it is fetched
     again first in every run (like an unusable list), so a size the client reports later is picked up; the count is
     shown as `TorrentOut.file_sizes_unknown`;
   - a list that is unusable as a whole (not a list, or a file without a name: a file that cannot be placed on disk
     makes every path check for it unknowable) is reported as `TorrentFiles(files=(), sizes=(), problem=<text>)`; the
     runner passes `files=()`, `file_sizes=()`, `file_list_problem=<text>`. Such a torrent counts as **indexed**
     (step 4 does not wait for it, it does not fail the client), is never cached, is fetched again first in every
     run, and shows the text on the torrent (`torrent.file_list_problem`, `TorrentOut.file_list_problem`). The text
     names the problem and the file index, never a file name. Adapters log one warning per torrent per fetch;
   - the engine never deletes the data of a torrent with `file_list_problem` (6.4, reason `FILE_LIST_UNUSABLE`).

### 4.6 Trusting a torrent list (rc.5)
A torrent missing from a list stops protecting the data it shares, so a wrong list is more dangerous than no list.
Known(client) = hashes of its `torrent` rows plus its `vanished_torrent` rows (6.4c), without those ArrJanitor removed
itself (candidate `done` after a remove action). Missing = known hashes not in the new list.

**L1 Rejected lists.** The read counts as a client source failure (run `partial`, nothing acts, torrent rows and
candidates of every client untouched) when:

| Code | Condition |
|---|---|
| `list_empty` | nothing listed, at least one torrent known |
| `list_dropped` | missing >= 10 **and** missing >= 10 % of known; or at least 3 torrents known and none of them listed |
| `daemon_changed` | `daemon_identity()` (optional, Deluge) differs from the stored one, both not None. None means unknown (for example a host entered by name), never changed; the stored value stays, and the other rules apply all the same |
| `list_unstable` | L4 |

Why these numbers: hashes are compared, not counts, so a list that lost 500 torrents and gained 500 is caught. Both
conditions must hold: the absolute floor lets a small client lose 2 of 5 (or 9 of 10), the share lets a client
with 3,600 torrents lose a season's worth of manual removals. Vanished torrents stay in "known" for 24 h, so a list
that shrinks a little in every scan still adds up. What slips under the threshold is covered by L4 and 6.4c, which
do not depend on it.

**L2 State.** The hold is stored on the client (`download_client.list_hold`: reason, known, listed, missing, since,
last_seen_at), returned as `ClientOut.list_hold` and `DashboardOut.client_list_holds`, and named in `last_error` and in
the run failure (`SourceFailure.code`). One audit entry `client_list_held` when a hold starts or its reason changes, not
one per run. A later trusted list clears it.

**L3 Accepting a real mass removal.** `POST /download-clients/{id}/accept-list {listed}`: `listed` must equal
`list_hold.listed` (409 otherwise, so the owner accepts the number shown). It stores `list_accepted = {listed, at,
actor}`, audits `client_list_accepted`, and starts nothing. The next read is judged by L1 against the accepted count
instead of the known hashes: refused when `accepted - listed` is >= 10 and >= 10 % of accepted, or when nothing is
listed and accepted > 0. For `daemon_changed`, accepting also stores the new identity. A read that passes replaces the
rows, clears hold and acceptance, and creates no vanished rows: the owner said that the torrents are gone. An acceptance
expires after 24 h. `list_unstable` cannot be accepted.

**L4 Stable list before acting.** A list still growing after a client restart can be just above the threshold.
Before anything is executed (section 7 step 4) the clients are listed again until two consecutive lists hold the same
hashes, read at least 5 s apart, or 30 s apart when any known torrent is missing. At most 4 lists; otherwise
`list_unstable`. The scan's own list is the first of them. L1 applies to each. Runs that execute nothing (report mode,
dry runs, nothing planned) do not wait.

First contact with a client has nothing to compare with: an empty or short first list is accepted, and L4 is its only
guard. Rows of a disabled client stay known, so enabling a client after a long time can need L3.

### 4.5 Persisted arr history state
`make_arr_client(config, *, history_store=None)`. The runner passes a `contracts.history_store.HistoryStateStore` backed
by table `arr_history_state(instance_id PK -> arr_instance ON DELETE CASCADE, blob, updated_at)`, committed with the
run's source state. The integrations layer owns the blob (versioned, embeds the config digest, ignored when it does not
match or cannot be decoded -> full read), loads it when the in-process cache is empty, and saves after each consistent
read. So the first scan after a container restart is incremental too. Blobs hold no secrets.

## 5. Superseded detection (Engine: `detect`)

Goal: a torrent is `superseded` only when we can **positively prove**, for every instance that grabbed it,
that every library item it fed is now served by a file from a later import of a different download.
Anything ambiguous is kept with a reason. Constant: `IMPORT_MATCH_TOLERANCE = 120 s`.

Inputs: `ScanSnapshot` (only enabled instances/clients that were read successfully; failures listed).
Output: one `TorrentAssessment` per torrent in every client snapshot, sorted by `(client_id, hash)`.

### 5.1 Indexes (per instance `i`, events sorted by `(occurred_at, event_id)`)
- `GRABS_i(h)`: GRABBED events with `download_id == h`.
- `IMPORTS_FROM_i(h)`: IMPORTED events with `download_id == h`.
- `IMPORTS_i(m)`: all IMPORTED events for media `m`, any `download_id` (including `None`).
- `RENAMES_i(m)`: FILE_RENAMED events for `m`.
- `paths(e)` for an IMPORTED event `e`: start with `{normalize_path(e.imported_path)}`; walk `RENAMES_i(m)` with
  `occurred_at >= e.occurred_at` in order; whenever `renamed_from` is in the set, add `renamed_to`.

### 5.2 Per torrent `t` (hash `h`), checks in this order; the first failing check sets the headline reason
1. `GI = {i : GRABS_i(h) non-empty}`. Empty -> `NOT_GRABBED_BY_ARR` (never a candidate: manual adds,
   cross-seeds, other labels). An import without a matching grab does **not** count as grabbed (Q2).
   If any instance failed to load, also append `INSTANCE_UNAVAILABLE`.
2. `not t.is_complete` -> `NOT_COMPLETE`.
3. `h` in `queue_download_ids` of any loaded instance -> `IN_ARR_QUEUE` (arr is still handling it).
4. Any `i` in `GI` with empty `IMPORTS_FROM_i(h)` -> `NEVER_IMPORTED` (grabbed but import failed, was
   blocked, ignored, or is pending manual import; see Q3).
5. For each `i` in `GI` and each media `m` that appears in `IMPORTS_FROM_i(h)`, build a `MediaAssessment`:
   - `last_own` = latest event of `IMPORTS_FROM_i(h)` for `m`; `imported_at = last_own.occurred_at`.
   - `item = library_i.get(m)`; missing -> `REMOVED` (`MEDIA_REMOVED`). `item.current_file is None` ->
     `MISSING` (`MEDIA_FILE_MISSING`).
   - Find the producer `P` of `F = item.current_file` among `IMPORTS_i(m)`:
     0. file-id match (strongest, verified on real data): events with `imported_file_id == F.file_id`;
        if any, `P` = the latest;
     a. else path match: events `e` with `normalize_path(F.path) in paths(e)`; if any, `P` = the latest;
     b. else time match: events with `|e.occurred_at - F.date_added| <= 120 s`; if they all share one
        `download_id` (None counts as a value), `P` = the latest of them;
     c. else `P` = none -> `UNKNOWN` (`CURRENT_FILE_UNMATCHED`).
   - `P.download_id == h` -> `CURRENT` (`STILL_CURRENT`).
   - `P` is later than `last_own` (by `(occurred_at, event_id)`) -> `REPLACED`, `replaced_at = P.occurred_at`,
     `replaced_by_download_id = P.download_id`.
   - otherwise (current file attributed to an import older than ours) -> `UNKNOWN` (`CURRENT_FILE_UNMATCHED`).
6. `superseded = True` iff every `MediaAssessment` from every instance in `GI` is `REPLACED`.
   `superseded_at = max(replaced_at)` over all of them (the moment the **last** item stopped using it).
   Reasons: `(SUPERSEDED,)`; otherwise the headline is the most protective code present in the order
   `STILL_CURRENT, CURRENT_FILE_UNMATCHED, MEDIA_FILE_MISSING, MEDIA_REMOVED`, followed by the others.
   `Reason.message` is a short sentence naming counts/titles, e.g. "3 of 10 episodes still use this torrent".

FILE_DELETED events (`reason: Upgrade`) are informational only in the MVP (messages, not decisions).

Ratified engine behaviour (2026-12-27; all choose "keep" where the text above is silent):
- **R1** Any arr `SourceFailure` -> no torrent is superseded in that run (grabbed torrents get headline
  `INSTANCE_UNAVAILABLE`; torrents only the failed instance grabbed show `NOT_GRABBED_BY_ARR` plus
  `INSTANCE_UNAVAILABLE`). The runner freezes candidate state in such runs (section 7), so this never flips
  candidates or revokes approvals.
- **R2** An instance that imported from the hash without grabbing it (Q2 case) still counts as a user: its media
  must also be `REPLACED`. `instance_ids` lists grabbers only.
- **R3** A client listing the same hash twice: the non-superseded view wins.

### 5.3 How the hard cases fall out (each has an engine unit test; the starred ones also an e2e test)
| # | Case | Expected |
|---|---|---|
| D1* | Movie upgraded: A imported, later B imported, current file from B | A superseded at B's import time |
| D2* | Season pack P (10 eps); 9 eps upgraded by single-episode torrents, 1 still from P | P `STILL_CURRENT` |
| D3 | Same, all 10 upgraded at different times | P superseded at the **latest** of the 10 replacement imports |
| D4* | Newer release grabbed but download failed / import blocked / still in queue | old torrent `STILL_CURRENT` (no replacing import) |
| D5 | Same hash grabbed twice (re-grab), imported twice; current file from the 2nd import | `CURRENT`; replacements must have a different download id |
| D6 | A superseded by B, then user re-imports A (new IMPORTED with A's hash) | A `CURRENT` again (candidate -> `not_superseded`) |
| D7 | Current file renamed after import (FILE_RENAMED chain) | path chain still attributes the file correctly |
| D8 | Series moved to new root folder (no rename events), current file `dateAdded` within 120 s of B's import | time match -> B; A superseded |
| D9 | Current file cannot be attributed | `CURRENT_FILE_UNMATCHED`, kept |
| D10 | Episode/movie deleted from library, or file deleted without replacement | `MEDIA_REMOVED` / `MEDIA_FILE_MISSING`, kept |
| D11 | Replacement was a manual import without download id (`download_id None`) | replaced (it was imported) |
| D12* | Cross-seed of A (different hash, same data path, not grabbed by arr) | cross-seed `NOT_GRABBED_BY_ARR`; A handled by 6.4 |
| D13 | Hash grabbed by two instances (e.g. sonarr + sonarr-anime); superseded in one only | not superseded |
| D14 | Torrent incomplete / grabbed but never imported | `NOT_COMPLETE` / `NEVER_IMPORTED` |
| D15 | Multi-episode file (S01E01E02) from A, replaced by B | both items `REPLACED` |
| D16 | Uppercase download id in arr, lowercase hash in client | matched |

### 5.5 Media-server check (engine: inside `detect`)

Goal: never act on a torrent while any enabled media server (Plex now; Jellyfin/Emby later behind the same
`MediaServerClient` protocol) still lists a file that came from it.

Inputs: `ScanSnapshot.media_servers` (one `MediaServerSnapshot` per enabled server read successfully, each with its
`path_mappings` and `files`) and `failures` with `source_kind == "media_server"`.

Applied **after** step 5, only to torrents for which step 6 would say superseded (every media item `REPLACED`):
1. Any `media_server` failure in the snapshot -> not superseded, headline `MEDIA_SERVER_UNAVAILABLE` (same
   fail-safe as R1; the runner also makes the run `partial`, freezes candidates and executes nothing).
2. For each server `S` (sorted by `server_id`), map every listed path into the arr namespace:
   `arr_path = apply_path_mappings(file.path, S.path_mappings)` (contracts/models.py: normalised, longest prefix,
   whole path components; unmapped paths unchanged).
3. **Path match**: the torrent is listed by `S` if any `arr_path` equals a path in `paths(e)` (5.1, rename chain
   included) for any IMPORTED event `e` from this hash, in any instance in `GI` (and R2 importers).
   Every path ever produced by its imports counts, including old paths of files the arr has since deleted: a
   server that has not rescanned yet still shows them, and the user wants that to keep the torrent.
4. **Name+size match**: the torrent is listed by `S` if any listed file has a known `size_bytes` equal to the size
   of a torrent file and the same base name (case-insensitive). Torrent files = `files` with `file_sizes`
   (`save_path`-relative; base name = last component); if `files`/`file_sizes` are None, use
   `(basename(content_path), size_bytes)` as the only file. A torrent file whose size is unknown (`None`, 4.4 step 8)
   matches a listed file with the same base name whatever that file's size (protective: the torrent stays); a listed
   file with an unknown `size_bytes` never matches.
5. If any server lists it: not superseded, headline `STILL_IN_MEDIA_SERVER`, message names the first server and
   item, e.g. "Plex 'home' still lists The Movie (2024) (Movies)"; the assessment's `superseded_at` is None.
6. `TorrentAssessment.media_server_checks` = one `MediaServerCheck` per server in the snapshot for every torrent
   that reached this step (listed or not), with up to 10 `MediaServerMatch`es sorted by `(item_title, server_path)`;
   `()` for torrents stopped earlier and when no server is configured.
7. No media server configured (or all disabled) -> this section is skipped; behaviour is exactly as before.

Ratified engine interpretations (2026-12-27, all protective, each pinned by an Engine test):
- **R8** Step 3's path set also contains *orphan renames*: a FILE_RENAMED whose `renamed_from` is in no earlier
  import's chain (file moved without a history event, e.g. a series root-folder move) is credited to the latest
  import of that item before it. Used only to keep torrents, never for 5.2 attribution.
- **R9** Step 3: the import's `dropped_path` also counts (a library pointed at the download folder).
- **R10** Step 2: each server path is matched both mapped and unmapped, so a mapping that applies but is wrong
  cannot hide a listed file.
- **R11** A server snapshot with zero files is `MEDIA_SERVER_UNAVAILABLE` in the engine too (the runner already
  fails it: both layers). With a failure and a listing at once, reasons are `[MEDIA_SERVER_UNAVAILABLE,
  STILL_IN_MEDIA_SERVER]`; `media_server_checks` are still filled for the servers that were read.
- **R12 In-place upgrades** (decided 2026-12-27): the replacement often lands at the **same library path**
  (naming without a quality token, propers/repacks, same-quality re-grabs), so the listed path is the NEW file. A
  listed file `L` of server `S` does **not** count as a step-3 path match when all of these hold:
  1. `arr_path(L)` (mapped or unmapped, R10) equals `normalize_path(F.path)` where `F = item.current_file` of a media
     item `m` of this torrent whose `MediaAssessment` is `REPLACED` (step 5: `F` attributed to a different, later
     import `P`), and
  2. `L.size_bytes` and `F.size_bytes` are both known (not None) and **equal** (the server has demonstrably seen the
     new file).
  If either size is unknown, or they differ (the server has not rescanned), the path match stands: kept. Such a
  file is not reported in `MediaServerCheck.matches`. Only that path is discounted: any other listed path from the
  torrent's imports (rename chain, R8, R9) still protects, and step 4 (name + size against the torrent's own files)
  is unchanged, so a new file that is byte-identical in name and size to the old torrent's file keeps it (accepted).
  Contract inputs: `MediaFile.size_bytes` (arr `episodefile.size` / `movieFile.size`) and
  `MediaServerFile.size_bytes` (Plex `Part.size`); both are already filled by Integrations.
- **R12 as implemented (071f87e):** for a path shared by several REPLACED items, every arr size must be known and
  equal to the listed size; other listed files at the same path still protect.
- **R12b** (ratified 2026-12-27, protective extension): the current-file paths of the torrent's REPLACED items are
  also checked when they are **not** among the torrent's own import paths. A listing there with a different or
  unknown size means the server still shows an older file at that path that history may not attribute (our file
  moved without a history event, then replaced in place) -> kept (`match: path`) until the server rescans.
- **Known and accepted residual risks of R12** (pinned by Engine tests):
  1. *Same size, different content*: if the replacement has exactly the old file's byte count and the server has not
     rescanned, the stale entry is indistinguishable and is discounted
     (`test_residual_risk_same_size_different_content_is_superseded`); identical byte counts across video releases
     are very unlikely.
  2. *Untracked move, then replacement at a different path*, with the server still listing the moved path: no history
     ties that path to the torrent, only name+size (step 4) protects. Engine's simulator: 6 of 1,179 superseded
     torrents over 300 random worlds.
- **Monotonic in file lists** (needed by 4.4): adding `files`/`file_sizes` to any torrent never makes a
  not-superseded torrent superseded, never removes a `shares_data_with*` entry and never turns `delete_data` from
  False to True. A torrent with unknown files falls back to `(basename(content_path), size_bytes)` (step 4).

Engine capability: `arrjanitor.engine.CAPABILITIES` (frozenset) must contain
`contracts.engine.MEDIA_SERVER_CHECK` once this is implemented. Until then the runner treats every enabled media
server as a failed source (`partial`, nothing executes, message "the engine does not implement the media-server
check yet"), so a half-built feature can never let a deletion through.

Runner rules: a server whose listing is **empty** is a failure ("listed no library files; treated as
unavailable": a wrong token or unmounted library must never mean "nothing is listed"); `last_file_count`,
`last_sync_at`, `last_error` are stored per server; check results are stored on the candidate
(`CandidateOut.media_server_checks`) and the reasons on the torrent row.

Test cases (engine unit tests; starred ones also e2e with the mock Plex):
| # | Case | Expected |
|---|---|---|
| D17* | Movie upgraded in Radarr (B imported), Plex not rescanned: still lists A's old library path | A `STILL_IN_MEDIA_SERVER` |
| D18* | Plex lists only B's file | A superseded, check `listed: false` |
| D19 | Plex paths are `/data/media/...`, arr paths `/media/...`; mapping `/data/media -> /media` configured; Plex lists A's old path | kept; without the mapping the path match fails (name+size may still match) |
| D20* | Plex unreachable (or token rejected) | run `partial`, `MEDIA_SERVER_UNAVAILABLE`, candidates frozen, zero actions |
| D21 | Two Plex servers; one lists only B, the other still lists A | kept; message names the second server |
| D22 | No media servers configured | identical results to D1-D16 |
| D23 | A's import was renamed (FILE_RENAMED); Plex lists the renamed path | kept |
| D24 | Plex lists a file with A's torrent file name and size at an unrelated, unmapped path | kept (`match: name_size`) |
| D25 | Same base name, different size | no match |
| D26 | Season pack fully replaced in Sonarr, Plex still lists one episode file from the pack | pack kept |
| D27 | Plex listing empty | runner: failure -> `partial` |
| D28 | In-place upgrade: B imported to A's library path; Plex lists that path with B's size (rescanned) | A superseded (`listed: false`) |
| D29 | In-place upgrade; Plex lists that path with A's (old) size: not rescanned | A kept, `STILL_IN_MEDIA_SERVER` (`match: path`) |
| D30 | In-place upgrade; Plex size or arr current size unknown (None) | A kept |
| D31 | D28, but Plex also lists an older path of A's import (rename chain) | A kept |
| D32 | D28, and B's file has the same base name and size as A's torrent file | A kept (`match: name_size`, accepted) |
| D33 | Season pack fully replaced in place; Plex rescanned all episodes but one (old size) | pack kept |
| P1 | Property test: for random worlds, a torrent with any file listed by any server (path or name+size) is never `superseded`, never ELIGIBLE, never planned | holds |

### 5.6 Superseded cross-seeds (setting `clean_cross_seeds`, 2.0.0-rc.2)

A torrent that no arr grabbed is normally kept (`NOT_GRABBED_BY_ARR`). Cross-seeding tools add the same release from
other trackers, so after an upgrade the arr-grabbed original goes but its cross-seeds keep the old version on disk.
With the global setting **`clean_cross_seeds`** (default **false**) such a torrent can become a candidate, but only by
proof through arr-grabbed torrents. With the setting off, `ScanSnapshot.cross_seeds` is None,
`Policy.clean_cross_seeds` is False, and detection, evaluation, planning and execution are unchanged.

Terms. *Grabbed torrent*: a torrent in any client whose hash an arr grabbed (5.2 step 1 passes). *Media file*: a file
with known size >= 1 MiB (the F3 threshold, 6.4). *File key*: (base name NFC + case-folded, exact size in bytes).
*Parent*: a grabbed torrent (present, or persisted per X6) that has at least one media file with the same file key as
a media file of the not-grabbed torrent.

- **X1 Scope.** Only not-grabbed torrents are examined, and only those with at least one parent. A not-grabbed torrent
  without any parent stays exactly as today (`NOT_GRABBED_BY_ARR`): it is not a cross-seed of arr content.
- **X2 Proof (all files, all parents).** A torrent with parents is a *superseded cross-seed* only if:
  (a) it has at least one media file and every file of the torrent has a known size; (b) **every** media file has at
  least one parent; (c) **every** parent is superseded in this run (5.2-5.5 for present parents; X7 for persisted
  ones); (d) it is complete (`NOT_COMPLETE` otherwise, as 5.2). Otherwise it is kept with the first failing reason:
  (b) or (a) fails -> `CROSS_SEED_UNMATCHED` ("N of M media files match no arr-grabbed torrent" / "file sizes
  unknown"); (c) fails -> `CROSS_SEED_PARENT_NOT_SUPERSEDED` naming the parent and its headline (`still_current`,
  `never_imported`, `in_arr_queue`, ...). Files below 1 MiB (nfo, small subtitles) are ignored on both sides.
- **X2a Unknown parts (2.0.0-rc.2).** A file with size `None` (4.4 step 8) is never a media file match and is never
  ignored as small: a child with one fails (a) (`CROSS_SEED_UNMATCHED`, "file sizes unknown"); a parent proves nothing
  through it. A torrent with `file_list_problem` is never a proven cross-seed (`CROSS_SEED_UNMATCHED`, "file list
  unusable: <text>") and never a parent (it has no files to match). A parent whose file list has some or all sizes
  unknown proves nothing: there is no fallback to its torrent name + total size. A parent with no file list at all
  (`files` None) still matches as one file, `(basename(content_path), size_bytes)`.
- **X3 Matching scope: all clients.** Parents are searched in every client, not only the cross-seed's own client.
  The file key identifies content, not location: mount points differ between clients and containers (the reason F3
  compares name + size across clients), and cross-seed tools inject into a different client as often as into the
  same one. Restricting to the same client would only lose proofs; it would not add safety, because safety comes from
  X2 (all files, all parents superseded, known sizes only) and data deletion is decided separately (X9). Unlike the
  protective sharing rule (6.4), an unknown size never counts as a match here: proof needs known sizes on both
  sides. "Same relative file name" is implemented as the base name: cross-seed tools keep file names but may change
  the top folder (season-pack partial matches), and the exact byte size makes accidental matches of media files
  practically impossible.
- **X4 Indexing.** While any enabled client's file lists are incomplete (`CrossSeedInput.file_lists_complete`
  false), no torrent is a superseded cross-seed: torrents with parents get headline `FILE_LISTS_INCOMPLETE`. A
  partial run (7) freezes candidates as for every other torrent.
- **X5 Detection result.** A superseded cross-seed has `superseded=True`, headline `SUPERSEDED_CROSS_SEED`
  ("cross-seed of N superseded torrent(s): <names>"), `superseded_at` = the **latest** `superseded_at` of its parents
  (its grace starts when its last parent was superseded), `instance_ids` = union of the parents', `media` = union of
  the parents' media assessments, and `cross_seed_parents` listing every parent. A torrent with parents that is not
  proven has `superseded=False` and still lists `cross_seed_parents` (UI shows which parent blocks it).
- **X6 Persistence (survives removal of the parent).** After every non-partial run the runner stores, for each
  cross-seed (proven or not) and each **present** parent, a link row with the parent's name, size, file list,
  instance ids, media refs, verdict and `superseded_at` (table `cross_seed_link`, migration 0007). When a parent is no
  longer in any client read successfully (removed by ArrJanitor or by hand), the runner passes it to the engine as a
  `PersistedParent` with the keys of the children linked to it while it was present; it proves **only those
  children** (a torrent added later never gets an absent parent: re-adding an old release by hand is the user's
  choice). Link rows of a child are replaced each run from the engine's output, except that links to absent parents are
  kept while the child exists; they are deleted when the child is gone or its candidate is `done`.
- **X7 Re-verifying an absent parent.** Every run the engine re-derives the absent parent's verdict from the arr data:
  if the instance's history still has the parent's hash, 5.2 runs on it as on a torrent with the persisted files
  (completion assumed); otherwise the persisted verdict stands. A persisted media item that is gone from the library
  (`MEDIA_REMOVED`) or has no file makes the parent not superseded; so does a disabled or deleted instance
  (`instance_unavailable`).
- **X7b Same release current again (all parents).** For every parent, present or absent: if the current library
  file of any media item the parent fed has the **same size** as one of the cross-seed's media files, that parent
  counts as not superseded for this child (headline `still_current`, message "the library file has the same size as
  <file>: the same release is current again"). Size alone is compared because the arr renames files on import; an
  exact byte-size match of a media file is treated as the same content (the protective direction). This covers a
  re-grab of the same release under another hash (D40), a hand import of the same file, and a re-grabbed torrent
  that was itself removed later. When the re-grabbed torrent is still present, X2 already keeps the child (it is a
  current parent).
- **X8 Media-server check.** A superseded cross-seed runs 5.5 exactly as a grabbed torrent: the import paths are the
  parents' imports (history of the parents' hashes, rename chains included) and the name + size match uses the
  cross-seed's own files. Listed -> kept (`STILL_IN_MEDIA_SERVER`), not superseded. Server unavailable -> partial.
- **X9 Evaluation, own rules only.** A superseded cross-seed is evaluated by 6.1-6.5 like any candidate: rule by its
  **own** trackers, its own seed time and ratio, grace from its own `superseded_at` (X5), its own exclusions,
  approval and cap. Nothing is inherited from a parent. Data deletion (both cross-seeds and grabbed torrents, only
  while `clean_cross_seeds` is on): the *data group* of a candidate is every other present torrent that shares data
  with it (6.4: path overlap in the same client, F3 match in another client) or is a possible linked copy of it
  (6.4); for a torrent whose action deletes data:
  1. every group member that shares by path or F3 must be removed with data **in the same run** (X10), otherwise
     6.4 applies unchanged (remove keep data, or `KEEP` with policy `skip`);
  2. a possible linked copy counts like 1. when `cross_seeds_use_hardlinks` is false; when it is true, linked copies
     do not block deletion (hardlinks are independent) and `reclaimable_uncertain` is true while any linked copy
     stays;
  3. if every member that blocks deletion is itself a candidate (superseded, not excluded, not skipped, not `KEEP`)
     but not yet eligible, the eligible torrent is **WAITING** with `GROUP_WAITING` ("waiting for N torrent(s) with
     the same data to meet their own rules, so the data can be deleted together") instead of removing it without
     data: removing it alone would leave data that no torrent references any more. If any blocking member is not a
     candidate (still current, excluded, not proven), the data stays anyway and 6.4 applies (keep data / skip).
  `CandidateDecision.data_group` lists the blocking members and `CandidateDecision.group_waiting_for` the members
  that are not yet eligible by their own rules (the ones the group waits for; members waiting only for the group are
  not listed). Policy `skip` never blocks a whole-group removal:
  after it nothing shares the data any more.
- **X10 Planning a group.** `plan` treats the eligible members of one data group as a unit: all of them are planned
  (consecutive, cross-seeds first, arr-grabbed torrents last, same `PlannedAction.group`) or none. If a member is not
  planned (manual mode without approval, report mode), every member is deferred, the unapproved ones with
  `NOT_APPROVED` and the others with `GROUP_INCOMPLETE`. The cap counts every member; a group that does not fit in the
  remaining cap is deferred (`CAP_REACHED`); a group larger than `max_actions_per_run` is deferred with a message
  naming the group size, so the user can raise the cap. Approval scope (6.6) applies per member.
- **X11 Executing a group.** Members run in plan order. If one returns FAILED or ABORTED, the remaining members of the
  same group are ABORTED (not attempted); the next run re-evaluates with whatever is left. A member held back before
  execution (4.4 file lists still indexing) holds back the whole group. Every member's `action` audit entry carries the
  group id (`AuditOut.group`, `details.group`); a group that stopped writes one `group_aborted` entry (result `aborted`,
  identity of the member that failed first, `details {group, cause {client_id, hash, name, result, error}, members}`).
  `RunStats.groups` lists each executed or dry-run group (`group`, `result` `dry_run` | `ok` | `aborted`, `cause`,
  `members` in execution order with their result) and `RunStats.groups_aborted` counts the stopped ones. Action audit
  entries are written in execution order (ids ascending), also across clients. Arr-grabbed torrents run last because
  cross-seed tools link to the original's files: a failure part-way leaves the original intact.
- **X12 Hand removal and restarts.** Links persist in the database, so a cross-seed waiting on its tracker stays a
  candidate across runs and restarts after its parent is gone (D38). If the parent was removed by hand before
  ArrJanitor ever saw it superseded, the link stored while it was current lets X7 re-verify it from history.
- **X13 API.** `CandidateOut`/`TorrentOut`: `is_cross_seed` (non-empty parents) and `cross_seed_parents`
  (`[{client_id, client_name, hash, name, present, superseded}]`); `GET /candidates?cross_seed=true|false` and
  `GET /torrents?cross_seed=true|false`. `CandidateOut.data_group`: the engine's members from the last evaluated
  run, `[{client_id, client_name, hash, name, candidate_id, status, eligible_at, waits_for, present}]`
  (`candidate_id`/`status` null for a member that is not a candidate; `waits_for` from `group_waiting_for`); cleared
  when the candidate is no longer superseded. `GET /audit?group=<id>` lists one group's entries.
  `RunStats.arr_grabbed` counts torrents an enabled instance grabbed (the grab check, never cross-seeds);
  `RunStats.cross_seeds` counts not-grabbed torrents with parents (0 while the setting is off).
  `SettingsOut/SettingsPatch.clean_cross_seeds`. The API stays additive (8).
- **X14 Cost.** One pass builds an index from file key -> grabbed torrents over every grabbed torrent's media files
  (plus persisted parents); each not-grabbed torrent then does one lookup per media file. Time and memory are
  O(total media files + matches), never pairwise over torrents. Data groups reuse the indexed sharing / linked-copy
  matching (6.4). Absent parents are only joined to their own children. Budget: scale world (3,700 torrents, 2,200
  not grabbed) scan time within +10 % of rc.1, engine scale test (5,000 torrents) unchanged threshold.

Test cases (engine unit tests; starred also e2e with the mocks):

| ID | Situation | Expected |
|---|---|---|
| D34* | Single-file cross-seed in a link folder, same name + size as a superseded grabbed original (hardlink) | candidate (`superseded_cross_seed`); with hardlinks declared original and cross-seed each delete data, space "up to" until both gone; without, both wait for each other and are removed together with data |
| D35* | Grabbed single episode superseded by the same release inside a grabbed season pack; a cross-seed of the pack in a link folder; its episode file matches the superseded single and the current pack | kept, `cross_seed_parent_not_superseded` (pack `still_current`) |
| D36 | Season-pack cross-seed: some episodes match superseded torrents, the rest match nothing | kept, `cross_seed_unmatched` |
| D37* | Two cross-seeds of one superseded original on different trackers with different seed stats | independent candidates, each under its own rule; eligible at different times |
| D38* | Parent removed in an earlier run; cross-seed still waiting on its tracker rule; app restarted | stays a candidate (persisted parent), becomes eligible on its own rule, removed with data (no remaining group) |
| D39 | Cross-seed whose parent was never imported / is still current | kept, `cross_seed_parent_not_superseded` (`never_imported` / `still_current`) |
| D40 | Parent removed, then the same release grabbed again under another hash and imported (library file size = the cross-seed's file size) | kept, `cross_seed_parent_not_superseded` (`still_current`) |
| D41 | Parent removed by hand while still current at the last scan, then the arr imported an upgrade | candidate after X7 re-verification from history |
| D42 | A file list incomplete in any client | no cross-seed candidates (`file_lists_incomplete`); partial run freezes as usual |
| D43 | Cross-seed with a file whose size is unknown, or with no media file | kept, `cross_seed_unmatched` |
| D44 | Plex still lists the parent's imported path, or a file with the cross-seed's name + size | kept, `still_in_media_server` |
| D45 | Parent eligible, cross-seed waiting (hardlinks not declared) | parent `WAITING` `group_waiting`; both removed with data in the run where the cross-seed becomes eligible |
| D46 | Same, manual mode, only the parent approved | both deferred (`group_incomplete` / `not_approved`); nothing runs |
| D47 | Group of 3 with `max_actions_per_run` 2 | group deferred with a cap message; nothing runs |
| D48 | Group execution: cross-seed removal fails | grabbed parent ABORTED, not touched |
| D49 | Cross-seed sharing data with a torrent that is not a candidate (excluded / not proven) | 6.4 unchanged: removed without data (or kept with `skip`) |
| D50 | Not-grabbed torrent with no parent | unchanged `not_grabbed_by_arr` (also with the setting on) |
| D51 | Setting off | every rc.1 test unchanged; no `cross_seed_parents`, no link rows |

### 5.7 Unregistered torrents (setting `clean_unregistered`, rc.5)
Torrents that their tracker has deleted. A second kind of candidate next to superseded ones (`CandidateKind`). Setting
off (default): the runner sets `tracker_status`/`tracker_count` to None and `ScanSnapshot.unregistered` to None, stores
nothing about trackers, and every result is as without this section. Engine capability `UNREGISTERED_CHECK`.

**U1 Reading.** `TorrentInfo.tracker_status` is one `TrackerStatus(host, state, message)` per tracker the client
reports; `tracker_count` is the number of trackers configured. DHT, PeX and LSD are neither. Messages leave the adapter
only through `contracts.tracker_messages.sanitize_tracker_message` (URLs `<url>`, addresses `<ip>`, keys and long tokens
`<id>`, at most 300 characters); a raw message is never stored, logged, raised or returned.

| Client | Status | Count |
|---|---|---|
| Deluge | one: the latest announce result of any tracker (`tracker_status` key); `host` only when there is one tracker | `trackers` |
| Transmission | one per `trackerStats` entry, in the listing | `trackerStats` |
| qBittorrent | not in the listing: () if its error flags (Web API 2.11.7 and later) are all off, else None and `fetch_trackers`; its `tracker` field is the last tracker that ever worked and proves nothing | `/torrents/trackers` without DHT/PeX/LSD |

The runner calls `fetch_trackers` for torrents with None: torrents with a running streak first, then by the time they
were last read, in batches like file lists (4.4: batch size, pause, budget per run). What the budget leaves unread is
NOT_OBSERVED. A failed call is a client source failure.

**U2 Classes** (`classify_message`, on `tracker_message_key`: case-folded, digit runs as `#`). WORKING -> OK, whatever
the message. UPDATING -> NOT_OBSERVED. Any other state without a message -> BLANK. Otherwise the first match of:
1. the owner's mark for this message and host, then the mark for all trackers (U3): `ignore` -> BLANK; `removed` ->
   UNREGISTERED, but never for a message that step 2 matches;
2. **tracker problem** (word-bounded): unreachable, skipping tracker announce, timed out / timeout, connection, refused,
   reset, cannot or could not connect / resolve, host not found, name resolution, ssl, tls, certificate, http #, http
   error, http status, error code, gateway, unavailable, maintenance, offline, is down, down for, temporarily, try
   again, rate limit, too many, slow down, min/announce interval, unauthorized, forbidden, authentication, permission,
   passkey, pass key, torrent pass, torrent_pass, auth key, account, banned, unregistered user, unknown user, user not
   found, not allowed, whitelist, blacklist, client version, invalid, retry, database, restored, restoring, cache,
   access denied, not authorized, torrent client, torrent key; or the whole message is only error, failed, failure,
   unknown, unknown error, not found, none;
3. **unregistered** (conservative): contains `unregistered torrent`, `torrent not registered`, `torrent is not
   registered`, `torrent not found`, `torrent does not exist`, `torrent has been deleted`, `torrent was deleted`,
   `torrent has been removed`, `torrent is no longer registered`, `infohash not found`; or is exactly `unregistered`; or
   starts with `trumped:`, `trumped by`, `dupe:`, `complete season uploaded`;
4. **unknown error**.

Step 2 comes first on purpose: "Unregistered torrent pass" is a bad passkey, and a release title containing "Offline"
only costs a removal. Free text such as "Other: repacked with more subtitles" is an unknown error until the owner
marks it. "Any error" is never read as unregistered.

**U3 Marks.** `GET /unregistered/messages` lists the distinct messages of the latest snapshot with their class; the
owner marks one as `removed` or `ignore`, for one tracker or all (table `tracker_message_mark`, unique by key and host;
a new mark replaces the old one). `removed` is refused (409) for messages of step 2. Marks compare the whole key, apply
from the next scan, and are audited as `config_changed`. For the streak of torrents that already show the message see
U4.

**U6 Several trackers** (`TrackerObservation.overall`, first match): any OK -> OK; any UNREGISTERED and all reported
ones UNREGISTERED -> UNREGISTERED; any TRACKER_PROBLEM -> that; any UNKNOWN_ERROR -> that; any NOT_OBSERVED -> that;
else BLANK. `all_trackers` is true only when `tracker_count == len(tracker_status) >= 1` and all say so. If not (Deluge
with more than one tracker, or an unknown count) the torrent waits with `UNREGISTERED_OTHER_TRACKERS`: we do not claim
more than the client told us.

**U4 Persistence** (runner, table `unregistered_watch`). After every run that is not partial, dry runs included:
UNREGISTERED starts a streak (`since` = start of the run, `scans` = 1) or adds a scan; NOT_OBSERVED leaves it as it is;
every other class ends it, as does the torrent leaving the list. The table also follows every other error message
(`message_key`, `message_since`, `message_scans`): if a message the torrent has shown without a break becomes
UNREGISTERED only because the owner marked it, the streak takes over `message_since` and `message_scans`. Marking a
message is not a tracker event. The streak is updated before `detect`, so the current scan counts. Required: `scans >=
unregistered_min_scans` (default 3) **and** `now - since >= unregistered_min_hours` (default 48), else
`UNREGISTERED_NOT_PERSISTENT`. 48 h covers a weekend outage's first days and a client restart (which blanks the messages
and so restarts the clock); 3 scans stop two far-apart samples from passing. NOT_OBSERVED in this run -> waits with
`UNREGISTERED_NOT_CONFIRMED`: a torrent is acted on only if the tracker says so now. Turning the setting off deletes the
table. A streak is `baseline` ("not news", U5) when it cannot be said that the torrent turned unregistered now: its
tracker state had never been read before (the first scan after turning the setting on, a client just added, a torrent
the reading budget had not reached), or it was unregistered before and only a blank or tracker-problem reading came
between (a client restart blanks every message). An OK reading ends that memory. An empty state (`()`, qBittorrent
without error flags) counts as a reading that found nothing wrong, but does not end the memory, because a restarted
client answers the same.

**U5 Outage guard** (`tracker_holds`, per tracker host over all clients read; torrents counted under every host in
`trackers`; rewritten in 2.1.0-rc.2, owner request: no fixed time after which a suspected outage is believed).
*Reporting* = working, problem or unregistered torrents (U5b); silent ones do not count. Two questions, kept apart:

*Is it an outage?* The **detection window** is fixed, 8 days (a week-long outage and a day to announce again): only
torrents that turned unregistered within it can start a hold, so real deletions that trickle in over months never add up
to one. A hold starts with `UNREGISTERED_TRACKER_HOLD` when
- *share*: the ones that turned within the window (`baseline` included), together with the problems, are at least 10 %
  of the reporting ones. So on a tracker where **9 or fewer other torrents work, every deletion is held**, the only
  torrent of a tracker included: a deletion and an outage look the same there;
- *share, most of them*: those (or the ones held already) are at least 3 and at least half of the reporting ones, or
  nothing works and at least 2 are unregistered. Then every unregistered torrent of the host is held, older ones, too;
- *burst*: streaks (without baseline) that lie close together: at least 10 and at least 5 % of the host's torrents
  within 72 h, or at least 25 within 24 h whatever the share. The others within the window are held with it.

*Does it go on?* A held torrent stops being held for exactly three reasons, besides its own answer becoming OK:
- **(a) the tracker recovered.** What had trouble is kept per host (`tracker_host_state.hold_state`): `trouble`, the
  torrents that were the evidence when the hold was found (for *share* with the ones that reported errors then), and
  `size`, how many torrents reported then. A torrent leaves `trouble` **only by working again**, seen in one scan. One
  that leaves the client, is removed, let go or released stays in it, and torrents added later do not raise `size`. The
  tracker has recovered in the scan in which `trouble` is below 10 % of `size` and holds no burst (same numbers as
  above, whatever their age). Then the streaks of the held ones that are left start again (48 h, required scans), as
  `baseline`, so that starting together does not look like a burst: a tracker that lost its database, or answered
  "unregistered" by mistake, looks exactly like this. The 48 h are the time for the last ones to announce again;
- **(b) the owner released it;**
- **(c) its own days are over**, only if the owner wants that: with `outage_hold_expires` on, each torrent is let go
  `outage_hold_days` (default 14, 2 to 365) after its own streak began. That changes neither the hold nor the start of
  another. It counts as released from then on, so changing the setting later does not hold it again. This applies to every
  share and burst hold, also when nothing on the tracker works. **Off (default): never by time alone.**

While a hold goes on, a torrent that turns unregistered on this tracker is held with it (it is no evidence of its own
unless the scan looks like an outage again; then `trouble` and `size` grow). The hold is over when no held torrent is left.
While the tracker has problems (U5b) nothing is decided: the hold is there again afterwards, only the streaks start again.
A held torrent whose client is switched off is still held when the client is read again.

*After a real recovery* a few deleted torrents do not keep the hold: below a tenth they are offered 48 h later. A tenth
or more of the torrents are as suspicious as on the first day (on a tracker with up to 10 torrents every single one) and
wait for the owner's release. The same goes for the rare case in which he removed a tenth or more of the torrents during the
hold: whether those were right nobody can tell. Permanent tests: `test_hold_properties.py` (random histories; the reasons
are worked out again without the engine), `test_outage_hold.py`.

What is let go or released is offered as usual: 48 h, a healthy tracker, Prowlarr (5.9) and the owner's approval are
unchanged. A tracker with problems (U5b) is not affected by the setting.

*At the first use* every torrent that is dead already turns "now", so it is in the window: on a large tracker with few
dead ones nothing is held (they are offered after 48 h), on a small one, or where a tenth or more is dead, they are.
`baseline` only keeps them out of bursts and out of the health of U5b; it does **not** keep them from being held. For
the first run the docs therefore recommend the setting on with 2 days, and afterwards 14 days or off.

*Simulation* (two scans a day; `tests/engine/_site.py`, `_outage.py`). "Wrong": outages in which a living torrent was
offered, of 270 outages of 1 to 7 days, and of 36 each of 10, 16, 25 and 40 days that say "not found" to an eighth, a
third or all torrents of a tracker with 5, 12 or 40. Then the days until really deleted torrents are offered:

| | off (default) | 2 days | 8 days (as before) | 14 days | 30 days |
|---|---|---|---|---|---|
| wrong, 1 to 7 days (torrents) | 17 (29) | 99 (2,053) | 17 (29) | 17 (29) | 17 (29) |
| wrong, 10 / 16 / 25 / 40 days | 3 / 3 / 2 / 4 | 23 / 22 / 25 / 25 | 22 / 22 / 25 / 25 | 3 / 21 / 25 / 25 | 3 / 3 / 2 / 25 |
| 3 of 100 deleted; 1 of 12; one a month on a tracker with 40 | 2 | 2 | 2 | 2 | 2 |
| 1 of 10 deleted | when released | 2 | 8 | 14 | 30 |
| 30 of 400 deleted at once | when released | 3 | 9 | 15 | 31 |
| dead at the first use: 8 of 660 | 2 | 2 | 2 | 2 | 2 |
| dead at the first use: 3 of 30, 5 of 9 | when released | 2 | 8 | 14 | 30 |

The 17 are the known limit (fewer than a tenth of the torrents, nothing else fails); no value of the setting changes
them. Two days switch the guard off in effect, so they are for a first run while the trackers work.

*Fixed numbers* (not settings): window 8 days; share 10 %; "most" 3 and half; burst 10 and 5 % in 72 h, 25 in 24 h; U5b:
3 problems and 10 %, 80 % working of at least 5; more than half without an answer = client just started.

The owner can release a host (`POST /unregistered/holds/release`, audited as `config_changed`): it marks the currently
held torrents (`guard_released`), later ones are held again. Until the next scan the hold is still listed, with
`released` true and `can_release` false. Ordinary first use must not trip it; permanent test, with invented hosts: A 660
torrents with 8 unregistered; B 660 with 23 + 5 + 2 of three wordings, two of them marked `removed` at the same moment;
C 113 with 1; D 250 with 1; E 1,825 with 1: none held, neither when the setting is turned on, nor after the marks, nor
after a client restart. Held hosts: `RunStats.tracker_holds`, `DashboardOut.tracker_holds`.

**U5b A tracker with problems** (`tracker_health`, rc.5, owner request). During an outage a tracker answers some
announces with "torrent not found" and lets others time out, so single messages prove nothing. Per host, over all
clients read, each torrent is *working* (OK, or an empty state: the client says that no tracker reports an error), a
*problem* (TRACKER_PROBLEM or UNKNOWN_ERROR), *unregistered*, or *silent* (blank, not observed). *Fresh* unregistered
torrents are those without `baseline` whose streak had not met the required scans and time while the tracker was fine;
the others were settled before and are no sign of an outage. A host is **unhealthy** when any of these holds:
- at least 3 problems, and problems plus fresh are at least 10 % of working + problems + fresh;
- at least 2 problems, at least 3 problems plus fresh, at least 5 of these torrents in all, and fewer than 80 % work;
- nothing works, at least 2 torrents report, and at least 1 of them a problem.

Known limit: a mild outage, in which less than about 10 % of a tracker's torrents fail and nothing else in U5 applies,
starts no hold. A higher bar would let more through, a lower one would hold healthy trackers for their everyday errors.
Persistence and the approval of every removal remain. Torrents whose state was not read (qBittorrent before Web API
2.11.7 with more torrents than the reading budget of U1) are silent, so the verdict rests on a sample in which the
unregistered ones, read first, weigh more: holds last longer there, never shorter. `healthy` is None when nothing is
known: all torrents are silent, or most of the active ones are blank because the client has just started. Unregistered
torrents wait then as well, but no streak is paused. Every unregistered torrent of an unhealthy host waits with
`UNREGISTERED_TRACKER_UNHEALTHY`; the hold has kind `unhealthy`, takes precedence over share and burst, and **cannot be
released**: it ends when the tracker works again.

*Clock.* While a host of the torrent is unhealthy its streak is `paused`: no scan is counted. In the first scan in which
all its hosts are healthy again and it is still unregistered, the streak starts again (`since` = that scan, `scans` =
1), because nothing the tracker said during the outage counts. `guard_released` is cleared. `baseline` stays, and is set
on a streak that had met both requirements when the problems began: it is old news and must not count against the
tracker when that works again. An unknown host neither pauses nor restarts. The runner judges the health for the clock
with the streaks as they were before the scan.

*Before acting* the verdict is made again from the fresh lists (section 7). Where the listing carries no tracker states
(qBittorrent), the states of all torrents that share a tracker host with a planned unregistered torrent are fetched
again, within the reading budget, not only those of the planned ones.

*Approvals.* If a tracker becomes unhealthy (or its torrents are held by U5) after the owner approved, the approval is
**withdrawn**, not kept for later: it was given for what the tracker said then, the waiting time starts again anyway,
and a removal days later, without a new look, is not what the owner confirmed. The candidate carries `approval_revoked`
with cause `tracker_hold`; the reason and the summary sentence say that the approval was withdrawn and why.

*Shown and audited.* The runner keeps one row per host (`tracker_host_state`: counts, `healthy`, hold kind, torrents
held, hold start) from the last evaluated run, served by `GET /unregistered/trackers`. Audit events
`tracker_hold_started` and `tracker_hold_ended` (`details {tracker_host, kind, held, torrents, working, problems,
unregistered}`) when a host's hold starts, ends or changes its kind (one of each).

**U7 Data.** The action is always removal: `remove_with_data` or `remove_keep_data` (never pause or tag). First match:

| Choice | When |
|---|---|
| `keep_required` | an arr uses it: any item CURRENT or UNKNOWN; it is in an arr queue; a media server lists a file from it; another torrent in any client shares the data or may (6.4 path overlap, cross-client match, possible linked copy **whatever `cross_seeds_use_hardlinks` says**); an unread client may use it (6.4b); no usable file list, or no content path |
| `keep` | nothing uses it, but nothing proves that it is unwanted either: never grabbed by an arr, grabbed but never imported, an item with status MISSING or REMOVED (this may be the last copy), video files that no import accounts for (5.8), or the download is not complete |
| `delete` | grabbed, imported, and every item REPLACED |

The owner's choice at approval (`delete_choices`) overrides `delete` and `keep`, never `keep_required`. Reason
`UNREGISTERED_DATA_KEPT` says why data stays. The media-server check (5.5) therefore also runs for unregistered torrents
that are not superseded, by path for imported files and by file name + size for the rest; with no media server
configured that condition is simply not checked, and the reason text says so. A vanished sharer makes a deletion wait
(6.4c). `cross_seed_policy = skip` applies (`KEEP`).

**U8 Rules and approval.** Tracker rules do not apply (seed time, ratio, grace, rule action): the tracker no longer has
the torrent, so nothing can be seeded for it. The UI and the user docs say this. Exclusions, the per-run cap, failed
sources, file-list indexing (4.4) and the audit log apply unchanged. **Every removal needs the owner's approval of that
one torrent, in automatic mode too** (`CandidateDecision.requires_approval`): `plan` defers it with `NOT_APPROVED`
unless its key is approved. Bulk approve takes them only as explicit ids the owner selected, like every bulk verb (there
is no "approve all that match a filter", and none may be added for this kind); it always uses each item's default data
handling, never the per-item choice to delete, and clears an older choice. `CandidateBulkIn.preview = true` changes
nothing and answers with `approve_totals`: count and bytes that would go as "torrent only" and as "with data", which the
UI shows before the owner confirms; the real call returns the same totals for what it approved. Report mode lists only.

**U9 Superseded and unregistered.** One candidate per torrent. The superseded path wins when it is ELIGIBLE by its own
rules and would remove the torrent: it has positive proof that the file was replaced, and turning this setting on must
not add an approval to what automatic mode already does. If the rule's action is pause or tag, the unregistered decision
wins whatever its status, unless it is KEEP. Otherwise an unregistered decision that is ELIGIBLE wins, because the rules
it would wait for protect a seeding duty that no longer exists, and pausing or labelling does not remove what the
tracker has already deleted. If both wait, the kind stays `superseded` and the unregistered reasons are appended. An
exclusion or a cross-seed `skip` keeps the torrent on either path. An unregistered decision never joins a data group
(5.6 X9): it has `data_group = ()`, and shared data is kept.

**Known limit.** Data kept because another torrent shares it is not cleaned up later: once the last sharer goes without
its data, no torrent refers to the files any more, and ArrJanitor does not look for orphaned files.

**U10 Cross-seeds.** Every torrent is judged by its own trackers only. A cross-seed that is registered elsewhere is
never removed by this section, and because it shares the data, the data stays (U7).

### 5.8 Video files that no import accounts for (rc.5)
"Superseded" (5.2) looks at the items the arrs imported from a torrent. A pack grabbed for 10 episodes of which 8 were
imported and replaced is superseded, yet it may hold the only copy of the other 2.
`TorrentAssessment.unaccounted_files` counts them, for every torrent an arr grabbed:
- a *video file* has a video extension, is not smaller than 10 % (movies) or 5 % (episodes) of the largest video file in
  the torrent, and is not a sample or extra while under
  half the size of the largest: by name (sample, trailer, proof, featurette, NCOP, NCED, creditless) or folder (extras,
  bonus, behind the scenes, deleted scenes, interviews);
- it is *accounted for* when its base name is the file name in the source path (`dropped_path`) of an IMPORTED event
  with this download id. An import without a source path, or whose file name is not in the list (renamed in the client),
  accounts for one file each. Parts (`cd1`, `cd2`) of an imported file count as imported. One file imported for several
  episodes is one file. Disc and part numbers count as parts (`cd1`, `part2` after an episode number or, for movies, a
  year). The same file name in several folders: the folder must match as well. Videos in archives and disc images are
  not seen and count 0;
- a cross-seed (5.6) takes the highest number of its parents. A torrent without a usable file list counts 0: its data is
  not deleted anyway (4.4).

If the count is above 0:
- **superseded path**: `CandidateDecision.requires_approval = True`, so automatic mode waits for the owner's approval,
  and the info reason `UNACCOUNTED_FILES` ("2 video file(s) in this torrent match no recorded import; check them before
  you approve"). Status, action and data rule stay as they were. In a data group (5.6 X10) the group waits until that
  member is approved. Pause and tag delete nothing and need no approval;
- **unregistered path**: `data_choice` is at best `keep` (5.7 U7), with the same reason.

The runner stores the count (`candidate.unaccounted_files`, `CandidateOut.unaccounted_files`), the summary sentence
names it, and approve works in automatic mode for every candidate with `requires_approval`.

### 5.9 Prowlarr as a second opinion on unregistered torrents (2.1)
"Unregistered" (5.7) rests on one source: the tracker's message. Prowlarr can search the tracker's **own site**, which
is often another system. It is a general source of the app (section 3), used here only for torrents that their tracker
says it removed.

**P1 It supports, it never decides alone, and it never stops anything.** Found on the site contradicts the tracker, and
the torrent is held back. Not found supports the tracker's message and nothing more: measured on one real installation,
17 of 24 healthy torrents were found; of the other 7, 4 answers were cut off, 1 title was so generic that 50 other
entries came back, 1 answer was empty, and **1 of 24 looked exactly like "removed"** (complete answer, another release
shown, the healthy torrent missing). Of 23 torrents that the trackers had removed, none was listed. A Prowlarr that is
down, slow, misconfigured or absent changes nothing: it is no `SourceFailure`, the run is not partial, and unregistered
torrents are handled as in 5.7. `prowlarr.last_error`, `RunStats.prowlarr_error` and the dashboard show it.

**P2 Pairs.** A tracker host and an indexer have different names, so they are paired once (`indexer_pair`). A
*suggestion* (same registrable domain as one of the indexer's site addresses, or one a subdomain of the other) is only
shown. A pair is used when the owner confirmed it, or when it is *proven*: a torrent of that tracker was found there by
its info hash (the test button does this search). A confirmed pair that a hash search proves becomes proven. An indexer
that vanished from Prowlarr or is a Usenet one gives `NO_INDEXER`. Hosts are never matched by the indexer's display
name.

**P3 What is searched, and when.** In `scheduled`, `manual` and `daily_check` runs that evaluate (no failed source, no
dry run), **as the very last step, after every removal and after everything else of the run is stored**, with no
database transaction open. The results count from the next run on. Reason: a removal rests on what the arrs and Plex
said a moment before; two minutes of searching in between would let Radarr import the old release again unnoticed. So no
search of any kind runs between reading the sources and acting: `apply` and `force` runs never search and use the latest
stored result, a run waits for a pair test that started before it, and a pair test is refused (409) while a run is going
on. Permanent test: `tests/api/test_order.py`.

The step takes at most 120 s: each search gets the remaining time as its timeout, none starts with less than 5 s left,
and one that is cut off by this limit counts for the day but says nothing. What is not reached waits for the next run.
If the app stops during the step, the run is complete all the same. A torrent is *due* when
- it is unregistered on all its trackers, its host is healthy (a share or burst hold of U5 does not matter: "still
  listed" tells an outage from a deletion), its streak is not paused, has the required scans, and is at most 24 h away
  from the required time (so that two checks a day apart fit into it);
- it is not already ELIGIBLE on the superseded path;
- the last check of this streak is at least 24 h old, or 6 days once it was found absent twice (5.10) or `maybe_listed`,
  so that a new answer comes before the old one runs out (P5).

Never-checked ones first, then the longest ago. Per indexer at most `searches_per_day` searches (default 10) in any 24
h, control searches and the owner's tests included; what exceeds it stays due and is not recorded. A torrent that is not
due is never searched, so nothing is sent for healthy torrents except the control.

*Control.* The first search for a tracker host in a run is for a living torrent of the same tracker. Each host has its
own, also when two hosts are paired with one indexer: one of them may be paired by mistake, and the other one's torrents
would prove nothing about it. It is a torrent of the tracker (complete, tracker answers OK), at most two tries per run,
chosen from what `listing_search` says about earlier controls: first the ones that were found, the latest first; then
the ones never tried; then the ones missed longest ago. So after a failed control other torrents have their turn, until
one is found. Within that the kind of the torrent to be checked comes first (a show with its season, a film with its
year), then what is easy to find in this order, then titles that an arr knew.

If no control is found, "not found" says nothing and the torrents of that host get `CONTROL_FAILED`; without any living
torrent `NO_CONTROL`. They are searched all the same: **found is proof on its own** and holds the torrent back. Hosts
whose control works are served first, so that a wrong pair does not use up the searches of a right one on the same
indexer. When controls failed on three days in a row (an indexer that was down does not count), the tracker *cannot be
checked*: `PairOut.cannot_check`, `failing_since` and a `problem` that says why, and the log event
`tracker_not_checkable`, once. One good control ends it. For films the control has to show that the year in the query is
understood; before `on` the control must be a film when the torrent is one, and match by year.

*Query.* `engine.search_target`: title and season for episodes and packs, title and year for movies, read from the
release title under which an arr grabbed it, else from the name in the client. No title: `NO_TITLE`. The season is asked
first and the episode only for a cut-off answer: measured on three trackers with hashes, "title S01", "title S01E02" and
the title alone each found 9 of 9 healthy episodes, but 5 of the 9 answers to the title alone were cut off. (The 17 of
24 of P1 were titles alone.) Films by title and year are not measured yet. Only the title goes out, to an indexer the
owner already uses for exactly that tracker. A .torrent file is never downloaded.

**P4 Verdict** (`engine.judge_search`), first match:
1. the answer's status is not OK -> `NO_ANSWER` with `LIMIT`, `INDEXER_DOWN` or `FAILED`;
2. an entry has our info hash -> `LISTED`, also in a cut-off answer and whatever the control said;
3. an entry **without** a hash has our name (case, separators and file extension ignored) or our size (within 0.5 %,
   sites round) -> `MAYBE_LISTED`. The same title without a hash and without a size on either side counts as well. An
   entry with another hash is another torrent, even with the same name; only 40 or 64 hexadecimal digits are a hash, and
   a 64-digit one that begins with our 40 is ours;
4. the answer may be cut off -> `NO_ANSWER`, `CUT_OFF`;
5. no entry is for the same title -> `NO_ANSWER`, `EMPTY`;
6. no control, or it failed -> `NO_ANSWER`, `NO_CONTROL` / `CONTROL_FAILED`;
7. else `ABSENT`.

*Cut off* (`contracts.prowlarr.looks_cut_off`): as many results as asked for or more (one tracker gave 194 for 100), a
round page size (25, 50, 75), or exactly as many as the most this indexer gave for any **other** query in the last 30
days (from 10 on, because small numbers repeat by chance; the same query is left out, because it gives the same number
again the next day). Page sizes seen for very common words: 100, 100, 50, 50, 100 on five trackers; the sixth returned
about 2,000 without a visible cut, which counts as cut off. A common word can also return nothing (`EMPTY`). A cut-off
answer that does not contain the torrent is asked **once** more with `SearchTarget.narrow_query` (the episode, or a year
or resolution added), which counts for the limit; if that looks cut off, too, or there is no narrower query, the verdict
stays `CUT_OFF`. This applies to the control as well.

**P5 Effect** (`UnregisteredInput.listings`). The latest real answer (not `NO_ANSWER`) of the current streak counts for
7 days:
- `LISTED`: from the next run on the unregistered decision **waits** with `UNREGISTERED_STILL_LISTED`. An approval,
  ordinary or in advance, is withdrawn with cause `still_listed`. The superseded path (U9) is not affected. The owner
  can skip, exclude or force it (6.8: it is in `unmet`, and `hit_and_run` counts as for an unproven message). It ends
  with a later answer or after 7 days. No ready date is given (`eligible_at` null): nobody knows when the two will
  agree. `CandidateOut.listing.contradicts` is true from the moment of the search, and from then on approving, single,
  bulk or in advance, is refused with 409 and this reason, also before the next run has drawn its conclusion;
- `MAYBE_LISTED`, `ABSENT`: status and action stay as in 5.7; the reasons `LISTING_MAYBE` / `LISTING_ABSENT` tell the
  owner;
- no real answer: as in 5.7, with `LISTING_NO_ANSWER` and why, if a check was tried.

A new streak (U4) starts without evidence. With Prowlarr removed or switched off `listings` is empty.

**P6 Kept.** `listing_search` holds one row per check with the searches sent for it and how many results each gave (2
when narrowed), and per check that ended without one (`NO_TITLE`, `NO_INDEXER`; these do not count for the limit), for
30 days. Audit: `listing_contradiction` when a torrent becomes `LISTED` and when that ends. Single checks are log events
(11.1), not audit entries.

**Simulation** (`tests/engine/test_site_simulation.py`; 270 outages, two scans a day, of which 17 let 29 living torrents
through the rules of 5.7; "would be removed" by 5.10, mean of 100 worlds):

| Site | would be removed | still offered to the owner |
|---|---|---|
| the tracker's message alone (hypothetical) | 29 | 17 outages |
| truthful with hashes, also 72 h behind | 0 | 0 |
| truthful without hashes; down; always empty; always cut off | 0 | 17 outages |
| false `ABSENT` at 1 in 24 / 1 in 12, drawn anew for every check | 0.13 / 0.33 | 2.7 / 5.0 outages |
| the same, always for the same titles | 1.15 / 2.23 | 1.2 / 2.3 outages |
| as measured (1 empty, 5 cut off, 1 false of 24), same titles | 0.79 | 7.8 outages |
| the same, and the narrower query gives complete answers | 1.08 | 2.3 outages |

When a title is always missed, the second check adds nothing. Before `on` is built it needs a second, different query as
independent evidence, and the record of A2 must show what the real rate is. A site that loses its database together with
its tracker is not covered.

### 5.10 Automatic removal of unregistered torrents (setting `unregistered_auto`, 2.1)
Values: `off` (default), `show_only`, and later `on`. **2.1.0-rc.1 offers `off` and `show_only`.** U8 stays true until
`on` exists: every removal needs the owner's approval.

**A1 Ready** (`CandidateDecision.auto_removal.ready`), all of:
- the unregistered decision is ELIGIBLE by 5.7 with everything in it: said by all trackers, required scans and hours,
  healthy tracker, no hold;
- at least 5 other torrents of the tracker work now (`AUTO_FEW_OTHERS`): "no answer from the tracker" or a tracker on
  which hardly anything works is never a reason to remove;
- its files stay by default, `data_choice` is `keep` or `keep_required` (`AUTO_DATA_NOT_KEPT`). Where they would be
  deleted the owner decides: after a removal that keeps them no torrent refers to them any more, and ArrJanitor does not
  look for orphaned files;
- found `ABSENT` twice in this streak, at least 24 h apart, the latest at most 7 days ago, and since the first of them
  neither `LISTED` nor `MAYBE_LISTED` (`AUTO_NOT_CONFIRMED`). `NO_ANSWER` in between neither counts nor resets.

**A2 Show only.** The candidate says "would be removed automatically" or why not, in every mode; the times of the two
searches are values (`confirmed_at`), not text, so that the UI shows them in local time; one `would_remove` audit entry
per streak when it becomes ready; counts in `RunStats` and on the dashboard. Nothing else changes, and approving works
as before. *The record* (`would_remove`, `GET /unregistered/would-remove`), from which the owner decides whether to
trust the automatic path: one row per torrent, written when it first becomes ready, with the tracker's message, the
start of the streak and the two searches. Every later evaluated run updates what became of it: `still_deleted`;
`removed` (by ArrJanitor); `left_client`; `listed_again` (found on the site later); **`working_again`** (a tracker
accepted it later). The last one means that the removal would have been wrong. It is final, whatever happens afterwards,
gets a `would_remove` audit entry with result `failed`, and is counted on the dashboard. A silent client or an error
that means nothing changes no outcome. Rows survive the torrent, the candidate and the client; they are deleted 180 days
after the last change.

**A3 On (specified, not built in rc.1).** Only in automatic mode, only in the daily check (6.7 V3), which then also
starts when something is ready. The second `ABSENT` must be at most 26 h old, so Prowlarr down for a day means no
automatic removal. It cannot come from the removing run itself, because nothing is searched before a removal (5.9 P3).

*Conditions before `on` is built:* (1) the second confirmation is a **different kind of search** than the first (season,
then the episode or the title): Engine's simulation shows that repeating an identical search adds nothing for titles the
site's search never shows, about 1 in 24. (2) The control of a film matches by year. (3) The record of A2 shows no
torrent that works again over several weeks. (4) Films by title and year are measured. Always `remove_keep_data`. At
most 5 per tracker host in any 24 h, within `max_actions_per_run`; the rest the next day. A skipped, excluded or
never-approved torrent of another kind is not touched by it. A tracker that gives no answer (timeouts, silence) never
leads here: 5.7 counts only an explicit message.

## 6. Safety rules, planning, modes, actions (Engine: `evaluate`, `plan`, `execute`)

`evaluate` processes the assessments that are superseded or, with the setting of 5.7 on, unregistered, and returns one
`CandidateDecision` each. This section describes the superseded path; 5.7 (U4-U9) says what is different for
unregistered torrents.

### 6.1 Rule selection (tracker matching)
- Tracker host = `models.tracker_host(url)`: `urlsplit(url).hostname`, lowercased, trailing dot stripped
  (R4); empty/None skipped. Works for http(s) and udp. Patterns are compared the same way. The persisted and
  returned `tracker_hosts` use the same function, so what the UI shows is what rules match.
- Pattern `example.org` matches host `example.org` and any subdomain (`tracker.example.org`).
  Pattern `*.example.org` matches subdomains only. Patterns are lowercase DNS names (validated by the API).
- Candidates: enabled non-default rules sorted by `(priority, id)`. Walk the torrent's trackers in client
  order; the first rule (in rule order) with a pattern matching any tracker host wins; `tracker_host` = the
  first host of that torrent that matched it. No match -> the default rule, `tracker_host` = first tracker host.
- **No tracker host reported (rc.5)** -> `WAITING` with `NO_TRACKER_HOST` ("The client reports no tracker for this
  torrent, so no tracker rule can be chosen. It is never removed automatically: remove it by hand in the client, or
  exclude it."), `eligible_at` None. A strict tracker's rule could apply, and the default rule must not stand in for it.
  `rule_id`/`rule_name` show the default rule, `tracker_host` is None; the other checks still add their reasons. This
  holds for torrents that really have no tracker, too: remove those by hand.

### 6.2 Checks (all evaluated; every failure adds a reason)
1. Exclusions: `label` matches `category` or any `tag` (case-insensitive, exact, trimmed) -> `EXCLUDED_LABEL`;
   `hash` equals the hash -> `EXCLUDED_HASH`. Either -> status `KEEP`.
2. Grace: `now - superseded_at >= rule.grace` else `GRACE_NOT_ELAPSED`. For a torrent in `ScanSnapshot.reappeared` the
   grace starts at the later of `superseded_at` and the reappearance, and `now` must be later than the reappearance
   (rc.5, 6.6).
3. Seed thresholds. Seed time = `seeding_time` if not None, else `now - completed_at` if `completed_at`,
   else unknown. Ratio = `ratio` or unknown. Unknown value for a configured threshold -> that threshold
   fails with `SEED_DATA_UNKNOWN`.
   - none configured -> pass; `ALL` -> every configured threshold must pass; `ANY` -> at least one.
   - failures report `SEED_TIME_NOT_MET` / `RATIO_NOT_MET` (only when the requirement as a whole fails).
4. Cross-seed (6.4).
- Status: `KEEP` if excluded or cross-seed `SKIP`; else `WAITING` if grace or seed requirement fails; else
  `ELIGIBLE` with reasons `(ELIGIBLE, [CROSS_SEED_DATA_KEPT])`.
- `eligible_at` (display only): max of `superseded_at + grace` and, if a seed-time threshold is what is
  missing, `now + (min_seed_time - seed_time)`; None when it depends on ratio or data is unknown.

Ratified (R5): a configured threshold of 0 still needs known data (`SEED_DATA_UNKNOWN` otherwise); ratio NaN or
negative and negative `seeding_time` are unknown; `completed_at`/`superseded_at` in the future (clock skew) fail
seed time / grace. WAITING decisions carry the effective action, `delete_data` and `reclaimable_bytes` (UI shows
them as "potential"). For ELIGIBLE, `eligible_at` = end of grace.

### 6.3 Actions
| `RuleAction` | adapter call | `delete_data` | `reclaimable_bytes` |
|---|---|---|---|
| `remove_with_data` | `remove(h, delete_data=True)` | True | `size_bytes` |
| `remove_keep_data` | `remove(h, delete_data=False)` | False | 0 |
| `pause` | `pause(h)` | False | 0 |
| `tag` | `add_tag(h, rule.action_tag)` (API requires `action_tag`; Engine copies it into `CandidateDecision.action_tag` and `PlannedAction.tag`) | False | 0 |
`reclaimable_bytes` is an estimate: data also hardlinked elsewhere frees nothing (filesystem checks: section 13).

### 6.4 Shared data (cross-seeds)
Two torrents in the **same client** share data if `content_path`s are equal, or one is a path-prefix
(directory) of the other, or (when both have `files`) any `save_path/file` path is common.
If the candidate shares data with any other torrent in that client (`shares_data_with`, sorted hashes):
- policy `remove_torrent_only` (default): `remove_with_data` becomes `remove_keep_data`
  (reason `CROSS_SEED_DATA_KEPT`, `delete_data=False`, reclaimable 0); other actions unchanged.
- policy `skip`: status `KEEP`, reason `CROSS_SEED_SKIPPED`. Across **different clients** (security F3, ratified
  2026-12-27; only when the snapshot has more than one client), another client's torrent shares data if `content_path`s
  are equal, **or** torrent name (NFC, case-folded) and total size are equal, **or** any file has the same base name
  (NFC, case-folded) and size; an unknown size on either side counts as equal. Files < 1 MiB, and typical extras (`.txt
  .nfo .sfv .md5 .jpg .jpeg .png .gif .url .exe .srr .nzb`) whose size is unknown, are ignored so boilerplate like
  "RARBG.txt" does not make everything shared. Paths are not compared otherwise (mount points differ between
  containers). Same-client copies with equal name+size in different directories: see "possible linked copies" below
  (until 2735289 they were treated as separate data). Those cross-client matches apply the same policy and are listed in
  `CandidateDecision.shares_data_with_other_clients` as `(client_id, hash)` (API: `CandidateOut.
  shares_data_with_other_clients`); `shares_data_with` stays same-client only. Ratified (R6): every data path is
  compared (content_path plus every `save_path/file`, equality or directory prefix). A candidate with an empty
  `content_path` never deletes data (downgraded with `CROSS_SEED_DATA_KEPT`). Unknown parts (4.4 step 8, 2.0.0-rc.2): a
  torrent with `size_bytes` 0 (a magnet whose metadata has not arrived, rc.5) has an unknown size, which counts as equal
  in every comparison of name and total size; a file with size `None` counts as equal in every size comparison above (it
  can share data, it is never ignorable boilerplate, except the size-less extras already listed); a size of 0 inside a
  list is compared like None here, but not as cross-seed proof (5.6 X2a). A torrent with `file_list_problem`: as the
  **candidate**, its own data is never deleted (`remove_with_data` -> `remove_keep_data`, `delete_data=False`,
  reclaimable 0, info reason `FILE_LIST_UNUSABLE` "the client gave no usable file list: <text>"; policy `skip` -> `KEEP`
  with the same code); as **another torrent**, it is compared by `content_path` (same client: equality or directory
  prefix) and by name + total size (both cases), the rc.1 view; its files are unknown, so this is a documented residual
  (a renamed-folder cross-seed with an unusable list is not seen).

**Possible linked copies (same client, ratified 2026-12-27; 2.0.0-rc.1).** Within ONE
client, another torrent whose data does not overlap by path (rule above) but matches by torrent name + total size, or
by any file base name + size (same normalisation and F3 thresholds: files < 1 MiB and size-less extras ignored, unknown
size on either side counts as equal), in a DIFFERENT directory is a *possible linked copy*: a cross-seed tool may have
made it with symlinks (deleting this data breaks it), hardlinks or copies (deleting is safe). Link types are not
visible through client APIs, so the global setting `cross_seeds_use_hardlinks` (`Policy.cross_seeds_use_hardlinks`,
default **false** = protective; only literal `True` turns it off) decides:
- false (default): treated like shared data. Policy `skip` -> `KEEP` with `POSSIBLE_LINKED_COPY`; otherwise
  `remove_with_data` -> `remove_keep_data`, `delete_data=False`, reclaimable 0, info reason `POSSIBLE_LINKED_COPY`
  ("N other torrent(s) in this client have the same files in another directory; if they were linked with symlinks,
  deleting this data would break them"). **Behaviour change:** such copies were previously assumed separate data and
  the data was deleted.
- true: the action is unchanged; data is deleted, but the other copy may hold the same blocks (hardlink), so
  `CandidateDecision.reclaimable_uncertain=True` and the ELIGIBLE message adds "may not free space". `reclaimable_bytes`
  stays the full size (an upper bound).
- Either way the hashes are listed in `CandidateDecision.possible_linked_copies` (sorted, same client). Real path
  overlap is always sharing (above); the setting never overrides it nor cross-client (F3) matches.
- API: `SettingsOut/SettingsPatch.cross_seeds_use_hardlinks`; `CandidateOut.possible_linked_copies`,
  `.reclaimable_uncertain` (false whenever `delete_data` is false); `DashboardOut.reclaimable_uncertain_bytes`,
  `.ready_uncertain_bytes` (the parts of `reclaimable_bytes` / `ready_bytes` that may not be freed; UI shows "up to").
  UI: the setting carries a warning (turn on only if the cross-seed tool uses hardlinks or copies, never symlinks).
- General caveat: `reclaimable_bytes` is always an upper bound when the arr imported by hardlink (the library file
  keeps the blocks); only the uncertain cases above are flagged.

### 6.4b Clients not read in this run (2.0.0-rc.2)
A client that held torrents but is not read in a run still knows where data lives: its last-seen torrents are
passed to the engine as `ScanSnapshot.unread_clients` (`UnreadClient`: `client_id`, `name`, `reason`, `last_seen_at`,
`torrents` as `TorrentInfo` with cached `files`/`file_sizes` where known, `trackers` ()):
- **disabled** clients (`enabled` false) with torrent rows: `client_id` is the client's id; for as long as the client
  stays disabled;
- **removed** clients: `DELETE /download-clients/{id}` copies its torrent rows to `retired_torrent` first; they are
  passed for `RETIRED_TORRENT_DAYS` (30) days with `client_id` = minus the former id (never a live id), then pruned.
  A retired hash seen again in a client that was read (the client was added back) is dropped at once;
- a client whose read **failed** is not listed: the run is partial and executes nothing (section 7).
Engine rule: unread torrents are never assessed, decided or planned; they only count as possible users of data.
For every decision that would delete data, the cross-client F3 rule of 6.4 is applied against every unread torrent
(content_path equal, or name + total size equal, or any file base name + size equal, same thresholds and
normalisation; an unread torrent without a file list is compared by content_path and name + size only). A match
applies the cross-seed policy like 6.4: with policy `remove_torrent_only`, `remove_with_data` -> `remove_keep_data`,
`delete_data=False`,
reclaimable 0, info reason `UNREAD_CLIENT_DATA_KEPT` ("data may be used by N torrent(s) in <client> (<reason>,
last seen <date>); removed without data"); `skip` -> `KEEP` with the same code. Matches are listed in
`CandidateDecision.shares_data_with_unread` (sorted keys); the runner stores them with names
(`candidate.shares_data_with_unread`, API `CandidateOut.shares_data_with_unread_clients`
`[{client_id, client_name, hash, name, reason}]`). Data groups (5.6 X9): a group whose members may share data with an
unread torrent cannot be deleted as a whole (the unread torrent cannot be removed with it), so 6.4 applies to every
member (keep data). `unread_clients` is always set, whether `clean_cross_seeds` is on or off.
Why per torrent and not "no data deletes while any client is unread": owners keep spare clients disabled, and a
global block would silently stop all cleanup; the targeted rule uses the same evidence as live cross-client sharing.
Known limit: torrents added to a client after it was last read are unknown.

### 6.4c Torrents that vanished recently (rc.5)
A torrent that leaves the list of a client that was read, without ArrJanitor having removed it, may really be gone, or
the list may be short by that one torrent; 4.6 cannot tell for a single torrent. Its last-seen data (table
`vanished_torrent`, copied from the torrent row, cached file list included) is passed as `ScanSnapshot.vanished` for
`VANISHED_HOLD` = 24 h, counted from the first run whose list lacks it (`vanished_at`). Counting from when it was last
seen would end the hold before it starts when ArrJanitor was off for a day. This holds for a cross-seed's original that
was removed by hand, too (5.6 X6): the cross-seed waits a day first. It is deleted when the hash is listed again, when
the hold ends, or with its client.

Engine: vanished torrents are never assessed, decided or planned. For every decision that would delete data, both the
same-client path rule and the cross-client rule of 6.4 are applied against every vanished torrent. A match makes the
decision `WAITING` with `VANISHED_SHARER` ("<name> has the same data and left <client>'s list <when>; data is deleted
from
<hold end> on if it stays away"), listed in `shares_data_with_vanished`; `eligible_at` is at least the hold end. Waiting
and not "keep data": the state resolves itself within a day, while a removal without data would leave the files behind
for good. In a data group (5.6 X9) one such member makes the group wait. If the candidate was approved, the runner
withdraws the approval, sets `approval_revoked = {at, from_action, to_action: null, cause: "vanished_sharer"}` and adds
to the reason "Your approval was withdrawn; approve again after that"; the summary sentence says the same.

Permanent regression test (from review): original superseded and eligible, cross-seed in the same folder listed ->
`remove_keep_data`; the same scan with the cross-seed missing from the list must not give `remove_with_data`.

### 6.5 Planning (`plan`) and execution (`execute`)
- Ordered by `(superseded_at, key)`. `REPORT`: no actions; every ELIGIBLE -> deferred `REPORT_MODE`. `MANUAL`: ELIGIBLE
  and key in `approved` -> action; other ELIGIBLE -> deferred `NOT_APPROVED`. `AUTO`: all ELIGIBLE, except that a
  decision with `requires_approval` (5.7 U8, 5.8) needs its key in `approved` as in `MANUAL`. Then keep the first
  `max_actions` (0 = none); rest deferred `CAP_REACHED`.
- `execute(dry_run=True)` calls nothing and returns `DRY_RUN` per action. Real execution per action:
  OK; `TorrentNotFoundError` -> `GONE`; `ServiceUnreachableError`/`AuthenticationError` -> `FAILED` and all
  later actions for that client `ABORTED`; other `IntegrationError` -> `FAILED`, continue. Never raises.
- The runner never calls `execute(dry_run=False)` in a run that has any source failure (section 7).
- Ratified (R7): an invalid policy (not exactly one enabled default rule, TAG rule without tag) makes `evaluate`
  raise `ValueError`; the runner fails the run with `invalid rules: ...` and executes nothing. `execute` treats
  any `dry_run` other than literal `False` as a dry run; a non-IntegrationError from an adapter -> FAILED and that
  client's remaining actions ABORTED; the same key twice in a plan -> the second is ABORTED; error text is
  truncated to 500 chars.

### 6.6 Modes and candidate lifecycle (runner; the engine is stateless)
Candidate rows exist for every torrent that has ever been superseded. Each run maps the Engine decision
`D` and the mode to a status:

| Previous status | D = KEEP | D = WAITING | D = ELIGIBLE |
|---|---|---|---|
| (new), waiting, eligible, pending_approval, kept, not_superseded, failed | `kept` | `waiting` | report: `eligible`; manual: `pending_approval`; auto: executed -> `done`/`failed`/`gone` (or stays `eligible` if deferred by cap) |
| approved | `kept` (approval revoked, audited) | `waiting` (revoked; an approval in advance stays, 6.7 V4) | executed -> `done`/`failed`/`gone` (cap: stays `approved`) |
| skipped, excluded, done | unchanged (sticky) | unchanged | unchanged |
| gone, or done by a removal, and the torrent is listed again (rc.5) | as (new), see "Reappeared" | as (new) | as (new) |
Approved in advance (rc.6, 6.7): `waiting` stays `waiting` and keeps the approval; ELIGIBLE gives `approved`, removed by
the daily check only. Additionally: no longer superseded -> `not_superseded` (except sticky); torrent absent from a
client that was read successfully -> `gone` (except `done`). `failed` in manual mode needs a new approval. `pause`/`tag`
actions run once: the candidate becomes `done` and is not acted on again unless `reset`. Approval scope (2.0.0-rc.1): an
approval covers the action the candidate showed when approved, or a less destructive one (rank tag < pause < remove keep
data < remove with data; `delete_data` false -> true always counts as more destructive). If a later evaluation makes the
action more destructive (e.g. `cross_seeds_use_hardlinks` turned on, a sharer disappeared, the rule changed), the key is
not passed to `plan` as approved, the candidate moves `approved -> pending_approval` (decided_by/at cleared, audited
"approval revoked: the action is now ..."), and nothing runs until it is approved again
(`services/lifecycle.py::approval_covers`). The candidate then carries `approval_revoked = {at, from_action, to_action}`
(DB JSON, migration 0006; `CandidateOut.approval_revoked`, null otherwise), kept across runs until the next owner verb
(approve/skip/exclude/reset) clears it. User verbs (API 8.3): approve (`pending_approval`, `failed`; in manual mode, and
in automatic mode for a candidate with `requires_approval`) -> `approved` and starts an apply run (or queues one right
after the current run); skip -> `skipped`; exclude -> `excluded` + hash exclusion; reset (`skipped`, `approved`,
`excluded`; for excluded it deletes the hash exclusion) -> `waiting` until the next run recomputes it. Deleting a hash
exclusion also returns its `excluded` candidates to `waiting`. Candidates in `skipped`, `excluded`, `done`, `gone` are
**never passed to `plan`** (the runner filters them), so auto mode cannot act on a skipped torrent. Every status change
writes an audit `candidate_status` entry; every verb writes `user_decision`.

**Reappeared (rc.5).** `gone` used to be final. A torrent that is listed again after its candidate was `gone`, or after
a confirmed removal (`done`), is evaluated afresh: `decided_by/at`, `approval_revoked`, the data choice, `executed_at`
and `result_message` are cleared and the status is computed as for a new candidate, so an old approval never revives.
`candidate.reappeared_at` is set and passed as `ScanSnapshot.reappeared`; the rule's grace starts again from there
(6.2), so nothing becomes eligible in the scan that finds it. With a grace of 0 it still needs one more successful scan:
the engine keeps a torrent `WAITING` (`GRACE_NOT_ELAPSED`, "came back in this scan; needs one more scan") while `now` is
not later than its `reappeared` time, which is the `now` of the run that found it. Hash exclusions still apply.
`skipped` and `excluded` survive an absence: they are the owner's word about this hash. `done` after pause or tag stays
`done`. A `done` removal from before rc.5 counts as reappeared only after a run has seen it absent
(`candidate.absent_since`).

**Unregistered candidates (rc.5, 5.7)** use the same statuses, with these differences: ELIGIBLE gives `pending_approval`
in manual **and automatic** mode; approve works in both; approve takes `{delete_data}` (stored as the data choice,
cleared by reset, revocation and reappearance); an approval is revoked like any other when the torrent is no longer
eligible. When the tracker lists the torrent again, or the setting is turned off, the candidate becomes
`not_superseded`. If the kind changes, in either direction, the status is recomputed and an approval never carries over.
A candidate that is `done` after pause or tag and then becomes an unregistered one is opened again.

**Mode change**: `PATCH /settings` with a different `mode` re-plans the existing queue at
once, without a scan and without executing anything (`lifecycle.status_on_mode_change`):
| New mode | eligible | pending_approval | approved | every other status |
|---|---|---|---|---|
| manual | `pending_approval` | unchanged | unchanged | unchanged |
| auto | unchanged | `eligible` | `eligible` | unchanged |
| report | unchanged | `eligible` | `eligible` (approval cleared) | unchanged |
Candidates that need approval in every mode (rc.5, kind `unregistered`): automatic is like manual in this table.
Approvals moved to `eligible` lose `decided_by`/`decided_at`; switching back to manual does not restore them. One
audit `candidate_status` entry summarises the change ("mode changed to manual: 27 candidate(s) re-planned (27
eligible -> pending_approval)"), not one per candidate. A run already in progress finishes with the mode it started
with; the next run recomputes everything.

**Kept by a media server**: a torrent the arrs call replaced but a media server still lists is not
superseded (5.5), so it gets no candidate; it is findable as `GET /torrents?reason=still_in_media_server` (the reason
message names the server and item), counted in `RunStats.kept_by_media_server`, the `run_finished` message ("9 kept
by media server") and `DashboardOut.kept_by_media_server`.
A partial run does not evaluate: torrents already in the snapshot keep the verdict of the last
evaluated run (`superseded`, `headline_reason`, reasons), with this run's outage reasons (`instance_unavailable`,
`media_server_unavailable`) appended, so the kept list, `RunStats.kept_by_media_server` and the dashboard count stay
at their last evaluated values during e.g. a Plex outage. Only torrents new to the snapshot take the partial run's
view. `DashboardOut.evaluated_at` is the start of the last `succeeded` run ("as of" for these values).

### 6.7 Approving in advance and the daily check (rc.6)
Owner request: approve a candidate that is still waiting, and let a daily check remove it once it is ready.

**V1 Approving.** `approve` with `in_advance: true` is allowed for a `waiting` candidate of either kind. The status
stays `waiting`; `candidate.advance_approval` stores who, when, the action and `delete_data` shown (for kind
`unregistered` including the owner's data choice), the number of unaccounted files (5.8) shown, and `ready_at` as shown.
Without the flag approving a waiting candidate stays a 409, so an existing script cannot approve in advance by accident.
For a candidate that is ready the flag changes nothing: approving acts at once, as before. Refused (409) with the
reason:
- in report mode (it never acts), and while the daily check is switched off (nothing would ever carry it out);
- in automatic mode for a candidate that does not need approval: automatic mode removes it by itself when it is ready.
  For one with `requires_approval` it works as in manual mode, because automatic mode would ask for that approval;
- when waiting does not end by itself: `NO_TRACKER_HOST`, `UNREGISTERED_OTHER_TRACKERS`;
- for kind `unregistered` while its tracker is unhealthy (5.7 U5b): the approval would be withdrawn at once.

**V2 Only the daily check carries it out.** When the candidate becomes ELIGIBLE, any scan moves it to `approved` with
the reason `AWAITS_DAILY_CHECK`, and it keeps `advance_approval`. Scheduled, manual and apply runs never pass it to
`plan` as approved. The owner was promised a check at a known time, and a removal at any other time would surprise him;
a scan adds nothing that the daily check does not do. To have it removed sooner he approves it again: it is ready then,
so that is an ordinary approval, which clears `advance_approval` and acts at once.

**V3 The daily check** is a run with trigger `daily_check` in the mode that is set: the full pipeline of section 7,
fresh reads and "before acting" included, with the ordinary **and** the advance approvals passed to `plan`. It starts at
`daily_check_time` (default 04:00: outside the hours skipped or repeated by daylight saving time in most zones, and
after the usual nightly jobs) in the time zone of the `TZ` variable (UTC if unknown), if `daily_check_enabled` (default
on) and at least one advance approval is outstanding. Without one, no run is started and nothing is read, so the default
is safe.
- *Once per day.* `job_state.last_due_at` holds the last due time that was handled. A check is due when the latest due
  time at or before now is later than that. So a check missed because the app was off runs once, 60 s after the start at
  the earliest, however many days were missed. The first start of rc.6 stores the current time and runs nothing.
- *Daylight saving time.* Due times are computed per local date. A time that does not exist on that date moves by the
  length of the gap (02:30 becomes 03:30); one that exists twice means the first. Never two checks for one date, unless
  the owner sets a new time: due times count from the moment of the change, so a later time on the same day is a second
  check that day with its own limit per run (a deliberate act), and an earlier one runs the next day.
- *Another run is going on:* it starts right after that one.
- *Failed or partial* (a source could not be read): again after 30 minutes, at most 3 attempts per due time, then the
  next day.
- *Limit per run.* `max_actions_per_run` applies. **The rest is taken the next day, not in further runs of the same
  night:** the limit is the owner's brake, and a chain of runs would remove it. `expected_removal_at` counts it:
  approvals are taken in the order of `plan`, so with a limit of 10 the 11th ready one shows the day after. The
  dashboard says it in numbers: how many are due at the next check, how many of them it removes, when the last one goes,
  the limit, and a sentence that names where to change it.

Audit: one `daily_check` entry per check that ran, `approval_withdrawn` per V4. `DashboardOut.daily_check` shows the
next check, what is approved, and the last result.

**V4 What the approval covers, and when it ends.** Every rule and check must pass in the daily check itself, on fresh
data. The approval covers what the owner saw or less (6.6 `approval_covers`). Any evaluated run withdraws it as soon as
it sees one of these, so that the owner learns it early; `approval_revoked` gets the cause, `in_advance: true` and a
sentence, the summary says it, and the audit log has an `approval_withdrawn` entry:

| Cause | When |
|---|---|
| `more_destructive` | the planned action is more destructive than approved |
| `other_kind` | superseded became unregistered, or the other way round |
| `no_longer_candidate` | the library uses it again (the replacing file changed), or its tracker lists it again |
| `kept` | it is KEEP now: excluded by label, or the cross-seed policy `skip` |
| `more_unaccounted_files` | more never-imported videos than were shown |
| `tracker_unhealthy` | kind `unregistered`: a tracker of it is unhealthy (5.7 U5b) |
| `returned` | it was gone from the client and came back (6.6) |

It is **not** withdrawn when only the date moves: a rule was edited, the seeding clock or the unregistered streak
started again, a share or burst hold (5.7 U5) or a vanished sharer (6.4c) makes it wait longer. While the hold for a
vanished sharer runs, a planned action that is more destructive only because the sharer is missing does not end the
approval either: the sharer may come back. Once the hold is over the action counts again. An unregistered torrent whose
trackers give no answer at all (client restarted) or only errors that mean nothing stays `waiting` with
`UNREGISTERED_NOT_CONFIRMED` instead of becoming `not_superseded`, so that its approval stays visible and can be
cancelled; an answer that lists the torrent ends it. `ready_at` next to
`ready_at_when_approved` shows the change. This differs from an ordinary approval, which those two end: an ordinary one
is for now, an approval in advance is for "when everything is fine".

**V5 Taking it back.** The verb `cancel`, single and bulk, ends an approval in advance (the candidate stays `waiting`,
or becomes `pending_approval` if it is ready) and an ordinary one that has not run yet (`pending_approval`). skip,
exclude and reset end it, too (reset is allowed for a `waiting` candidate only if it is approved in advance). A change
to report mode ends all of them, a change to automatic mode those of candidates that need no approval (6.6 mode change).

**V6 Data groups** (5.6 X10). A group is removed as a whole, so every member must be ELIGIBLE and approved, in advance
or not, or need no approval in automatic mode. `advance_approval.waits_for` lists the members that still need an
approval. A group with at least one advance approval is removed by the daily check only.

### 6.8 Forced removal (rc.6)
Owner request: remove a candidate ahead of time. Only on the owner's explicit request for named torrents: there is no
filter form, no setting and no schedule for it.

**W1 What it overrides.** Exactly the rules in `CandidateDecision.unmet`: `SEED_TIME_NOT_MET`, `RATIO_NOT_MET`,
`SEED_DATA_UNKNOWN`, `GRACE_NOT_ELAPSED`, `UNREGISTERED_NOT_PERSISTENT`, and `UNREGISTERED_TRACKER_HOLD` (share and
burst: the holds the owner may release anyway). A forced removal is the approval at the same time.

**W2 What it never overrides** (`force_blockers`): KEEP for any reason (excluded, cross-seed policy `skip`; reset
first); a torrent that is not a candidate any more (the arrs use a file of it, it is in an arr queue, never imported,
Plex lists it); `skipped` (reset first); `NO_TRACKER_HOST` (which rule would be broken is not known);
`UNREGISTERED_TRACKER_UNHEALTHY` (what the tracker says cannot be believed, 5.7 U5b), `UNREGISTERED_OTHER_TRACKERS`,
`UNREGISTERED_NOT_CONFIRMED`; a torrent that came back in this very scan (6.6); any failed or untrusted source; a rule
action that is not a removal. Blockers that protect only data, `VANISHED_SHARER` and `FILE_LISTS_INCOMPLETE`, do not
apply when the data is kept. Shared data is kept as in an ordinary removal (6.4, 6.4b). The limit per run does **not**
apply: the owner picked every torrent and confirmed the counts and bytes, which is a stronger brake, and removing 10 of
a confirmed list of 14 would not be what he confirmed. Instead one request may hold at most 50 torrents, group members
included (`FORCE_MAX_TORRENTS`); the preview refuses a longer one and says so.

**W3 Evaluation does not change.** `evaluate` returns the same decisions as without this feature and only describes
them: `unmet` with real numbers, `force_blockers`. `plan_forced` makes the plan from ordinary decisions, so the feature
cannot influence what is removed when it is not used (frozen comparison with rc.5). A forced run does not postpone the
next scheduled scan.

**W4 Preview.** `POST /candidates/force/preview` answers from the last evaluated scan: per torrent the overridden rules
with numbers, tracker and rule, what happens to the files and why, bytes, `hit_and_run` (the seed time or ratio of the
rule for its tracker is not met, so the tracker may count this against the owner; left out only for an unregistered
candidate whose wait is complete on a healthy tracker, never because of a single or unconfirmed message), unaccounted
files, and the group. It stores a `force_request` (previews nobody confirmed are deleted after a day) with a token,
valid 10 minutes, once. Only the sha256 of the token is stored, and it is compared in constant time. The token is null
if anything blocks: one blocked torrent stops the whole request, and `refused` names it.

**W5 Groups.** Forcing one member never forces the others silently. With `whole_group` every member is part of the
preview, each with its own overrides, and a blocked member blocks the request. Without it only the named torrent is
removed and, if others share its data, the data is kept; `not_included` lists them.

**W6 Confirming.** Any signed-in session or the API key may confirm a token (there is one admin account); the audit
entry names who confirmed. A torrent may be named only once per preview (422). `POST /candidates/force {token}` starts a
run with trigger `force` (or queues it behind the current one). It does the full pipeline of section 7 with fresh reads
and "before acting", but plans with `plan_forced` and acts on nothing else, not even on approved candidates. Before it
executes, the fresh decisions are compared with the preview. The request is **refused as a whole** and nothing is
removed if any torrent is worse than shown:
- it is not a candidate any more, has a blocker, or its kind, tracker or rule changed;
- the action is more destructive (6.6), or more bytes would be deleted;
- a rule is overridden that was not shown, or more is missing from one that was;
- its data group has other members, or there are more unaccounted files;
- the hit-and-run warning applies and was not shown.

Better is fine (it seeded on). A partial run refuses, too. The request then has status `refused` with a new preview and
a new token, so the owner can confirm what is true now. `GET /candidates/force/{id}` is polled for the outcome.

**W7 Modes.** Manual and automatic. In report mode preview and request are refused ("Report only never removes anything;
change the mode first"): that promise is the reason the mode exists.

**W8 Audit.** A `force` entry with who asked and, per torrent, what was overridden with the numbers of the fresh scan; a
refusal gets one with the reason. The `action` entries carry `details.forced` (`force_id`, `by`, `overridden` codes,
`numbers` as sentences).

### 6.9 Rare torrents (setting `protect_rare`, 2.1)
**R1 Rare** means: `TorrentInfo.seeders` is at or below the limit. The number is the size of the swarm as the client
last heard it from the tracker, **ourselves included**, because that is what trackers count; every text says so. The
limit is the rule's `rare_max_seeders` if set (0 = never rare), else the global one (default 3) if `protect_rare` is on,
else there is none (`models.rare_limit`). A rule's own limit works while the global switch is off. An **unknown** number
(None) counts as rare while a limit applies, with its own reason: on the measured installation 52 of 3,630 torrents were
unknown, 37 had 3 or fewer.

**R2 Effect.** A superseded torrent whose action removes it (with or without data: the swarm loses a seeder either way)
gets `requires_approval` and the reason `RARE_TORRENT` ("3 seeders including you; rare at 3 or fewer") or
`SEEDERS_UNKNOWN`. Status, action and data rule stay as they were, so it is shown as ready and the owner decides:
automatic mode asks, manual mode asks anyway and says why it matters. It is not protected for ever and does not vanish
from the list. When more seeders appear the flag goes away by itself.

**R3 Not** for kind `unregistered` (the tracker no longer counts), nor for pause and label actions.

**R4 Approvals.** The count is read again before acting. If a torrent is rare then and was not when the owner approved
it (ordinary or in advance), the approval is withdrawn with cause `became_rare`. An approval given while it was shown as
rare stays valid.

**R5 Forced removal** (6.8). The preview shows the seeders and warns; "rare now, not rare in the preview" is worse (W6).
It is no blocker.

**R6 Groups** (5.6 X10). As in 5.8: a rare member needs the owner's approval, and the group waits for it.

## 7. Runs and scheduler

A run (`services/runner.py`), executed in a single worker thread, at most one at a time (`409` otherwise; the run's
final commit and the release of the run slot happen together, so a run that reads finished never causes a 409):
1. Insert `run` (status `running`), audit `run_started`.
2. Build configs from enabled instances/clients; for each, `make_*` + `snapshot()`/`list_torrents()`.
   Errors -> `SourceFailure`, instance/client `last_error`; successes update `last_sync_at`, clear `last_error`.
3. `detect` -> `evaluate` (Policy from DB) -> `plan(mode, approved keys, max_actions_per_run)`. `dry_run` runs plan as
   `AUTO` regardless of mode and execute with `dry_run=True` (audit `action` entries with `dry_run=true`, result
   `dry_run`); candidate statuses are still updated per the real mode. **Before acting (rc.5, replaces 4.4 step 6).** If
   the plan holds an action and this is not a dry run, every enabled client is listed again (4.6 L4), new or changed
   torrents get their file lists (4.4 step 3, with a budget of its own, so an acting run can read up to twice
   `file_fetch_batch_size` x `file_fetch_max_batches` lists; an incomplete index blocks deletes), lists of planned
   torrents and their known sharers are refetched, tracker states of planned unregistered torrents are read again, and
   `detect`, `evaluate` and `plan` run on the result. Only that plan is executed. A cross-seed added while the scan ran
   is therefore seen. Arr history, arr queues and Plex are not read again. Remaining gap: a torrent added after the last
   list and before the removal. *Prowlarr (2.1, 5.9 P3)* is asked after step 5, when everything is stored. Nothing that
   takes longer may be added between step 2 and the removals. *For a later version:* read the arr queues and the
   affected items again directly before a removal with data. That would also close the remaining gap of a few seconds.
4. If any `SourceFailure` (arr instance or client): status `partial`, **no real actions**, and the candidate
   lifecycle is **frozen** (decided 2026-12-27): no new candidates, no status changes, no revoked
   approvals, no `not_superseded`/`gone` flips, reasons untouched. Only `run.stats`/`failures`, source
   `last_error` and the torrent snapshot of clients that were read are updated. Otherwise `execute`.
   `RunStats.evaluated` is false for partial runs and the `run_finished` message says "not evaluated (N source(s)
   failed: names)": its counts are not a statement about the library.
5. Persist `torrent` snapshot (per successfully read client: upsert seen, delete absent), candidates (6.6; skipped
   in partial runs),
   audit `action` per result, `run.stats`, status `succeeded` (or `failed` with `error` on an exception;
   failed runs execute nothing after the exception point).
6. **Confirming removals (rc.5; before step 5's persist).** After execution every client with a successful removal is
   listed again, up to 3 times, 2 s apart, until the removed hashes are gone. Still listed -> the action becomes
   `failed` ("the client accepted the removal but still lists the torrent"), nothing counts as freed, and the candidate
   is `failed`. List not readable -> the action stays `ok`, `candidate.removal_confirmed` is false,
   `RunStats.removals_unconfirmed` counts it, and the next successful scan settles it: absent -> confirmed, listed ->
   `failed`. Inside a data group each removal is confirmed before the next member runs; "still listed" or "not readable"
   fails the member and stops the group (5.6 X10), so data is never deleted under a cross-seed whose removal did not
   work. The runner does this by wrapping the adapters; `execute` is unchanged. The daily check (rc.6, 6.7 V3) and a
   forced removal (6.8 W6) are runs like any other, with triggers `daily_check` and `force`. Scheduler: asyncio task
   started in the app lifespan; when `scheduler_enabled`, a `scheduled` run starts every `scan_interval_minutes`
   measured from the previous run's start; first run 60 s after startup. No scheduled run (and `next_run_at` null) until
   first-run setup is done and at least one enabled instance and one enabled client exist. Settings changes take effect
   immediately (`next_run_at` recomputed; null when `scheduler_enabled` is false or the process runs with
   `ARRJANITOR_SCHEDULER=false`). `POST /runs` = "scan now" (`manual`). Approvals start an `apply` run: the same
   pipeline in the mode that is set, so in automatic mode it also acts on what needs no approval.

### 7.1 Recheck and daily full scan (2.1, owner request)
Two schedules, each with its own switch and a visible next run.

**S1 Recheck** (`recheck_enabled`, `recheck_interval_minutes`, default 180; trigger `recheck`): a look at what is
already identified, between two full scans. It reads the download clients only (one listing each, plus tracker states
where a client needs extra requests for them, within the same budget). Sonarr, Radarr and Plex are **not** asked.
- *Updated:* state, ratio, seeding time, seeders and tracker messages of known torrents; streaks, tracker health and
  holds (5.7); torrents that left (6.4c, `gone`); open candidates of both kinds: numbers, dates, whether they are ready;
  the record of 5.10 A2; then the Prowlarr checks that are due (5.9 P3), with the daily limit and the 24 h between two
  checks unchanged.
- *Never:* removes, pauses or labels anything, in any mode; carries out an approval; creates a candidate; finds a new
  replaced torrent; looks at torrents added since the last full scan. An approval ends only on grounds that were looked
  at: the tracker, the client's list, the seeders, the settings.
- *Decisions* use what the last full scan read from the arrs and Plex, kept in memory (the history is there anyway). It
  is used for at most 48 h and only while the sources and their settings are the same. After a restart, until the first
  full scan, a recheck only observes: torrent numbers, streaks, tracker health, holds, the record; candidates keep their
  state.
- A client that cannot be read, or whose list is not trusted (4.6), makes the recheck `partial`: nothing is concluded.

**S2 Unregistered torrents.** A recheck is a scan in the sense of 5.7 U4: it counts for the required scans, **and it may
be the first one** that sees a torrent as unregistered, so the 48 h start earlier. But **only a full scan makes an
unregistered torrent ready** (`AWAITS_FULL_SCAN` until then). Simulated with the 270 outages of 5.7 (living torrents
offered):

| Observed | Ready when | Outages | Torrents |
|---|---|---|---|
| every 10 to 12 h | at once | 17 | 28 to 29 |
| every hour (default of 2.0) or every 3 h | at once | 21 | 35 |
| every 3 h | at the daily full scan (mean over eight times of the day) | 17.0 | 28 |

Looking more often finds the end of the 48 h sooner, and outages that last little more than two days then get through;
waiting for the full scan takes that back. 54 h instead of 48 would do the same.

**S3 Daily full scan** (`full_scan_daily`): one full scan a day at `daily_check_time`, joined with the daily check of
6.7: the run finds, decides, and removes what is approved in advance and what automatic mode may remove. It has the
trigger `daily_check` and all rules of 6.7 V3: missed runs run once after the start, three attempts 30 min apart when a
source fails, daylight saving time, a new time counts from now on. With `daily_check_enabled` off it runs as well, but
leaves approvals in advance alone. `scheduler_enabled` off: no scheduled full scan of any kind; the daily check of 6.7
then runs as before, only if something is approved. If no full scan has ever finished, the first one starts 60 s after
setup is complete, not at night. With `full_scan_daily` off, full scans run every `scan_interval_minutes` as before.
"Scan now" is always a full scan. A longer time between full scans has one price, and the settings say so: a torrent
that was replaced is found later.

**S4 Together.** One run at a time. A schedule that comes due during another run starts right after it. A recheck is due
`recheck_interval_minutes` after the start of the last run that looked at everything it looks at (any but `force`), at
the earliest 60 s after the start of the app; missed ones are not made up for. Rechecks do not postpone full scans.
Approving something that is ready still acts at once, with an `apply` run that reads everything.

**S5 Upgrade.** Existing installations keep what they have: `full_scan_daily` and `recheck_enabled` are off until the
owner turns them on. New installations start with both on. `services.bootstrap` sets this when it creates the settings;
the defaults for a missing setting are off.

## 8. REST API (`/api/v1`)

Machine-readable contract: `docs/api/openapi.json` (regenerated by `backend/scripts/export_openapi.py`; served live
at `/api/v1/openapi.json`, Swagger UI at `/api/v1/docs`). Pydantic models: `backend/src/arrjanitor/api/schemas.py`.
Status: **every endpoint below is implemented** (no 501 remains). `not_implemented` stays in `ErrorCode` but
is unused.

**API stability (from 2.0.0-rc.1).** `/api/v1` and `docs/api/openapi.json` are the public contract for the UI
and for scripts using the API key.
- Within v1, changes are additive only: new endpoints, new optional request fields, new response fields, new
  enum values in responses (clients must ignore unknown fields and tolerate unknown enum values, e.g. a new
  `ReasonCode`). Nothing is removed, renamed, retyped or made required; defaults and units (bytes, UTC, hours)
  keep their meaning; `ErrorCode` values and their HTTP statuses stay.
- A breaking change goes to a new prefix (`/api/v2`), with v1 kept for at least one minor release and the
  change listed in `CHANGELOG.md`. Security fixes are the only exception (e.g. refusing an input that was
  unsafe), and they are called out in the changelog.
- Release candidates may still change the contract before 2.0.0; any change is listed in `CHANGELOG.md`.
- Not public: the Python contracts in `contracts/` (team interfaces), the database schema, the mock servers,
  and `/api/v1/docs` page layout. CI checks the export with `export_openapi.py --check`, so a contract change
  cannot land without the reviewed `openapi.json` diff.

### 8.1 Conventions
- JSON only, snake_case. IDs are integers. Datetimes ISO-8601 UTC. Sizes in bytes.
- Lists that can grow (runs, torrents, candidates, audit) are paged: `?page=1&page_size=50` (max 500) ->
  `{"items": [...], "total": n, "page": 1, "page_size": 50}`. Small lists (instances, clients, rules,
  exclusions) are plain arrays.
- Create = `POST` (201, returns the object). Update = `PATCH` with partial body (omitted = unchanged;
  for nullable numeric rule fields, explicit `null` clears). Delete = `DELETE` (204).
- Errors: always `{"error": {"code": <ErrorCode>, "message": str, "details": null | object | list}}`.
  Codes and statuses: `validation_error` 422 (details: `[{loc, msg, type}]`, never echoes input values),
  `secret_required` 422 (URL origin changed without re-entering the secret, details `[{loc: ["body", field]}]`),
  `unauthorized` 401, `setup_required` 401, `csrf_failed` 403, `forbidden` 403, `not_found` 404,
  `conflict` 409, `rate_limited` 429, `not_implemented` 501, `internal_error` 500.

### 8.2 Authentication
- Locked-out owner (2.0.0-rc.1): `arrjanitor reset-password [--username NAME] [--password-stdin]` inside the
  container, as the app user (`docker exec -it -u <PUID>:<PGID> <container> arrjanitor reset-password`). Prompts
  twice (or reads one line from stdin), same 8-256 length rule, sets the hash, deletes **all** sessions, audits
  `event=auth, actor=cli` (no password in the entry). Refuses: no database or no admin yet (use the setup token),
  a database not at head, root on a database owned by another uid (root-owned WAL/SHM files would lock the app
  out). Works while the server runs (WAL). The in-memory login lockout is not cleared; it expires within 5 min.
  Code `services/password_reset.py`, tests `tests/api/test_password_reset.py`.
- First run: `GET /auth/state` -> `setup_required: true`. `POST /auth/setup {setup_token, username, password>=8}`
  creates the admin (409 afterwards) and logs in. Until then every protected endpoint returns 401 `setup_required`.
- Setup token (security F1): while no admin exists, every start logs one WARNING line
  `Setup token: <token> (...)` (exempt from log redaction) and keeps the token in `<config>/setup-token` (0600);
  a restart reuses the file, so an earlier log line stays valid. A wrong or missing token gives 401
  `setup_token_invalid` (422 when the field is absent) and counts towards the per-IP failure limit below. After
  setup the file is deleted and the token is void. Operators read it from `docker logs` or the file.
- Session: `POST /auth/login` sets cookie `arrjanitor_session` (HttpOnly, SameSite=Lax, Path=/,
  `Secure` when `ARRJANITOR_SECURE_COOKIES=true`), lifetime `session_ttl_hours` (default 720). Response and
  `GET /auth/state` include `csrf_token`; cookie-authenticated `POST/PUT/PATCH/DELETE` must send header
  `X-CSRF-Token: <csrf_token>` or get 403 `csrf_failed`. The SPA keeps it in memory and refetches
  `/auth/state` on load.
- API key: header `X-Api-Key: <key>` (no CSRF needed; query-string keys are not accepted). The key is
  generated at first start; it is visible only in the response of `POST /settings/api-key/regenerate`.
  (UI: Settings shows masked key + "Regenerate" which displays the new key once.)
- Failed logins and wrong setup tokens: 10 per client IP per 5 min -> 429. Password change ends all other sessions.
  Behind a reverse proxy every client has the proxy's IP (`proxy_headers` stays off so `X-Forwarded-For` cannot be
  forged), so the limit is effectively global there; accepted, documented for users together with
  `ARRJANITOR_SECURE_COOKIES=true` for HTTPS proxies. No global cap: it would let anyone lock the owner out.
- Rejected `X-Api-Key` values (security F6) are not rate limited (128-bit key) but logged: one WARNING
  `rejected invalid X-Api-Key from <ip>` at most per minute, with a count of the ones suppressed since; never any
  key material.
- Public (no auth): `GET /health`, `GET /auth/state`, `POST /auth/setup`, `POST /auth/login`, OpenAPI + docs.

### 8.3 Endpoints
| Method + path | Body | Response | Notes |
|---|---|---|---|
| GET `/health` | | `HealthOut` | Docker HEALTHCHECK target |
| GET `/system/status` | | `SystemStatusOut` | |
| GET `/auth/state` | | `AuthStateOut` | |
| POST `/auth/setup` | `SetupIn` | 201 `SessionOut` | 409 when done |
| POST `/auth/login` | `LoginIn` | `SessionOut` | 401, 429 |
| POST `/auth/logout` | | 204 | |
| PUT `/auth/password` | `PasswordChangeIn` | 204 | session auth only (403 with API key) |
| GET / PATCH `/settings` | `SettingsPatch` | `SettingsOut` | `api_key` always masked |
| POST `/settings/api-key/regenerate` | | `ApiKeyOut` | only place a secret is returned |
| GET / POST `/instances` | `InstanceIn` | `InstanceOut[]` / 201 `InstanceOut` | 409 duplicate name |
| GET / PATCH / DELETE `/instances/{id}` | `InstancePatch` | `InstanceOut` / 204 | |
| POST `/instances/test` | `InstanceTestIn` | `TestResultOut` | unsaved form; `api_key == MASK` + `id` uses stored key |
| POST `/instances/{id}/test` | | `TestResultOut` | always 200; `ok` tells the result |
| `/download-clients...` | `ClientIn` / `ClientPatch` / `ClientTestIn` | `ClientOut` ... | same shape as instances; `password` MASK or null |
| `/media-servers...` | `MediaServerIn` / `MediaServerPatch` / `MediaServerTestIn` | `MediaServerOut` ... | same shape and secret rules as instances; `token` MASK; `path_mappings` list replaces the stored list on PATCH |
| GET / PUT / DELETE `/prowlarr` | `ProwlarrIn` | `ProwlarrOut` or null / 204 | 2.1, 5.9; `api_key` MASK as for instances |
| POST `/prowlarr/test` | `ProwlarrIn` | `TestResultOut` | 2.1 |
| GET `/prowlarr/indexers` | | `IndexerOut[]` | 2.1; asks Prowlarr; 409 when not set up or not answering |
| GET `/prowlarr/pairs`, PUT `/prowlarr/pairs/{tracker_host}` | `PairIn` | `PairOut[]` / `PairOut` | 2.1, 5.9 P2 |
| POST `/prowlarr/pairs/{tracker_host}/test` | `PairIn` | `PairTestOut` | 2.1; one search, 409 when the daily limit is used up |
| GET / PATCH `/logging`, POST `/logging/test` | `LoggingPatch` | `LoggingOut` / `LogTestOut` | 2.1, 11.1 |
| GET / POST `/rules` | `RuleIn` | `RuleOut[]` / 201 | list in evaluation order, default last |
| GET / PATCH / DELETE `/rules/{id}` | `RulePatch` | `RuleOut` / 204 | default rule: cannot delete, disable, or get patterns (409) |
| GET / POST `/exclusions`, DELETE `/exclusions/{id}` | `ExclusionIn` | `ExclusionOut[]` / 201 / 204 | 409 duplicate |
| GET `/runs?page&page_size&status` | | `Page[RunOut]` | newest first |
| POST `/runs` | `RunIn {dry_run}` | 202 `RunOut` | scan now; 409 if running |
| GET `/runs/{id}` | | `RunOut` | poll until status != running |
| GET `/torrents?page&page_size&client_id&superseded&arr_only&q&hash&reason` | | `Page[TorrentOut]` | latest snapshot; `hash` exact, any case; `reason` = headline reason code (e.g. `still_in_media_server`) |
| POST `/download-clients/{id}/accept-list` | `ClientAcceptListIn {listed}` | `ClientOut` | rc.5, 4.6 L3; 409 when not held, not acceptable, or the count changed |
| GET `/unregistered/messages` | | `TrackerMessageOut[]` | rc.5, 5.7 U3; unknown errors first |
| GET / POST `/unregistered/marks`, DELETE `/unregistered/marks/{id}` | `MessageMarkIn` | `MessageMarkOut[]` / 201 / 204 | rc.5; 409 for `removed` on a tracker problem |
| GET `/unregistered/trackers` | | `TrackerHealthOut[]` | rc.5, 5.7 U5b; held ones first |
| POST `/unregistered/holds/release` | `TrackerHoldReleaseIn` | `TrackerHoldReleaseOut` | rc.5, 5.7 U5; 404 when not held, 409 for kind `unhealthy` |
| GET `/candidates?page&page_size&status(repeatable)&client_id&rule_id&tracker_host&q&sort&order&cross_seed&kind&advance&rare&would_remove` | | `Page[CandidateOut]` | `sort` = `superseded_at` (default) \| `eligible_at` \| `size_bytes` \| `reclaimable_bytes` \| `name` (case-insensitive), `order` = `asc` (default) \| `desc`; nulls last, ties by id. `q`: substring of the torrent name or of any media title, or a hash prefix (>= 6 hex chars). `tracker_host` exact, case-insensitive, trailing dot ignored |
| GET `/candidates/{id}` | | `CandidateOut` | |
| POST `/candidates/{id}/approve\|skip\|exclude\|reset` | | `CandidateActionOut` | 409 if verb not allowed from current status (6.6) or approve outside manual mode (with `requires_approval`: outside manual and automatic). approve: optional `CandidateApproveIn {delete_data}`, only for that kind |
| POST `/candidates/{id}/cancel` | | `CandidateActionOut` | rc.6, 6.7 V5 |
| POST `/candidates/force/preview` | `ForcePreviewIn {items}` | `ForcePreviewOut` | rc.6, 6.8 W4; changes nothing |
| POST `/candidates/force` | `ForceIn {token}` | 202 `ForceOut` | rc.6, 6.8 W6; 409 for a token that is unknown, used or expired, in report mode, or if the situation is worse (`details.preview`) |
| GET `/candidates/force/{id}` | | `ForceOut` | rc.6; poll until `done`, `refused` or `failed` |
| POST `/candidates/bulk` | `CandidateBulkIn {ids, verb}` | `CandidateBulkOut` | per-id errors, one apply run |
| GET `/audit?page&page_size&event(repeatable)&run_id&hash&since&until&include_dry_run` | | `Page[AuditOut]` | newest first |
| GET `/dashboard` | | `DashboardOut` | reclaimable/ready/freed bytes, counts per status, last/next run, 10 recent actions, source health |

### 8.4 Service URLs (SSRF / secret exfiltration)
- Instance/client URLs are normalized (lowercase host, no trailing slash) and must be `http(s)://host[:port][/base]`:
  no credentials, query or fragment. Private and loopback addresses are allowed (that is the use case);
  link-local (incl. 169.254.169.254), multicast, unspecified, broadcast, `fd00:ec2::254` and metadata host
  names are refused. Literal IPs are checked on save; names are resolved and checked at use time (tests and
  every run). DNS-rebinding between check and connect is not prevented (accepted risk; admin-only feature).
- Changing a URL's scheme/host/port on PATCH requires the secret in the same request (`secret_required`),
  and `POST .../test` with a masked secret only works against the stored origin. A stolen session therefore
  cannot point a stored API key or password at another host.
- Connection tests return only `ok`, a sanitized message and a version, never response bodies.
- Integrations must not follow redirects (`follow_redirects=False`) so a service cannot bounce requests carrying
  the API key to another host (a known limitation, see section 13).
- Logs pass through a redaction filter (`logging_setup.py`: `apikey=`, `password`, credentials in URLs, long
  tokens in announce paths).

### 8.5 Secret masking
- Responses: secret fields (`api_key`, `password`, settings `api_key`) are `"********"` when set, `null` when unset.
- Requests: on PATCH, a secret equal to `"********"` or omitted means unchanged; `""` clears a nullable secret.
- Never log request bodies; validation errors drop `input`; audit `config_changed` lists field names only.
- Integrations must not include URLs with credentials, tracker URLs, cookies or keys in exception messages.

### 8.6 Host header (DNS rebinding, security F2)
- Every HTTP/WebSocket request must carry a `Host` that is an IP literal (v4 or v6, any port), `localhost`, or a name
  listed in `ARRJANITOR_ALLOWED_HOSTS` (comma separated; `*.example.org` matches subdomains only; trailing dots and case
  ignored). Otherwise 400 `invalid_host` before routing (JSON; a small static, script-free HTML page when the request
  `Accept`s `text/html`); the first rejection per host name is logged with a hint. `ARRJANITOR_ALLOWED_HOSTS=*` turns
  the check off and logs a startup warning.
- Users who open the UI by name (`http://tower.local:8484`, a reverse proxy host) must list that name.

### 8.7 Browser security headers (security F5)
- All responses: `Content-Security-Policy: default-src 'self'; img-src 'self' data:; frame-ancestors 'none';
  base-uri 'none'; object-src 'none'; form-action 'self'`, `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`;
  no `server` header (`uvicorn.run(server_header=False)`). The SPA must not need inline scripts/styles
  (`<style>` elements, `style="..."` in HTML, `eval`); React `style={{...}}` props are fine.
- The same CSP applies to `/api/v1/docs`, which is a self-hosted, script-free endpoint reference rendered from the
  OpenAPI schema (plus `/api/v1/docs/style.css`); no third-party assets, no `'unsafe-inline'` (security N2). The
  machine-readable schema stays at `/api/v1/openapi.json` for external viewers.

### 8.8 File permissions (security F4)
- The process umask is 077 (set before the log file opens and again at app start), so the DB, `-wal`/`-shm`,
  `backups/*`, `logs/*` and `setup-token` are created 0600 and `logs/`, `backups/` 0700 whatever the container
  `UMASK`. At start, existing files with those names are chmod-ed to 0600 (best effort; failures ignored). The
  config dir's own mode and unrelated files in it are left alone.

### 8.9 Summary sentence and notes (rc.5)
`CandidateOut.summary` is one plain English sentence with the real values, built only in `services/summary.py` from the
structured fields of the candidate; the UI shows it as is and builds none of its own. It names what happened (replaced
when and by which release; or what the tracker said, which tracker, since when), then what follows (what it waits for
and until when, that it waits for approval, what was done), in that order. Unknown values are left out, never guessed.
Examples:
- "Replaced on 3 Dec 2026 by Harbor.City.S01E03.2160p; waits for 9 more days of seeding for tracker.example.org."
- "tracker.example.net says 'Unregistered torrent' since 1 Dec 2026 (12 scans); waits for your approval, data is kept."

`CandidateOut.notes` are display only and never change a decision. `seeding_clock_reset`: the client's seeding time
looks restarted. Set when a seeding time is known and either the client's `added_at` or `completed_at` is more than 24 h
later than the first import from this torrent (it was added again), or the torrent is seeding and the client counts less
than half of the time since the earlier of `completed_at` and that import, with at least 7 days missing. The text gives
both values and says that a paused torrent or a client that was off looks the same.

## 9. Mock-server contract (Integrations)

Package `arrjanitor_mocks` (`backend/mocks/`), FastAPI apps on `127.0.0.1` only, never shipped.

Python API (used by the integration and e2e tests):
```python
from arrjanitor_mocks import MockWorld, start_mocks   # names fixed
world = MockWorld.from_file("scenarios/d2_season_pack.json")   # or build in code (builder below)
with start_mocks(world, kinds=("sonarr", "radarr", "deluge")) as mocks:   # ephemeral ports
    mocks.url("sonarr")            # "http://127.0.0.1:<port>"
    mocks.credentials("deluge")    # {"password": "mock-deluge"}
    mocks.calls("deluge")          # list of {"method": ..., "params": ...} mutating calls received
    mocks.set_world(world2)        # replace state (all mocks)
```
CLI for manual UI work and e2e: `python -m arrjanitor_mocks --scenario FILE|NAME [--ports default] [--host ADDR]`
(`--host` other than 127.0.0.1 prints a warning; never expose mocks beyond a test network); default ports
sonarr 18989, radarr 17878, deluge 18112, qbittorrent 18080, transmission 19091; prints URLs + credentials.

Each mock also exposes an unauthenticated control API: `GET/PUT /__mock__/world`, `GET /__mock__/calls`,
`POST /__mock__/reset`, `PUT /__mock__/faults {"mode": null|"auth"|"http500"|"timeout"|"bad_json", "paths": [..]}`.

World (one JSON document for all five so hashes line up). Integrations defines the exact schema in
`arrjanitor_mocks/world.py` (pydantic) and a builder with at least: `add_series`, `add_episode`, `add_movie`,
`grab`, `import_`, `rename`, `delete_file`, `fail_download`, `queue`, `add_torrent(client, ...)`,
`add_cross_seed`. Fixed credentials: Sonarr key `mock-sonarr-key`, Radarr `mock-radarr-key`, Deluge password
`mock-deluge`, qBittorrent `admin`/`mock-qbit`, Transmission `mock`/`mock-transmission`.
Canonical scenario files `arrjanitor_mocks/scenarios/` for cases D1, D2, D4, D12, D17, D18,
`d28_inplace_upgrade_plex_rescanned`, `d29_inplace_upgrade_plex_stale`, `d33_inplace_pack_one_not_rescanned`
(R12: torrent A and later B imported to the SAME library path, `*FileDeleted` reason Upgrade one second before B's
import, current file = B's file id, path and size; Plex lists the path with B's size (D28) or A's (D29); D33 a
4-episode pack replaced in place, Plex rescanned 3 of 4; path mappings `/data/movies -> /media/movies`,
`/data/tv -> /media/tv`), and `demo_small.json` (small mixed library, every status). D30-D32 are engine-level only.
Built-in worlds (`arrjanitor_mocks/worlds.py`, generated deterministically on start, no file): `--scenario demo`
(a realistic library for acceptance walks) and `--scenario scale` (about 3,700 torrents, 250 series, 49k history
records) for performance checks.

Endpoints each mock must emulate (status codes, auth failures, paging, field names as the real API):
| Mock | Endpoints |
|---|---|
| Sonarr v3 | `X-Api-Key` (401 otherwise). `GET /api/v3/system/status`, `GET /api/v3/history` (page, pageSize, sortKey=date, sortDirection, eventType repeatable, downloadId; response `{page,pageSize,sortKey,sortDirection,totalRecords,records}`), `GET /api/v3/series`, `GET /api/v3/episode?seriesId=`, `GET /api/v3/episodefile?seriesId=`, `GET /api/v3/queue` (paged) |
| Radarr v3 | same auth; `system/status`, `history` (records with `movieId`), `GET /api/v3/movie` (`hasFile`, embedded `movieFile`), `GET /api/v3/queue` |
| Deluge 2.x | `POST /json` JSON-RPC with `_session_id` cookie: `auth.login`, `auth.check_session`, `web.connected`, `web.get_hosts`, `web.connect`, `daemon.get_version`, `core.get_torrents_status(filter, keys)`, `core.remove_torrent(hash, remove_data)`, `core.pause_torrent([hash])`, `core.get_enabled_plugins`, `label.get_labels`, `label.add`, `label.set_torrent` |
| qBittorrent v2 | `POST /api/v2/auth/login` (form; `SID` cookie; "Ok."/"Fails."), `GET /api/v2/app/version`, `/app/webapiVersion`, `GET /api/v2/torrents/info`, `/torrents/trackers?hash=`, `/torrents/files?hash=`, `POST /torrents/delete` (hashes, deleteFiles), `/torrents/stop` and `/torrents/pause`, `/torrents/addTags` |
| Plex | `X-Plex-Token` header (401 otherwise; a `?X-Plex-Token=` query must be rejected by the mock so a client that sends it fails tests), `Accept: application/json`. `GET /identity`, `GET /library/sections` (Directory: key, type movie/show/artist, title, Location[].path, refreshing), `GET /library/sections/{key}/all?type=1\|4` paged with `X-Plex-Container-Start`/`X-Plex-Container-Size` (headers or same-named query params) -> `MediaContainer{offset,size,totalSize,Metadata[]}`, Metadata with `ratingKey`, `type`, `title`, `year`, `grandparentTitle`, `parentIndex`, `index`, `Media[].Part[]{file,size}`. Fault modes as the others; a fault on one page must fail the whole listing. World gains `plex: [{name, token, sections: [...]}]` and builder helpers `plex_add_movie`, `plex_add_episode`, `plex_remove`. Default port 32401 |
| Transmission | `POST /transmission/rpc`, basic auth, 409 + `X-Transmission-Session-Id` handshake; `session-get`, `torrent-get` (fields incl. hashString, name, downloadDir, totalSize, status, percentDone, leftUntilDone, doneDate, addedDate, secondsSeeding, uploadRatio, uploadedEver, trackers, labels, files), `torrent-remove` (delete-local-data), `torrent-stop`, `torrent-set` (labels) |

Mocks must record mutating calls and apply them to the world (removed torrents disappear).

## 10. Testing

- `cd backend && uv run pytest -q` runs everything; e2e tests are marked `@pytest.mark.e2e` (select them with
  `-m e2e`).
- Engine: unit tests per case D1-D16 and every safety rule/plan/execute branch using contract dataclasses and
  `FakeDownloadClient` only. **Every deletion path is tested in dry-run and real mode** (hard rule for contributions).
- Integrations: each adapter against its mock, including auth failure, session expiry/re-login, paging,
  timeouts, `TorrentNotFoundError`, and that no secret appears in raised messages.
- rc.5 regressions that must stay: a cross-seed missing from the list (6.4c), a cross-seed added during the scan (7,
  "Before acting"), empty / dropped / growing list (4.6), a removal the client ignores, alone and inside a data group
  (7 step 6), a reappeared torrent with an old approval (6.6), a whole tracker turning unregistered (5.7 U5), every
  wording of 5.7 U2 with invented hosts, and an upgrade from rc.4 that makes nothing newly eligible.
- rc.6: decisions identical to rc.5 while nothing is approved in advance or forced (frozen engine copy); every
  withdrawal cause of 6.7 V4 and every case that only moves the date; the daily check across both DST changes, after
  days off, with the limit reached and with a failed source; every blocker of 6.8 W2 and every "worse" of W6; report
  mode never acts.
- 2.1: decisions identical to 2.0.0-rc.6 with the new settings off, and with Prowlarr configured but not answering
  (frozen engine copy). Every line of 5.9 P4 with and without hashes; the limit, the 120 s and the due times; "found"
  holds, withdraws and can be forced. **Simulation** (permanent, as the outage simulation of U5b): the 270 outages
  combined with a truthful site, a site that is down, empty answers with status 200, cut-off answers, results with and
  without hashes, a stale index, **and false `ABSENT` for healthy torrents at 1 in 24 and at 1 in 12 (the generic title
  may count as one, too), both independent per check and sticky per torrent** (the same odd title is missed every time,
  so the second check does not help). Measured: living torrents that would be removed, with and without Prowlarr, and
  the delay for torrents really removed. Expected: never more than without Prowlarr; with a truthful site only those
  with a sticky false `ABSENT`. The result goes into this document before `on` is built. Rare: every rule of 6.9,
  unknown counts, a count that changes between scan and removal. Logging: every event uses known fields only, no private
  field or value without `include_names`, no secret ever, and a dead, slow or full target during a removal.
- Schedules (7.1): a recheck asks no arr and no Plex and changes nothing in a client, in every mode, with approved,
  advance- approved and ready candidates; every row of S1; the restart; both schedules together over days with DST,
  missed runs and a failed source; the upgrade keeps the old interval.
- API: tests per endpoint (auth, CSRF, masking, validation, status codes), runner tests with fakes.
- e2e: start mocks + backend (TestClient or uvicorn on 127.0.0.1), configure through the public API only,
  `POST /runs`, assert `/candidates`, approve, check mock `calls`.
- No test may open a socket to anything but `127.0.0.1`.

## 11. Runtime configuration

- Port **8484** (not used by Sonarr 8989, Radarr 7878, Lidarr 8686, Readarr 8787, Prowlarr 9696, Bazarr 6767,
  Overseerr/Jellyseerr 5055, Ombi 3579, Tautulli 8181, qBittorrent 8080, Deluge 8112, Transmission 9091,
  SABnzbd 8080/9090, NZBGet 6789).
- Environment variables: `ARRJANITOR_CONFIG_DIR` (default `/config`), `ARRJANITOR_HOST` (`0.0.0.0`), `ARRJANITOR_PORT`
  (`8484`), `ARRJANITOR_LOG_LEVEL` (`info`), `ARRJANITOR_STATIC_DIR` (default `<package>/web/static`),
  `ARRJANITOR_LOG_FORMAT` (`text` or `json`, 2.1, 11.1), `ARRJANITOR_SECURE_COOKIES` (`false`), `ARRJANITOR_SCHEDULER`
  (`true`; `false` turns the background scheduler off, used by tests), `ARRJANITOR_ALLOWED_HOSTS` (empty: IP literals +
  `localhost`; 8.6). Container entrypoint: `PUID` (99), `PGID` (100), `UMASK` (022), `TZ` (log timestamps and, from
  rc.6, the time of the daily check; 6.7 V3).
- `/config` layout: `arrjanitor.db` (+ `-wal`, `-shm`), `backups/` (pre-migration copies), `logs/arrjanitor.log`
  (rotating 5 x 5 MB, M1), `setup-token` (only until first-run setup), `arrjanitor.db.lock` (server lock),
  `arrjanitor.db.migrating` (only while a migration runs or after one stopped), `arrjanitor.db.stale-marker-<UTC>`
  (a marker that needed no restore, for the log), `arrjanitor.db.failed-<UTC>` (the database as an interrupted
  migration left it, kept by recovery or `restore-backup`). All owner-only (8.8).
- Build: `[build-system]` pins `hatchling==1.33.0`; `[tool.uv] build-constraint-dependencies` pins it and its
  dependencies (recorded in `uv.lock`), so `uv sync --frozen` image builds are reproducible (security F9).
- Image: multi-stage; `node:26` builds `frontend/dist` -> copied to `arrjanitor/web/static`; runtime
  `python:3.13-slim` with the venv from `uv sync --frozen --no-dev`; entrypoint fixes `/config` ownership,
  applies UMASK, drops to PUID:PGID, runs `arrjanitor`; `HEALTHCHECK` curls/pythons `/api/v1/health`;
  `EXPOSE 8484`; `VOLUME /config`.

### 11.1 Log events (2.1)
Two records, two purposes. The **Activity log** (`audit_log`) is what happened, kept in the database, complete. **Log
events** are for tools outside: one JSON object or line per event, best effort. Every Activity entry also gives a log
event with the same name where one exists (`contracts/events.py`), plus events that are too many for Activity (sources
read, Prowlarr checks).

- **Names and fields** are fixed in `contracts/events.py` (`EventName`, `PUBLIC_FIELDS`, `PRIVATE_FIELDS`) and stay
  stable within 2.x. Correlation: `run_id`, `candidate_id`, and `activity_id` = `audit_log.id`. Every record also
  carries `app: "arrjanitor"` and `app_version`.
- **Local text.** Every Activity entry is also a line of the local log.
- **Levels.** error: a removal failed, a run failed, a damaged database. warning: a source could not be read, a list was
  not trusted, a tracker hold, an approval withdrawn, Prowlarr failed. info: runs, removals, decisions of the owner,
  settings, logins (failed: warning). debug: sources read, single checks, unchanged results.
- **After the commit.** Events of a transaction are handed over when it is committed and dropped when it is rolled back,
  so that the log never tells of something that did not happen.
- **Never logged,** neither here nor in text lines: API keys, passwords, tokens, cookies, the setup token (except its
  one local line, which is marked and must not reach a remote sink), passkeys, announce URLs or any URL path or query,
  the owner's IP address. Tracker messages pass `sanitize_tracker_message`.
- **Names.** `PRIVATE_FIELDS` (torrent names, hashes, titles, free text) are always in the local log. A remote target
  gets them only with `include_names` (default off). `message` is built from public fields only, so it is safe either
  way; the sentence of the Activity entry, which holds names, is the private field `detail`. An ordinary log line of
  level warning or above is sent as event `log`: without names only its logger, level and kind of error.
- **Local.** stdout and `/config/logs/arrjanitor.log` as before. `ARRJANITOR_LOG_FORMAT` = `text` (default) or `json`
  (one object per line, for log collectors that read the container's output); `ARRJANITOR_LOG_LEVEL` as before.
- **Remote** (`log_target`, page Settings > Logging): GELF over UDP or TCP, or syslog (RFC 5424) over UDP or TCP, TCP
  optionally with TLS. GELF: fields as additional fields with the prefix `aj_` (`_aj_run_id`), so that they never
  collide with names of the receiver; `short_message` = `message`, `full_message` = `detail` if sent, level as syslog
  number. Syslog: app name `arrjanitor`, the same fields as structured data, the message as text. Lists are sent as
  comma-separated text.
- **It cannot hurt a run.** `submit` puts the event into a bounded queue (10,000, the oldest is dropped) and returns.
  One thread sends, reconnects with growing pauses (1 s to 60 s) and counts what it dropped. A dead target is one local
  warning when it starts and one info line when it ends, never one per event, and `DashboardOut.log_error`. A server
  that comes and goes gives one warning and then at most one summary in ten minutes. An event that cannot be encoded is
  dropped and counted; it never blocks the ones behind it. Dropped events give the local event `log_dropped`, at most
  every ten minutes. At shutdown it gets 2 s.
- The address follows 8.4 (no metadata or link-local addresses). The test sends one `log_test` event and says for UDP
  that only the other side can tell whether it arrived.

## 12. Delivery status

All MVP scope is implemented for 2.0.0-rc.1: report-only scans end to end against mocks (M1); manual approval, real
actions and audit (M2); automatic mode, packaging and hardening (M3). Release readiness is tracked in
`docs/RELEASE_CHECKLIST.md`.

## 13. Later (not MVP; keep the design open)
Usenet clients; orphan/unlinked-file cleanup; cross-seed cleanup; hardlink-aware freed-space and an optional
filesystem `st_nlink` check before `remove_with_data` (needs path mappings + mounts); notifications;
multi-user roles; Lidarr/Readarr; incremental history sync via `/history/since`; URL base for
reverse proxies; encrypting secrets at rest; per-rule max-actions and max-bytes caps; Transmission 4.1
JSON-RPC 2.0 dialect; Deluge daemon (port 58846) direct RPC.

## 14. Design decisions

Decided 2026-12-27; each is the protective choice unless noted.

- **Q1** Sonarr 4 / Radarr 5+ history `data` keys were checked against sanitized real records (mapping in section 4);
  Radarr rename records are still unverified (known limitation).
- **Q2** A torrent with an import but no GRABBED event (added to the client by hand, then imported via the queue) is
  not arr-grabbed and never a candidate.
- **Q3** Grabbed but never imported torrents (failed or blocked import, replaced by another release) are kept
  (`NEVER_IMPORTED`). Possible later opt-in rule.
- **Q4** Default rule: 14 days or ratio 1.0 (`any`), 96 h grace, remove with data. Report mode is the default, so
  nothing is deleted until the user changes the mode; tune per tracker.
- **Q5** Disabled instances are ignored entirely (the user disables them on purpose). A torrent used only by a
  disabled instance can look superseded.
- **Q6** Migrations use Alembic, run at startup with a backup (policy in section 3).
- **Q7** A run with any source failure executes no actions at all (`partial`).
- **Q8** Cross-seed handling ("remove the torrent only" or "skip") is a global setting (`cross_seed_policy`, default
  remove torrent only), not per rule.
- **Q9** Plex keeps listing deleted files (unavailable, in the trash) until "Empty trash" runs. By 5.5 those still
  count as listed, so a torrent stays until Plex empties its trash (intended; the user docs explain it).
- **Q10** (rc.5) Unregistered torrents always need an individual approval in this release, because the only evidence is
  a free-text message from a server we do not control.
- **Q11** (rc.5) Upgrading makes nothing eligible that was not: the new setting is off, and the other changes only add
  reasons to wait. The one exception is intended: a `gone` torrent that is listed again gets a new evaluation, after a
  new grace period.
- **Q12** (rc.6) Advance approvals are carried out by the daily check only, and what exceeds the limit per run waits for
  the next day (6.7 V2, V3): predictable times and an unbroken brake over speed.
- **Q13** (rc.6, confirmed by the owner's side) A forced removal does not override an unhealthy tracker or a missing
  tracker (6.8 W2). In the first case the message that makes the torrent a candidate cannot be believed, in the second
  the owner cannot be told which rule he breaks.
- **Q14** (2.1, owner) A rare torrent asks for approval instead of being kept for ever, and an unknown number of seeders
  counts as rare. The number includes ourselves, as trackers count it.
- **Q15** (2.1, owner) Prowlarr can hold a removal back but never causes one alone, and its failure stops nothing: a
  second opinion that could block all work would be a new single point of failure for torrents it says nothing about.
- **Q16** (2.1, owner) The automatic path never deletes files and leaves the torrents whose files could go to the owner.
- **Q17** (2.1, owner) Log events are sent without torrent names unless the owner turns names on.
- **Q18** (2.1, owner) Known torrents are looked at every 3 hours, everything once a day. Only a full scan can remove,
  because only it knows what the arrs and Plex use at that moment.
- **Q19** (2.1.0-rc.2, owner) Nothing is believed because time went by, unless the owner switches that on. A hold on a
  small tracker can last for ever; the page says so and has the release button next to it.
