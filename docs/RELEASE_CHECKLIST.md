# Release checklist: 2.0.0-rc.3 (2.0.0-rc.2 and 2.0.0-rc.1 below)

## 2.0.0-rc.3 additions

| Item | Status | Notes |
|---|---|---|
| Version 2.0.0-rc.3 everywhere | done | `tests/api/test_version.py`. No migration (head stays 0009). |
| Transactional migrations | done | Migration engine only (`recovery.upgrade`, Alembic CLI in `env.py`); the serving engine is unchanged. `tests/api/test_migration_recovery.py`: failure between DDL statements, disk full (`max_page_count`), kill -9 in a child process, one commit per revision. |
| Interrupted-migration recovery | partial | Marker, automatic restore with one retry, rc.2 half-migrated databases, refusals with exit code 4, `restore-backup`: `tests/api/test_migration_recovery.py`, `tests/api/test_restore_backup_cli.py`. Open: an image hostile case that stops a migration in the middle every time (not by kill timing), from rc.1 and from an rc.2-shaped half-migrated `/config`, checking exit code 4 under `--restart unless-stopped` and `restore-backup` in a second container. |
| Upgrade paths unchanged | open | `docker/dev/upgrade-world-test.sh` and `upgrade-test.sh` from `rc1-6a5b552` / `2.0.0-rc.1` (0006 -> 0009) and from `2.0.0-rc.2` (0009, no migration) to the rc.3 image. |
| Free space guidance | done | Three times the database size (install guide, CHANGELOG). |

## 2.0.0-rc.2 additions

| Item | Status | Notes |
|---|---|---|
| Version 2.0.0-rc.2 everywhere | done | `tests/api/test_version.py` (package, `/health`, OpenAPI, `frontend/package.json`, Unraid Repository tag + Changes, CHANGELOG heading). |
| Database safety (SPEC 3) | partial | `tests/api/test_db_safety.py` passes. `docker/dev/upgrade-world-test.sh`: PASS 4x from `rc1-6a5b552` and 4x from `2.0.0-rc.1` (0006 -> 0009, results identical, `reset-password` while serving ok); `upgrade-test.sh` PASS from both. `docker/dev/upgrade-hostile-test.sh`: reset during migration, readers while serving, kill -9 x11, corrupt database, backups/ full ok; /config full during the migration FAIL: interrupted migration (D1c) is a known limit for rc.2 (CHANGELOG, install guide), fix after rc.2; the empty-backup part (D1b) is fixed. |
| Cross-seed e2e | partial | In the image: 117 passed, 18 xfailed (D2b, unknown sizes kept in the cache); D2b fixed since, the 18 cases must pass once the markers are removed. |
| Scale | done | Steady scans: rc.1 off 6.30 s, rc.2 off 6.07 s, rc.2 on 6.47 s (within +10 % / +24 %). Peak RSS rc.1 230 MiB, rc.2 off 270 MiB, on 280 MiB (+17 %, noted, no budget). |
| Migrations 0007-0009 | done | Upgrade test from the previous head with data (`tests/api/test_app.py`). |


Status 2026-12-27 at `5ee996c`: **done**, **partial** or **open**. Release candidate signed off (security review 3d,
image smoke test, in-image e2e). Section 3 is the source of the known-limitations lists in `CHANGELOG.md` and
`docs/user/faq.md`.

## 1. Code, API and data

| # | Item | Status | Notes |
|---|---|---|---|
| 1 | Version number | done | `2.0.0-rc.1` everywhere: package `2.0.0rc1` (PEP 440) in `pyproject.toml`, `uv.lock`, `arrjanitor.__version__`; `DISPLAY_VERSION = "2.0.0-rc.1"` in `/health`, `/system/status`, OpenAPI `info.version`, `frontend/package.json`, the image label and the Unraid template (`tests/api/test_version.py`). Decision: the version stays 2.0.0-rc.1 for the first publication; nothing was published before, so no rc.2. |
| 2 | CHANGELOG | done | `CHANGELOG.md`: what the app does, breaking change (complete rewrite of the 2020 script, kept in `legacy/`), behaviour notes, known limitations, known issues. |
| 3 | Licence | done | MIT, `LICENSE` at the root and `/app/LICENSE` in the image; `pyproject.toml` and `frontend/package.json` declare MIT. |
| 4 | Licence check of backend dependencies | done | Locked set (`uv.lock`, 31 packages). Runtime: MIT (fastapi, pydantic, pydantic-core, pydantic-settings, sqlalchemy, alembic, mako, annotated-types, annotated-doc, typing-inspection, h11, anyio), BSD-3-Clause (starlette, uvicorn, httpx, httpcore, idna, click, markupsafe, python-dotenv), PSF-2.0 (typing-extensions), Apache-2.0 OR BSD-2-Clause (packaging), MPL-2.0 (certifi, unmodified). Dev only: pytest, pluggy, iniconfig, ruff (MIT), pygments (BSD-2-Clause), opentelemetry-api (Apache-2.0). Nothing GPL/AGPL. |
| 5 | Licence check of frontend dependencies | done | Runtime: react, react-dom (MIT). The other packages in `package-lock.json` are build/dev only (MIT, Apache-2.0, MPL-2.0 lightningcss binaries, BSD, ISC); the bundle ships only MIT code. |
| 6 | Database migration policy | done | SPEC 3: forward-only Alembic at startup with a backup, shipped revisions never edited, no downgrades (rollback = restore the backup + older image, `docs/user/install.md`), no user data dropped within a major version. Revisions 0001-0006; upgrade from an 0004 database (`docker/dev/upgrade-test.sh`) passes. |
| 7 | Default settings | done | `mode=report` (nothing is deleted until the user changes it), scheduler on, every 60 min, `max_actions_per_run=10`, `cross_seed_policy=remove_torrent_only`, `cross_seeds_use_hardlinks=false`, session TTL 720 h, file-list indexing 100 / 250 ms / 10 batches; default rule 14 days or ratio 1.0, 96 h grace. Setup token, Host allow-list, strict CSP, umask 077, masked secrets. |
| 8 | API stability statement | done | SPEC 8: `/api/v1` additive only, breaking changes go to `/api/v2`; release candidates may still change (listed in the CHANGELOG). |
| 9 | OpenAPI and generated frontend types in sync | done | `export_openapi.py --check` and `openapi-typescript` output match at `5ee996c`. |
| 10 | Offline password reset | done | `arrjanitor reset-password` (SPEC 8.2), unit tests and an in-container e2e/smoke check. |
| 11 | Possible linked copies and approval scope | done | SPEC 6.4 / 6.6; engine, API, UI setting with warning, badge, `approval_revoked`; unit, API and e2e tests; user docs. |

