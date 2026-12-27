# ArrJanitor v2: threat model and security review

Reviewer: project security review. First pass 2026-12-27 at `6e1527f`; **re-tested 2026-12-27 at `657092b`** after the fixes in
`79a058f`/`a2462b9` (backend), `f54d35c` (engine) and `9570dcc` (integrations). Current status per finding:
section 3a; round 4 in 3b; release-candidate sign-off in 3c; **final sign-off in 3d**. Sections 2-3 keep the original
text so the history stays readable.
Method: reading the code, plus black-box probes against a running backend on 127.0.0.1 and the container
image under rootless Docker. Every probe below can be re-run; commands are in the appendix.

## 1. What we protect, from whom

ArrJanitor is a LAN web app that holds **API keys for every Sonarr/Radarr instance and passwords for every
download client**, and can **delete torrents and their data**. Losing either is the main harm:

| Asset | Why it matters |
|---|---|
| *arr API keys, download-client passwords | full control of those apps (delete library, change paths, add indexers) |
| ArrJanitor admin session / API key | can switch to automatic mode, loosen rules, approve deletions |
| Torrent data on disk | deleting data a cross-seed or another client still seeds = hit-and-run on private trackers |
| Tracker announce URLs | contain passkeys (account credentials on private trackers) |
| Audit log | the owner's record of what was deleted and why |

Attackers considered:

1. **Another device on the LAN** (guest, compromised IoT box) that can reach port 8484.
2. **A malicious web page** opened by the owner in a browser on the LAN (CSRF, DNS rebinding, clickjacking).
3. **A compromised or malicious service** that ArrJanitor talks to (a fake "Sonarr" URL, a hostile redirect).
4. **Another container or user on the host** reading `/config`.
5. **Supply chain**: base images, Python and npm packages, CI actions.

Out of scope: an attacker who already has the admin password, root on the host, or the owner's browser.

## 2. Controls that are in place (verified)

| Area | Control | How verified |
|---|---|---|
| Auth | Every endpoint except health, auth/state, setup, login and OpenAPI needs a session or `X-Api-Key`; before setup they return 401 `setup_required` | e2e `test_first_run_auth_and_restart_keeps_state` |
| Auth | API key compared with `hmac.compare_digest`; query-string keys refused | same test (`?apikey=` -> 401) |
| Auth | Passwords: scrypt; failed logins limited to 10 per IP per 5 min; password change ends other sessions | code review (`auth/`) |
| CSRF | Cookie-authenticated writes need `X-CSRF-Token`; cookie `SameSite=Lax`, `HttpOnly` | e2e harness `Api.bootstrap()` asserts 403 without the header |
| CSRF | JSON bodies only: `text/plain` POSTs (what a cross-site `<form>` can send) to `/auth/setup` and `/auth/login` get 422 | probe 1 |
| CORS | No CORS middleware: cross-origin preflights fail (405), no `Access-Control-*` headers | probe 3 |
| SSRF | Instance/client URLs must be `http(s)://host[:port][/base]`, no credentials, query or fragment; link-local, metadata, unspecified and multicast targets refused on save and re-checked after DNS resolution at use time | probe 11: 169.254.169.254, `[::ffff:169.254.169.254]`, `2852039166`, `0xa9fea9fe`, `169.254.169.254.nip.io`, `metadata.google.internal`, `0.0.0.0`, `[fe80::1]`, `file://`, `user:pw@` all refused |
| SSRF | Adapters do not follow redirects (`follow_redirects=False` in `integrations/http.py`) | code review |
| Secrets | Masked (`********`) in every API response; changing a URL's host requires re-entering the secret (`secret_required`) | e2e `test_secrets_never_leave_the_backend` |
| Secrets | No *arr key, client password, ArrJanitor API key or tracker passkey appears in any API response (instances, clients, settings, torrents, candidates, audit, dashboard, runs) or in the backend log after a full scan + approval cycle | same e2e test (passkeys taken from the mock world) |
| Deletion safety | Report mode by default; dry runs and report mode make zero write calls; any source failure blocks all actions; per-run cap; cross-seed data kept | e2e `test_dry_run_never_writes_in_any_mode`, `test_d1_...`, `test_source_failure_blocks_all_actions`, `test_auto_mode_respects_cap`, `test_manual_approve_cross_seed_removes_torrent_only` |
| Static files | SPA handler resolves paths and refuses anything outside the static dir | probe 10 (`/../../etc/passwd`, `%2e%2e`) -> 404 |
| Container | App runs as PUID:PGID (default 99:100), PUID/PGID 0 refused, `no_new_privs`, empty effective and bounding capability sets; works with `--read-only`, `--cap-drop ALL` (+CHOWN/SETUID/SETGID/FOWNER for the entrypoint) or `--user` | `docker/smoke-test.sh`, section 4 of the QA report |
| Container | Test-only code not shipped: `.dockerignore` is an allow-list; image has no `arrjanitor_mocks`, pytest, ruff, uv, curl, compilers | `python -c "import arrjanitor_mocks"` in the image -> ModuleNotFoundError |
| Supply chain | Base images pinned by digest; `uv sync --frozen` and `npm ci` from lockfiles; CI actions pinned to commit SHAs; image pushed only on `v*` tags | `Dockerfile`, `.github/workflows/ci.yml` |

