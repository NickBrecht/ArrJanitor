# ArrJanitor

When Sonarr or Radarr upgrades a release, the old torrent keeps seeding in your download client forever. Its
files are no longer hardlinked to anything in your library, so they just take up disk space. ArrJanitor finds
those **superseded** torrents and removes them, but only once your private-tracker rules allow it.

> **Status: 2.0.0-rc.4, fourth release candidate** of the v2 rewrite (branch `v2`): 2.0.0-rc.2 plus recovery from
> an upgrade that stops half way. Image tag `ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.4`; if it is not available
> there, build it yourself (see install.md). See the [CHANGELOG](CHANGELOG.md).
> The 2020 script is in `legacy/` for reference; v1 settings are not imported.

## What it does

- Reads the history and library of **any number of Sonarr and Radarr instances** (API v3: Sonarr 4,
  Radarr 5 and later) and the torrents in your **download clients**.
- A torrent becomes a removal candidate only when all of these are true:
  - Sonarr or Radarr grabbed it.
  - Every episode or movie it fed has since been **replaced by an imported** newer file. A season pack stays
    as long as even one episode still uses it.
  - It has finished downloading, and the *arr app is no longer handling it.
- Before acting, it applies **safety rules** matched by tracker: minimum seed time, minimum ratio ("both" or
  "either"), and a grace period counted from the moment the torrent was replaced. It also honours label
  and hash exclusions and a cap on removals per run.
- It never deletes data that a **cross-seed** still uses, in the same client or in another one (matched by
  path, or by torrent name and size when the clients see different mount points). It removes only the
  torrent, or skips it. Cross-seeds in their own folder (possibly symlinks) are protected too, unless you declare
  that your cross-seed tool uses hardlinks or copies.
- Optional **cross-seed cleanup** (off by default): a cross-seed that Sonarr/Radarr never grabbed is removed only
  when every file in it is proven to be an old version (same file name and size as files of superseded torrents
  they did grab), under its own tracker's rule, together with the torrents that hold the same data. See
  [cleaning up cross-seeds](docs/user/safety-rules.md#cleaning-up-cross-seeds-optional) for the rules and limits.
- Optional **Plex check**: a torrent is never removed while Plex still lists a file that came from it (with
  path mappings for when Plex and the *arr apps see different paths). Torrents kept this way are listed and
  counted, so you can rescan Plex or empty its trash.
- Reads download clients gently: file lists are fetched in small batches over a few scans and remembered, and
  no data is deleted until every torrent's file list is known.
- Sizes are in binary units (GiB), like Sonarr and Radarr.
- **Modes:** *Report only* (the default; changes nothing), *Manual approval* (you approve each candidate),
  *Automatic*. **Actions** per rule: remove with data, remove and keep data, pause, or add a label/tag.
- If any Sonarr, Radarr, download client or Plex server cannot be read during a scan, **nothing is removed**
  in that run.
- Every decision and action goes into an **audit log**. Scans run on a schedule or on demand.
- REST API under `/api/v1`, using the same `X-Api-Key` header as the *arr apps. Interactive docs at
  `/api/v1/docs`.

## Status (2.0.0-rc.4, 2026-12-27)

| Area | State |
|---|---|
| Superseded detection, safety rules, planning, execution, cross-client cross-seed protection | built; unit tests and end-to-end tests against mock servers |
| Cross-seed cleanup (optional; proof by file name + size, own tracker rules, data groups removed together) | built; engine tests and end-to-end tests against mock servers (D34-D41, groups, aborts, cap, approval, restarts) |
| REST API (instances, clients, media servers, rules, exclusions, scans, candidates, audit, dashboard, auth) | built and tested |
| Sonarr, Radarr, Deluge 2.x, qBittorrent, Transmission, Plex integrations | built and tested against mocks; end-to-end runs cover real removals (approve path) in all three clients, and Plex |
| File-list indexing (batched, cached, blocks data deletes until complete; refetch before acting) | built; end-to-end tested, incl. a mock Deluge that fails on oversized requests |
| In-place upgrades (same library path) with the Plex check | built; end-to-end tested: kept while Plex is stale, candidate once Plex shows the new size |
| Plex check (never remove what Plex still lists) | built; end-to-end tested with a mock Plex |
| Web UI (dashboard, candidates, activity, rules, instances, download clients, media servers, settings) | built; loads under the strict CSP in a headless browser |
| Security hardening (setup token, host allow-list, security headers, private config files) | built and tested |
| Docker image, Unraid template | `2.0.0-rc.4` built and tested locally: smoke test, e2e inside the image, upgrades from rc.1 (0006 -> 0009) and from rc.2 (no migration), migrations stopped half way and continued, rc.2-era half-written databases restored (`docker/dev/recovery-test.sh`); no amd64/arm64 image built by CI yet |
| CI (lint, tests, amd64 + arm64 image to ghcr.io on tags) | workflow written; **never run on GitHub**. Every job's steps were run locally from a clean clone for 2.0.0-rc.4, except the arm64 image build |
| Jellyfin/Emby, Usenet clients, orphaned-file cleanup, notifications, multiple users | not in the first release |

## Install

Use the tag `ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.4` (release candidates are never tagged `latest`); if it is not
published yet, build the image yourself (see install.md). Supported versions of Sonarr, Radarr, the download clients and Plex:
[support matrix](docs/user/support-matrix.md).

- **Unraid:** use the Community Applications template in [`unraid/arrjanitor.xml`](unraid/arrjanitor.xml).
  See [docs/user/install.md](docs/user/install.md#unraid).
- **Docker / Compose:** see [docs/user/install.md](docs/user/install.md#docker).

```bash
docker run -d --name arrjanitor \
  -p 8484:8484 \
  -v /path/to/appdata/arrjanitor:/config \
  -e PUID=1000 -e PGID=1000 -e UMASK=022 -e TZ=Etc/UTC \
  --security-opt no-new-privileges \
  ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.4
```

Then open `http://<host-ip>:8484` and create the admin account with the **one-time setup token** from the
container log (`docker logs arrjanitor | grep "Setup token"`) or from `/config/setup-token`. See
[First run](docs/user/first-run.md).

Opening the UI by **host name** (`http://tower.local:8484`) or through a **reverse proxy** needs that name in
`ARRJANITOR_ALLOWED_HOSTS` (e.g. `-e ARRJANITOR_ALLOWED_HOSTS=tower.local,arrjanitor.example.org`); by IP address it
always works. Behind an HTTPS proxy also set `ARRJANITOR_SECURE_COOKIES=true`.

## Documentation

- [Install: Unraid, Docker, building the image](docs/user/install.md)
- [First run](docs/user/first-run.md)
- [How the safety rules work](docs/user/safety-rules.md)
- [Plex check and path mappings](docs/user/plex.md)
- [Supported versions and "Test failed" messages](docs/user/support-matrix.md)
- [FAQ and known limitations](docs/user/faq.md)
- [CHANGELOG](CHANGELOG.md)
- [Security model and review](docs/security/threat-model.md)
- For developers: [docs/DEV.md](docs/DEV.md), [docs/SPEC.md](docs/SPEC.md), [docker/dev/README.md](docker/dev/README.md)

## Licence

MIT, see [LICENSE](LICENSE).