## 2. Image, packaging, CI, docs, security

| Item | Status | Notes |
|---|---|---|
| Image build + smoke test | done | `arrjanitor:2.0.0-rc.1` from a clean archive of `2e72507`, image `sha256:1caedb3fdf63...`, 249,467,390 bytes (59.2 MB content), labels 2.0.0-rc.1 + MIT, `/app/LICENSE`; smoke test PASS; e2e 53/53 inside the image; upgrade from the earlier rc.1 test image (0004 -> 0006 with backup) PASS x3. |
| Unraid template | done | Repository `ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.1` (pre-releases get no `latest`), `<Changes>` entry, template validator OK. TemplateURL and Icon point at the `master` branch, which is correct once `v2` is merged. **Post-merge check:** both URLs resolve on `master`. At 2.0.0: switch the tag to `:2.0.0`/`:latest`. |
| CI workflow | partial | actionlint clean. From a clean clone, every job's steps pass locally: backend sync, ruff check + format, OpenAPI check, pytest (777 passed); frontend lint, test (68 passed), build; packaging (shellcheck, hadolint, template); plain `docker build .` + smoke test. Not reproducible before the first push: arm64 build (base digests and every runtime wheel are arm64-capable), ghcr push, GitHub Actions cache, provenance/SBOM. |
| README and user docs | done | Install, first run, Plex, safety rules (linked copies, symlink risk, reclaimable upper bound, approval scope), FAQ ("Will this affect cross-seeding?", locked out), support matrix, CHANGELOG/LICENSE links, rollback. |
| Security review | done | `docs/security/threat-model.md` section 3d, final sign-off for `2e72507` / `sha256:1caedb3f...`. |
| Scale check | done | Scale world (3,698 torrents): first scan 17.3 s, steady 5.9-6.1 s, one in-place upgrade 7.6 s; peak RSS about 352 MiB; database 7.6 MB + 7.4 MB WAL; no false linked-copy matches. |
| Cosmetic: raw action value in the eligibility reason ("action: remove_with_data") | open, not blocking | Listed under "Known issues" in `CHANGELOG.md`; fix after the release candidate. |

## 3. Known limitations (for the release notes and FAQ)

1. **Transmission 4.1 JSON-RPC 2.0 only.** The adapter speaks the legacy RPC dialect, which 4.1 still accepts.
   A server that has legacy RPC disabled answers in JSON-RPC 2.0 and is reported as an unsupported client
   error; no actions run against it.
2. **Radarr renames unverified.** The rename mapping is verified against sanitized Sonarr `episodeFileRenamed`
   records only. Radarr `movieFileRenamed` is assumed to use the same keys (same HistoryService) but no real
   sample has been checked (SPEC 4, history mapping).
3. **qBittorrent file lists cost one request per torrent.** qBittorrent's API has no batched file call, so
   indexing is one HTTP request per hash (bounded by the batch size, pause and batch cap). First indexing of a
   large client takes several runs; deletes with data wait until file lists are complete (`FILE_LISTS_INCOMPLETE`).
4. **Plex is the only media-server check.** Jellyfin and Emby are not supported; without a media server the
   check is off and candidates are judged on the arr history only.
5. **Plex trash keeps torrents.** Deleted-but-not-emptied Plex items still count as listed (Q9, accepted).
6. **R12 residual risks (accepted, SPEC 5.5):** a same-size replacement with different content is treated as an
   upgrade; an untracked move followed by a replacement at a different path can be missed.
7. **Cross-client file-list rule.** With more than one download client, any client with incomplete file lists
   blocks delete-with-data actions for all clients (SPEC 6.4).
8. **Disabled arr instances are ignored** (Q5); a torrent used only by a disabled instance can look superseded.
9. **Manually added torrents** without a GRABBED event are never candidates (Q2); grabbed but never imported
   torrents are kept (Q3).
10. **Network:** service URL checks resolve at save time; DNS changes between the check and a later connection
    are not re-checked (accepted). The login rate limit is per client IP; behind a reverse proxy every client has
    the proxy's IP, so the limit is effectively global there (accepted, SPEC 8).
11. **No downgrade** of the database by the app (item 6); restore the pre-upgrade backup instead.
12. **Single user** (one admin account), no other user accounts.
13. **Link types are invisible.** Client APIs do not say whether a same-client cross-seed is a symlink, hardlink or
    copy. By default such data is kept (`possible_linked_copy`); the user can declare hardlinks/copies
    (`cross_seeds_use_hardlinks`), after which the data is deleted but space may not be freed ("up to").
14. **Reclaimable space is an upper bound** whenever the library file is a hardlink of the torrent data.