## 3. Findings

Severity: **High** = plausible path to data loss or credential theft on a normal home LAN; **Medium** = needs
an extra condition; **Low** = defence in depth. Each finding names the affected area. New security findings:
please report them privately to the maintainer (GitHub security advisory) rather than in a public issue.

## 3a. Status after re-test (round 2, 2026-12-27)

Every "fixed" line is backed by an automated check that now runs in CI (`backend/tests/e2e/test_security.py`,
`test_scenarios.py`, `test_media_server.py`, `docker/smoke-test.sh`) plus the manual probes in the appendix.

| # | Finding | Status | Evidence |
|---|---|---|---|
| F1 | First-run setup claimable | **fixed** (`79a058f`) | Token logged once (`Setup token: ...`) and in `<config>/setup-token` 0600; missing -> 422, wrong -> 401 `setup_token_invalid`, counted in the 10/5 min per-IP limit (12 guesses -> 429, then even the right token gets 429 until the window passes); file deleted after setup, reuse -> 409; restart keeps the same token. `test_setup_token_*`, smoke test (container log + file). |
| F2 | DNS rebinding / Host header | **fixed** (`79a058f`) | `Host: attacker.example` -> 400 `invalid_host` (API, SPA and setup); IP literals incl. `[::1]` and `localhost` pass; `ARRJANITOR_ALLOWED_HOSTS=tower.local,*.example.org` admits `TOWER.local.` and `aj.example.org` but not `example.org`/`evil-example.org`; `*` logs a warning. `test_host_header_allow_list`, smoke test. Template and README document the variable. |
| F3 | Cross-seed in another client loses data | **fixed** (`f54d35c`) | Deluge holds A at `/downloads/complete`, qBittorrent a cross-seed of the same files at `/data/torrents/complete`: candidate `delete_data=false`, reclaimable 0, `shares_data_with_other_clients` = the qBittorrent hash; approval sends `core.remove_torrent(A, false)`, nothing to qBittorrent. `test_cross_seed_in_other_client_under_other_mount_keeps_data`. |
| F4 | Secret files world-readable | **fixed** (`79a058f`) | Process umask 077: DB/WAL/SHM, `setup-token`, logs 0600, `logs/` 0700, even when started with umask 000; an existing 0644 DB is tightened to 0600 at start. Inside the container at `UMASK=022`: `arrjanitor.db` and `setup-token` 600, `logs/` 700, owner 99:100. `test_config_files_private_whatever_the_umask`, `test_existing_world_readable_files_are_tightened_at_start`, smoke test. |
| F5 | No security headers | **fixed** (`79a058f`) | CSP `default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'`, XFO DENY, nosniff, no-referrer, COOP same-origin on health, SPA index, deep links, assets, 400/401/404/422 errors and OpenAPI; no `server` header. Real UI bundle loads under it in headless Firefox with **zero CSP violations** on 8 screens; an injected inline script is blocked (control). The docs page now has the same CSP (N2). |
| F6 | Bad API keys not logged | **fixed** (`79a058f`) | 30 bad keys -> 30 x 401 and exactly one `WARNING rejected invalid X-Api-Key from 127.0.0.1`, no key material. Proxy lockout is documented as accepted (SPEC 8.2) and in the user docs. `test_rejected_api_keys_logged_once_without_key_material`. |
| F7 | Connection test maps the LAN | accepted | unchanged; the SSRF guard also covers the new `/media-servers/test` (probe 11). |
| F8 | Verify-TLS warning | **fixed** (frontend) | Warning text under the toggle in `Sources.tsx`; not exercised in a browser test. |
| F9 | Build backend unlocked | **fixed** (`79a058f`) | `requires = ["hatchling==1.33.0"]` plus `build-constraint-dependencies`. |
| F10 | Python as PID 1 | accepted | unchanged. |
| N1 | `.gitignore` hid a frontend source file | **fixed** (`fe0fc23`, `5c00180`) | Root `.gitignore` had `secrets*`, which ignored `frontend/src/lib/secrets.ts`, so HEAD did not build (`TS2307: Cannot find module '../lib/secrets'`). My `.dockerignore` had the same pattern; narrowed in `51032e0`. Re-checked: the image builds from a clean `git archive` of `06ee30c` with no overlay, smoke test passes, and the UI loads with zero CSP violations. |
| N2 | Swagger UI loads third-party JS on the app origin | **fixed** (`2fab90b`, re-tested round 4) | Was: `/api/v1/docs` allowed scripts/styles from `cdn.jsdelivr.net` and images from `fastapi.tiangolo.com`. Now `/api/v1/docs` is a static, self-hosted endpoint list (no script tags, one same-origin stylesheet `docs/style.css`) served with the **same strict CSP** as the app (no `'unsafe-inline'`, no external origins); the page body contains no `jsdelivr`/`tiangolo` reference. Probe R4-1 below, against the image built from `071f87e`. |
| P1 | Plex token secrecy | **verified** | Token masked in `/media-servers`; absent from every API response (media-servers, candidates, torrents, runs, dashboard, audit), the stdout log and `logs/*.log` after a normal scan and after a token-rejected scan. `test_plex_token_never_leaves_the_backend`. |
| P2 | Plex fail-safes | **verified** | Plex auth error / HTTP 500 -> run `partial`, failure `source_kind=media_server`, zero writes, candidates frozen; an empty Plex listing -> `partial`; with the engine capability hidden, an enabled media server -> `partial` with "does not implement the media-server check", and disabling the server restores normal removal. `test_media_server.py`. |

