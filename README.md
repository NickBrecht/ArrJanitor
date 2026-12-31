<img src="unraid/arrjanitor.png" alt="ArrJanitor logo" width="128">

# ArrJanitor

[![Latest release](https://img.shields.io/github/v/release/NickBrecht/ArrJanitor)](https://github.com/NickBrecht/ArrJanitor/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/NickBrecht/ArrJanitor/ci.yml?branch=master&label=CI)](https://github.com/NickBrecht/ArrJanitor/actions/workflows/ci.yml)
[![Stars](https://img.shields.io/github/stars/NickBrecht/ArrJanitor)](https://github.com/NickBrecht/ArrJanitor/stargazers)
[![Licence](https://img.shields.io/github/license/NickBrecht/ArrJanitor?label=licence)](LICENSE)

When Sonarr or Radarr upgrades a release, the old torrent stays in your download client and keeps seeding.
Once the library holds the newer file, the old torrent only takes up disk space. ArrJanitor finds these
**superseded** torrents. It removes them only after your private-tracker rules allow it, and only once you have
reviewed or approved what it plans to do.

**The safety promise.** Out of the box ArrJanitor changes nothing. It starts in *Report only* mode and lists what it
would do. A torrent becomes a candidate only when Sonarr or Radarr grabbed it and every episode or movie it fed has
since been replaced by an imported newer file. It never deletes data that another torrent (a cross-seed) still uses. It
never removes anything while Plex still lists a file from that torrent. If any Sonarr, Radarr, download client or Plex
server could not be read, nothing runs in that scan. ArrJanitor never writes to Sonarr, Radarr or Plex: the only changes
it makes are remove, pause or label requests to your download client. Each of those requests is recorded in an audit
log, and you can rehearse it first with a dry run. **A removal is final:** ArrJanitor cannot bring back a torrent or its
files.

![Dashboard](docs/img/dashboard.png)

| Candidates | Candidate detail | Rules |
|---|---|---|
| ![Candidates](docs/img/candidates.png) | ![Candidate detail](docs/img/candidate-detail.png) | ![Rules](docs/img/rules.png) |

| Unregistered torrents | How each tracker answers |
|---|---|
| ![Unregistered torrents](docs/img/unregistered.png) | ![Tracker health](docs/img/trackers.png) |

*Screenshots use made-up demo data.*

## Features

- **Any number of Sonarr and Radarr instances** (Sonarr 4, Radarr 5 and later; API v3).
- **Download clients:** Deluge 2.x, qBittorrent 4.1+/5.x and Transmission 2.40+.
- **Superseded detection from the history:** a season pack stays as long as even one episode still uses it.
- **Safety rules per tracker:** minimum seed time and ratio ("both" or "either"), and a grace period after the
  torrent was replaced. Also label and hash exclusions, and a cap on actions per run.
- **Cross-seed aware.** It finds shared data within one client by path and by linked copies in other folders. Across
  clients it matches by path, or by name and size. A torrent list that is suddenly empty or much shorter is not trusted.
  When data is shared, it removes only the torrent, or skips it.
- **Optional cross-seed cleanup** (off by default). A cross-seed of an upgraded release is removed only when every
  file in it is proven to be an old version. It waits for its own tracker's rule.
- **Optional unregistered cleanup** (off by default). Torrents that their tracker has deleted are listed with what the
  tracker says, and removed only with your approval, in automatic mode too.
- **Tracker health check.** ArrJanitor looks at all your torrents on a tracker together. While a tracker has problems,
  none of its torrents is offered as deleted, an approval you already gave is withdrawn, and the waiting time starts
  again when it works.
- **Optional Plex check**, with path mappings. Torrents that Plex still uses are kept and listed.
- **Actions per rule:** remove with data, remove and keep data, pause, or add a label/tag.
- **Modes:** *Report only*, *Manual approval* and *Automatic*, plus dry runs in any mode.
- **Prowlarr as a second opinion** (optional). When a tracker says a torrent is gone, ArrJanitor looks on the tracker's
  own site as well, and holds the torrent back if it is still listed. Nothing is removed because of a search alone.
- **Rare torrents** (off by default). ArrJanitor asks you before it removes a torrent that hardly anybody seeds.
- **Approve in advance.** A candidate that still has to seed can be approved now; a daily check removes it when it is
  ready, if every rule and safety check passes then.
- **Force a removal** of torrents you pick, before their seeding rules are met, after a preview with the real numbers.
- **Scans** on a schedule or on demand. File lists are read in small batches.
- **Audit log** of every decision and action, and structured log events for a log server (GELF, syslog, JSON), without
  torrent names unless you want them.
- **REST API** under `/api/v1`, using the same `X-Api-Key` header as the *arr apps. Interactive docs are at
  `/api/v1/docs`.
- **Single container** with SQLite, a verified backup before every database migration, and an Unraid template.

Supported versions, and what each integration has been verified against, are listed in the
[support matrix](docs/user/support-matrix.md).

## Quick start

**Docker:**

```bash
docker run -d --name arrjanitor \
  -p 8484:8484 \
  -v /path/to/appdata/arrjanitor:/config \
  -e PUID=1000 -e PGID=1000 -e UMASK=022 -e TZ=Etc/UTC \
  --security-opt no-new-privileges \
  --restart unless-stopped \
  ghcr.io/nickbrecht/arrjanitor:latest
```

`:latest` follows the final releases. To upgrade only when you choose, pin a version such as `:2.1.1` instead. `:rc` is for
testing new versions early; see [image tags](docs/user/install.md#image-tags). If you open
the UI by host name or through a reverse proxy, add that name to `ARRJANITOR_ALLOWED_HOSTS`. Opening it by IP address
always works. For Compose, reverse proxies and building the image yourself, see [Install](docs/user/install.md).

**Unraid:** use the template [`unraid/arrjanitor.xml`](unraid/arrjanitor.xml). It follows `:latest`. See [Install: Unraid](docs/user/install.md#unraid) and
[Unraid template](docs/user/unraid.md).

### First run in five lines

1. Open `http://<host-ip>:8484`. Create the admin account with the setup token from the container log
   (`docker logs arrjanitor | grep "Setup token"`).
2. Add your Sonarr and Radarr instances and your download clients, and press **Test** on each.
3. Optionally add Plex, with path mappings if Plex sees different paths.
4. Review the rules (seed time, ratio and grace per tracker), then press **Dry run** on the dashboard.
5. Look through the candidates. Switch to *Manual approval* when they look right.

The full walk-through is in [First run](docs/user/first-run.md).

> **Unregistered torrents, first run:** if you turn on *Find torrents that their tracker has deleted*, also switch on
> *Let go of torrents after a suspected outage*, with **2 days**. Torrents that were deleted long ago then turn up at
> once instead of being held. Go through the list, then set it to **14 days or switch it off**. Do this while your
> trackers work; nothing is removed without your approval. [More](docs/user/unregistered.md#first-run)

## Modes

| Mode | What happens |
|---|---|
| **Report only** (default) | Lists candidates and what it would do. Never acts. |
| **Manual approval** | Candidates that pass every rule wait for you. Approving one runs it at once. Others can be approved in advance. |
| **Automatic** | Each scan acts on what passes every rule, up to the cap per run. |

**Start in report mode.** Run a few scans, read the candidates and their reasons, and use dry runs. Then move to
manual approval. Switch to automatic only once the approvals have stopped surprising you. Details are in
[Modes and approvals](docs/user/modes.md).

## Documentation

- [Install](docs/user/install.md) and [Upgrading](docs/user/upgrading.md)
- [First run](docs/user/first-run.md)
- [Modes and approvals](docs/user/modes.md)
- [How the safety rules work](docs/user/safety-rules.md)
- [Cross-seeds and cross-seed cleanup](docs/user/cross-seeds.md)
- [Unregistered torrents](docs/user/unregistered.md)
- [Prowlarr as a second opinion](docs/user/prowlarr.md)
- [Logging](docs/user/logging.md)
- [Plex check and path mappings](docs/user/plex.md)
- [Supported versions and "Test failed" messages](docs/user/support-matrix.md)
- [API quick guide](docs/user/api.md)
- [FAQ and known limitations](docs/user/faq.md)
- [All documentation](docs/README.md), [CHANGELOG](CHANGELOG.md), [Contributing](CONTRIBUTING.md),
  [Security policy](SECURITY.md)

## Status

The current version is 2.1.1. It differs from 2.1.0, the first final release of ArrJanitor 2, only in its logo. What has been verified and what has not:

- **Tested:** about 3,000 backend tests, 750 of them end to end, run against mock Sonarr, Radarr, Deluge,
  qBittorrent, Transmission, Plex and Prowlarr servers. The frontend has its own tests. CI runs lint, the
  tests and a container smoke test on GitHub.
- **Container:** CI builds the image for amd64 and arm64 and publishes it to ghcr.io when a release is tagged. An amd64
  image of 2.1.0-rc.2, which has the same code, also passed the end-to-end suite inside the image and the upgrade from
  2.1.0-rc.1; upgrades from the 2.0 candidates were tested with 2.1.0-rc.1. The **arm64 image is built but has not been run** on arm64 hardware.
- **Real services:** one installation so far, with Sonarr 4, Radarr 7, Deluge 2.2, Plex and Prowlarr. It has been in use
  since 2.0.0-rc.4 in manual-approval mode with cross-seed cleanup on, and its first real removals were checked by hand.
  No real tracker outage has been seen yet; how they are handled rests on simulations.
- **Not verified against real services:** **qBittorrent and Transmission**. They are tested only against our mock
  servers and their API documentation. Reports from real installations are welcome.
- **Not included yet:** Jellyfin/Emby, Usenet clients, orphaned-file cleanup, notifications, and multiple users.

The current known limits are listed at the top of the [CHANGELOG](CHANGELOG.md#known-limits) and in the
[FAQ](docs/user/faq.md#known-limitations-first-release).

## Legacy script

The original 2020 script is in [`legacy/`](legacy/) for reference. It is unsupported, does not work with current
Sonarr/Radarr APIs, and should not be run. Its settings are not imported into v2.

## Star history

<a href="https://star-history.com/#NickBrecht/ArrJanitor&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=NickBrecht/ArrJanitor&type=Date&theme=dark">
    <img src="https://api.star-history.com/svg?repos=NickBrecht/ArrJanitor&type=Date" alt="Star history chart" width="600">
  </picture>
</a>

## Licence

MIT, see [LICENSE](LICENSE).