## 3b. Round 4 re-test (2026-12-27, image built from `071f87e`, docs at `3311619`)

- **N2 fixed** (see table). **F2:** a browser request with a foreign `Host` now gets a short HTML page ("Host name
  not allowed ... add this name to ARRJANITOR_ALLOWED_HOSTS") with all security headers; API requests still get the
  JSON `invalid_host` error (probe R4-2).
- **F3 extended:** cross-seeds whose top folder was **renamed** (files outside the torrent's reported content path)
  are now protected by two-phase file lists: no data delete while any file list is unknown, a fresh file list of
  every planned torrent and its sharers right before acting, and a client that omits a still-listed torrent from its
  answer fails the run. `test_file_lists.py` (6 tests).
- **Write paths:** real removals through the approve path are now proven end to end for Deluge, qBittorrent and
  Transmission (`test_clients_scheduler.py`), each writing only to its own client with the expected delete-data
  flag.
- **Scheduler:** no scheduled run, and no `next_run_at`, before setup and at least one enabled instance and one
  enabled client (`test_scheduler_waits_for_setup_and_an_instance_and_a_client`).
- **Exposure unchanged:** the demo publishes the UI on 127.0.0.1 only. `docker/dev/demo.sh` now has an optional
  `AJ_DEMO_BIND` for another address; it was **not** run with any non-loopback address (owner approval pending).
- **Open for the release:** a final sign-off on the tagged commit (rebuild the image from the tag, re-run the smoke
  test and `test_security.py`).

```
R4-1 curl -s -D- /api/v1/docs           -> 200, CSP "default-src 'self'; img-src 'self' data:; frame-ancestors 'none';
                                           base-uri 'none'; object-src 'none'; form-action 'self'"; body has no <script>,
                                           one <link href="docs/style.css">; grep -c 'jsdelivr|tiangolo' -> 0
     curl /api/v1/docs/style.css        -> 200 text/css
R4-2 curl / -H 'Host: attacker.example' -H 'Accept: text/html' -> 400 text/html "Host name not allowed", XFO DENY,
                                           nosniff, no-referrer, COOP, CSP
     curl /api/v1/auth/state -H 'Host: attacker.example'      -> 400 {"error":{"code":"invalid_host",...}}
```

## 3g. 2.0.0-rc.3 sign-off (2026-12-27)

**Applies to** the image `arrjanitor:2.0.0-rc.3` built from a clean `git archive` of commit **`898d499`** (image ID
`sha256:e182de9ba2cb6ad14806f55a5041c78601ee1c30812ba746ca1cd74f1fdcefc8`, 249,926,069 bytes). Later commits change
only `docker/dev`, docs and README (not in the image).

**R2-2 is fixed.** Migrations run with transactional DDL; a migration stopped half way (injected exit in 0008 after
0007 committed, every time; a full `/config`; kill -9) is recovered at the next start from the verified backup, with
the same content as an uninterrupted upgrade; an rc.2 half-migrated `/config` is recovered too. Refusals (exit 4)
leave the database unchanged, also over a Docker restart loop. **No restore over a healthy database** was found
(fresh install, rc.1 -> rc.3, rc.2 -> rc.3, user-added index/table, hand-restored older database, marker variants).

Open, no security impact: R3-1 (Medium) a healthy database with an unreadable marker, or with a marker left after a
hand rollback to rc.1, stops with exit 4 and manual steps that lead to `restore-backup --force` (documented: delete
the marker instead); R3-2 (Low) `restore-backup` after a completed upgrade always needs `--force`. Neither applies
to rc.2 -> rc.3 (no migration, no marker). **Signed off** for release on the conditions in 3c (arm64, CI on GitHub
and the published image not covered); flock on Unraid shfs not verified (a FUSE passthrough mount was).

## 3f. 2.0.0-rc.2 second pass (2026-12-27): NOT signed off

**Applies to** the image `arrjanitor:2.0.0-rc.2` built from a clean `git archive` of commit **`73a0005`** (image ID
`sha256:3cb90ac3b9828a3b9dc2b7b9d6b7b95cc43cac566216dd08ecebe5be8353dbb0`, 249,778,987 bytes). Later commits
(`a2e65b1` e2e tests, `9480ecd` docker/dev, `92b8769` docs) are not in the image (`.dockerignore` allow-list).

**R2-1 is fixed.** The backup uses SQLite's online backup API and is verified; the migration engine is disposed;
every start runs `integrity_check` and refuses a damaged database, naming the newest backup; `reset-password`
refuses a damaged database. `reset-password` during the migration, a second reader while serving, kill -9 before
or after the migration and a corrupted database at start all behave (R8-4).

**Blocking finding.**

### R2-2 (High) A migration that stops half way leaves a database that never starts. Area: backend (`db/migrations/env.py`)
Python's sqlite3 runs DDL outside the open transaction, so a migration that fails or is killed part way keeps its
`ALTER TABLE`/`CREATE TABLE` while `alembic_version` keeps the old revision. Every later start fails (`duplicate
column name: data_group`, `table cross_seed_link already exists`); the database passes `integrity_check`, so the
startup check does not point to the backup. Reproduced every time with a full `/config` during the migration (free
space 101 % and 103 % of the database size) and once in 22 kill -9 runs. The verified backup made just before is
complete, so no data is lost, but the user gets a crash loop and a traceback. rc.1 has the same migration code.
Documented in install.md as a recovery step until fixed. Also Low: a failed backup leaves a 0-byte backup file
that the "newest backup" hint can name (R2-3).

Other rc.2 checks (no security finding): unread clients (disabled, removed within 30 days) keep data; a removed
client older than 30 days no longer protects; a group member matching an unread torrent keeps every member's data;
an unusable file list holds only that torrent (never deleted, never a proof, problem shown, clears with the fault);
an unknown size is protective but stays cached until the torrent changes (D2b, Medium, availability).

```
R8-1 docker/smoke-test.sh arrjanitor:2.0.0-rc.2                      -> PASS
R8-2 pytest -m e2e tests/e2e INSIDE the image (--network none, -u 65534) -> 117 passed, 18 xfailed (D2b)
R8-3 upgrade-world-test.sh / upgrade-test.sh {rc1-6a5b552, 2.0.0-rc.1} -> 2.0.0-rc.2
                                                                       -> PASS 4+4 / 1+1 (0006 -> 0009, same results)
R8-4 upgrade-hostile-test.sh {rc1-6a5b552, 2.0.0-rc.1} -> 2.0.0-rc.2   -> reset during migration, readers, kill -9 x11,
                                                                          corrupt, no backup, backups/ full: ok;
                                                                          /config full: FAIL (R2-2, R2-3)
R8-5 CI steps from a clean clone of a2e65b1, actionlint, hadolint, shellcheck, template -> all pass
```

## 3e. 2.0.0-rc.2 sign-off (2026-12-27): NOT signed off

**Applies to** the image `arrjanitor:2.0.0-rc.2` built from a clean `git archive` of commit **`c001890`** (image ID
`sha256:facefdfd98c3656d5313fc127753e506252421b6da85d5a3f306097bb8fea8d9`, 249,684,916 bytes). Commits after `c001890` touch only tests, `docker/dev`, docs and
README, none of which is in the image (`.dockerignore` allow-list).

**Blocking finding.**

### R2-1 (Critical) Database corrupted by a second process after an upgrade. Area: backend (`db/session.py`)
The pre-migration backup copies the live file with `shutil.copy2` while the engine's pooled connection is open in
the same process. Closing the copy's file descriptor drops every POSIX lock the process holds on the database, so
SQLite's locks are gone without SQLite knowing. The documented `docker exec -u 99:100 arrjanitor arrjanitor
reset-password` while the app serves (or any `sqlite3` read) then corrupts the database: every request fails with
"database disk image is malformed", the run stays `running`, and the container no longer starts. Reproduced 5 of 5
times upgrading rc.1 (`6a5b552` and the local rc.1 image) with the owner demo world; 0 of 3 without the second
process; 0 of 2 when the migrated container was restarted first. rc.1 carries the same code. Recovery needs the
pre-migration backup. **Fix:** copy with the SQLite backup API and call `engine.dispose()` after `migrate()`; each
alone passes `docker/dev/upgrade-world-test.sh` (diagnostic images, not committed). Users are told in install.md to
restart once after an upgrade before `reset-password` until then.

Other rc.2 checks (no security finding): with `clean_cross_seeds` off the upgraded app gives the same torrents,
candidates, statuses, reasons and actions as rc.1 for the same world (350 torrents, 60 candidates); the setting is
off after the upgrade. Cross-seed removal never deletes data while a torrent that may need it is present in a
client that is read (groups run cross-seeds first, a failure stops the group; cross-client copies keep their
files). A disabled client is not read, so its cross-seeds do not protect data in another client (as in rc.1;
documented). One malformed file entry in a client makes every scan partial with no actions (availability, not
safety; filed to Integrations).

```
R7-1 docker/smoke-test.sh arrjanitor:2.0.0-rc.2                          -> PASS (incl. reset-password checks)
R7-2 pytest -m e2e tests/e2e INSIDE the rc.2 image (--network none, -u 65534)  -> 95 passed (42 new in test_cross_seeds.py)
R7-3 docker/dev/upgrade-test.sh {rc1-6a5b552, 2.0.0-rc.1} -> 2.0.0-rc.2  -> PASS (0006 -> 0008, backup, settings,
                                                                            clean_cross_seeds=false)
R7-4 docker/dev/upgrade-world-test.sh {rc1-6a5b552, 2.0.0-rc.1} -> 2.0.0-rc.2 -> FAIL: "database disk image is malformed"
     same with diagnostic images (backup API | engine.dispose())         -> PASS, results identical to rc.1
```

## 3d. Final sign-off (2026-12-27, supersedes 3c)

**Applies to** the image `arrjanitor:2.0.0-rc.1` built from a clean `git archive` of commit **`2e72507`** (image ID
`sha256:1caedb3fdf63f5f18e0c46108fa32885dcc2a65f6a2386a1c827a4a9fd7fd6c6`, 249,467,390 bytes, 59.2 MB content size,
labels `version=2.0.0-rc.1`, `licenses=MIT`, `/app/LICENSE`). Everything below ran on exactly this image ID. Later
commits change only docs and `docs/team` (not in the image: `.dockerignore` allow-list).

**What changed since 3c and was checked:** same-client *possible linked copies* (a cross-seed in another folder
with the same files may be a symlink; deleting the original's data would break it). The default protects it
(data kept); `cross_seeds_use_hardlinks` opts out, behind a confirmation and warning, and marks space as "up to".
**Approval scope** closes a real gap: an approval given for "remove, keep data" no longer authorises "remove with
data" after a setting, sharer or rule change; the candidate returns to `pending_approval` with
`approval_revoked`, audited, and nothing runs until it is approved again. Migrations 0005-0006 upgrade an rc.1
database with a pre-migration backup.

**Sign-off.** No open High or Medium finding. Accepted risks are unchanged from 3c (F6, F7, F10, DNS checked at save
time), plus one documented limit: link types are invisible through client APIs, so the protection is by name+size;
an owner who declares hardlinks while the tool really uses symlinks loses the cross-seed's data (warned in the UI
and docs). **Signed off for release** on the conditions in 3c (arm64, CI on GitHub and the published image are not
covered).

```
R6-1 docker/smoke-test.sh arrjanitor:2.0.0-rc.1             -> PASS (same checks as R5-1, incl. reset-password)
R6-2 pytest -m e2e tests/e2e INSIDE the image (--network none, -u 65534)
                                                           -> 53 passed (incl. test_security.py, test_linked_copies.py)
R6-3 docker/dev/upgrade-test.sh arrjanitor:rc1-round5 (sha256:c5e5a07, round 5) arrjanitor:2.0.0-rc.1
                                                           -> PASS x3: migrated 0004 -> 0006, backup
                                                              backups/arrjanitor-0004-<UTC>.db (revision 0004), db/backup
                                                              0600, backups/ 0700, owner 99:100; login, settings, instance
                                                              (key masked), rule kept; cross_seeds_use_hardlinks=false;
                                                              restart: no second migration or backup
     round-5 demo volume started on the new image           -> "database backed up ... 0004", "migrated 0004 -> 0006"
R6-4 probes against the running image (same list as R5-3)   -> all as in R5-3; no secret in API bodies or logs
R6-5 acceptance walk incl. linked copy: default keeps data (reason possible_linked_copy, reclaimable 0); declared
     hardlinks -> delete_data, "May not free space", dashboard "up to"; approved keep-data -> setting on -> scan:
     pending_approval + approval_revoked, 0 client calls; re-approve -> one core.remove_torrent(hash, true); the
     linked copy is never touched
```

## 3c. Release-candidate sign-off: 2.0.0-rc.1 (2026-12-27)

**Applies to** the image `arrjanitor:2.0.0-rc.1` built from a clean `git archive` of commit **`0b1503b`** (image ID
`sha256:c5e5a0716f0db73af3712bbb2fce9870c23d15159be2f92957ddd9215a2f3f9a`, 249,417,144 bytes, 58.8 MB gzipped, OCI
labels `version=2.0.0-rc.1`, `licenses=MIT`, MIT text at `/app/LICENSE`). R5-1 and R5-2 ran on exactly this image
ID; R5-3 and the acceptance walk ran on the `fb096d1` build, which differs only by the LICENSE file. Commits after
`0b1503b` change only docs and `docs/team`, none of which is in the image (`.dockerignore` allow-list). A tag on a
later commit that touches the image needs a rebuild and R5 re-run. Image IDs are not reproducible between builds
(build timestamps in the image config).

**Sign-off.** I found no open High or Medium finding. F1-F5, F8, F9, N1 and N2 are fixed and re-verified on the rc
image; F6 (login limit per IP, shared behind a proxy), F7 (Test can probe the LAN), F10 (Python as PID 1) and the DNS
check at save time only are accepted risks, documented for users. New since round 4 and checked: offline
`reset-password` refuses root on an app-owned database (so root-owned WAL/SHM files cannot lock the app out),
keeps `/config` owned by the app user, never echoes the password, ends every session and is audited; every client
write takes exactly one 40/64-hex hash (`HASH_RE.fullmatch`), so client wildcards (`all`, `a|b`,
`recently-active`, empty) cannot reach a client (`tests/integrations/test_write_safety.py`, reviewed,
not re-probed). **Signed off for a release candidate** on the conditions below.

**Not covered:** the arm64 image (not buildable here: no qemu binfmt without root); the published image, registry
settings, provenance and SBOM (CI does `provenance: mode=max`, `sbom: true`; never run); real Sonarr, Radarr,
download clients and Plex (mocks only, by design); a reverse-proxy deployment.

```
R5-1 docker/smoke-test.sh arrjanitor:2.0.0-rc.1  -> PASS: uid/gid 99:100, db/setup-token/log 0600, logs/ 0700 at UMASK 022,
                                                   CSP/XFO/nosniff, no server header, foreign Host 400, setup token 401/201,
                                                   restart keeps state, reset-password as root refused with "-u 99:100",
                                                   as 99:100 new password 200 / old 401, /config all owned by 99,
                                                   PUID change re-owns, PUID=0 refused
R5-2 pytest -m e2e tests/e2e INSIDE the rc image (--network none, -u 65534, image's Python and app; only pure-Python
     pytest packages mounted)                    -> 50 passed, incl. test_security.py 9 passed
R5-3 against the running rc demo (127.0.0.1:18484):
     /api/v1/docs                                -> 200, strict CSP, 0 <script>, 0 external URLs
     foreign Host (text/html | API)              -> 400 HTML page with all headers | 400 invalid_host JSON
     POST /auth/setup after setup                -> 409; 20 bad X-Api-Key -> 20 x 401, one log warning, no key text
     cookie PATCH /settings without X-CSRF-Token -> 403; with it -> 200
     /instances/test 169.254.169.254, 2852039166, 169.254.169.254.nip.io, file:/// -> 422 / "blocked address" / 422
     API bodies and container logs               -> no API key, password or token of any service, no admin password
     /config inside the container                -> db/wal/shm/log 0600, logs/ 0700 (the volume root itself is 0755)
```

### F1 (High) First-run setup can be claimed by anyone who gets there first. Area: backend
`POST /auth/setup` is unauthenticated until an admin exists. A fresh container on a LAN is claimable by any
device that reaches port 8484 first, and by any web page the owner opens, through DNS rebinding (F2).
Whoever claims it can later point the app at the owner's *arr apps. Sonarr v5 handles the same problem by
writing initial credentials to the container log.
**Fix:** on first start, generate a one-time setup token, log it once (`Setup token: ...`) and write it to
`/config/setup-token` (0600). `POST /auth/setup` requires it, and the file is deleted after setup. The UI
setup page asks for it. The e2e harness will read it from the log.

### F2 (Medium) No Host-header check, so DNS rebinding works. Area: backend
Any `Host` value is accepted (probe 4: `Host: attacker.example` -> 200). A web page can rebind its own name
to the LAN IP and then talk to ArrJanitor same-origin. It gets no cookies (the cookie belongs to the real
host name), so the reachable surface is the public endpoints: claiming setup (F1), and password guessing
against `/auth/login` at the rate limit, counted against the victim's IP.
**Fix:** reject requests whose `Host` is not an IP literal, `localhost`, or a name in a new
`ARRJANITOR_ALLOWED_HOSTS` (comma separated; `*` = allow all, with a startup warning). On by default with
IP literals only; the README documents the variable for people who use host names or a reverse proxy.

### F3 (High) Cross-seeds in a *different* client can lose their data. Area: engine (+ backend for a setting)
SPEC 6.4 compares data paths across clients only by exact `content_path`. Two clients in different
containers usually see the same files under different mount points (Deluge `/downloads/x`, qBittorrent
`/data/torrents/x`), so the check misses, and a `remove_with_data` in one client deletes data the other is
still seeding. On a private tracker that is a hit-and-run, which ArrJanitor must never cause.
**Fix (engine):** when more than one client is enabled, also treat torrents in other clients as sharing
data if they have the same torrent `name` and the same total size (and, when both have file lists, the same
relative file paths and sizes). On a match, apply the cross-seed policy (`remove_torrent_only` / `skip`).
**Later (backend):** optional per-client path mappings, as a later improvement.
An e2e test is added (Deluge + qBittorrent, same data under different save paths) once both mocks are
in the default kinds.

### F4 (Medium) Files holding secrets can be read by anyone on the host. Area: backend (+ user docs)
With the default `UMASK=022` (the Unraid convention), `arrjanitor.db`, `-wal`, `-shm`, `backups/*.db` and
`logs/arrjanitor.log` are created 0644 (logs 0664 under some umasks). Probe 5 and the container run show
`-rw-r--r-- 99:100 arrjanitor.db`. Any host user or container that mounts the appdata share can read every
API key and password.
**Fix:** create the DB, its WAL/SHM, backups and logs with mode 0600 (directories 0700) whatever the
umask, for example `os.umask(0o077)` around engine creation, or `chmod` right after. UMASK then only
affects any future user-visible exports.

### F5 (Medium) No browser security headers. Area: backend
Responses have no `X-Frame-Options`, CSP, `X-Content-Type-Options` or `Referrer-Policy`, and they include
`server: uvicorn` (probe 2). Without frame protection, a hostile page can frame the UI and trick the owner
into clicking "Approve" or "Automatic mode" (clickjacking).
**Fix:** a middleware that adds
`Content-Security-Policy: default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'`,
`X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
`Cross-Origin-Opener-Policy: same-origin`, and drops the `server` header (`uvicorn.run(server_header=False)`).
Swagger UI at `/api/v1/docs` loads its JS and CSS from a CDN, so it needs a relaxed CSP on that one route,
or self-hosted assets.

### F6 (Low) The login rate limit is per client IP. Area: backend
Behind a reverse proxy, every client has the proxy's IP (`proxy_headers=False`), so ten bad attempts from
anyone lock the owner out for 5 minutes. There is no limit on bad `X-Api-Key` attempts (probe 7: 30 in a
row, all 401). The key is 128-bit, so guessing is not feasible, but the attempts are not logged either.
**Fix:** log failed API-key attempts (rate-limited log line, no key material). Optionally add a global
cap of 50 failures per 5 minutes in addition to the per-IP one. Document that `ARRJANITOR_SECURE_COOKIES=true`
is for reverse-proxy setups.

### F7 (Low) A connection test can be used to map the LAN. Area: backend (accepted risk)
`POST /instances/test` and `/download-clients/test` connect to any non-blocked host and return a distinct
message for "connection refused" vs. timeout vs. HTTP error. An admin, or a stolen admin session, can use
them as a port scanner. This is inherent to the feature and needs admin rights. Accept and document it.

### F8 (Low) "Verify TLS" can be turned off without a warning. Area: frontend
`verify_tls=false` sends the API key to whoever answers on the LAN. **Fix:** show an inline warning next
to the toggle ("API key is sent without verifying the server's certificate").

### F9 (Low) The build backend is not locked. Area: backend
`uv.lock` pins every runtime and dev package, but `hatchling` (the `[build-system]` requirement) is
resolved fresh on each image build (`hatchling>=1.25`). **Fix:** pin it (`requires = ["hatchling==1.x.y"]`)
or set `[tool.uv] build-constraint-dependencies`.

### F10 (Low) The image runs Python as PID 1 without an init. Area: image (accepted)
The app spawns no child processes, so there are no zombies to reap, and uvicorn handles SIGTERM itself
(`docker stop` exits 0 in under 1 s). If subprocesses are ever added, run with `--init` or add `tini`.

### Not findings (checked)
- Mock servers' unauthenticated `/__mock__` control API: test-only, bound to 127.0.0.1, not in the image.
- Frontend in-browser mock (`src/mock/`): loaded only when `VITE_API_MOCK` is set at build time, and the
  Dockerfile never sets it. **Verified on the image built from `657092b`**: none of the mock's marker strings
  (`arrjanitor-mock-auth`, `mock-csrf-token`, fixture titles, `VITE_API_MOCK`, `sessionStorage`) occur in
  `web/static`, and `index.html` has no inline `<script>`/`<style>`.
- No secrets in `localStorage`; the regenerated API key is held in component state only.
- The app never deletes files itself. Data deletion is always the download client's `remove(delete_data=True)`
  on a hash, so there is no path traversal into the filesystem from ArrJanitor's side.

## 4. Deployment guidance (for docs/user)
- Do not port-forward 8484 to the internet. For remote access, use a VPN, or a reverse proxy with its own
  authentication plus `ARRJANITOR_SECURE_COOKIES=true`.
- First-run setup needs the one-time token from the container log (`Setup token:`) or `/config/setup-token`.
- Opening the UI by host name or through a reverse proxy requires `ARRJANITOR_ALLOWED_HOSTS`.
- Keep `/mnt/user/appdata/arrjanitor` off SMB/NFS exports (F4).
- Optional hardening flags, all tested: `--read-only`, `--security-opt no-new-privileges` (in the Unraid
  template), `--cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add FOWNER`.

## Appendix B: round-2 probes (backend on 127.0.0.1:18602, umask 022, built UI)
```
P1  text/plain POST /auth/setup                       -> 422
P1b setup with setup_token "nope"                     -> 401 setup_token_invalid; right token -> 201, file removed
P2  curl -sI /                                        -> CSP/XFO/nosniff/no-referrer/COOP, no server header
P2  curl -sI /api/v1/docs                             -> CSP adds 'unsafe-inline' + cdn.jsdelivr.net (N2)
P4  Host: attacker.example                            -> 400 invalid_host
P5  ls -la config dir                                 -> db/wal/shm/setup-token/log 0600, logs/ and the dir 0700
P7  30 x bad X-Api-Key                                -> 30 x 401, one WARNING line, no key text
P11 POST /media-servers/test 169.254.169.254 / 2852039166 / 169.254.169.254.nip.io -> refused
```

## Appendix A: first-pass probes (backend on 127.0.0.1:18601, fresh config)
```
1  curl -X POST $B/auth/setup -H 'content-type: text/plain' -d '{"username":"evil","password":"evilevil1"}'  -> 422
2  curl -sI http://127.0.0.1:18601/ ; curl -sI $B/health      -> only "server: uvicorn", no security headers
3  curl -X OPTIONS $B/settings -H 'Origin: http://evil.example' -H 'Access-Control-Request-Method: PATCH' -> 405, no ACAO
4  curl $B/auth/state -H 'Host: attacker.example'            -> 200
5  ls -la $CONFIG                                            -> arrjanitor.db* 0644, logs/arrjanitor.log 0664
7  30 x curl $B/settings -H 'X-Api-Key: x$i'                 -> 30 x 401, never 429
10 curl --path-as-is http://127.0.0.1:18601/../../etc/passwd -> 404
11 POST $B/instances/test with the URLs listed in section 2   -> 422 validation_error or ok:false "blocked address"
```
