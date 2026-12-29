# Rootless Docker on the dev VM

The VM has no root access, so Docker runs **rootless**, entirely in user space. Everything lives in
`~/.local/share/arrjanitor-toolchain/docker/` (binaries, image store, sockets, logs). Nothing is installed
system-wide, no systemd unit is created, and the daemon stops when you stop it (or at reboot).

| Piece | Version | Where |
|---|---|---|
| docker CLI, dockerd, containerd, runc (static) | 29.10.2 | `.../docker/bin/` |
| docker-rootless-extras (rootlesskit 3.4, `dockerd-rootless.sh`) | 29.10.2 | `.../docker/bin/` |
| buildx CLI plugin (sha256 checked against the release) | v0.39.1 | `.../docker/config/cli-plugins/` |
| image store / data-root | | `.../docker/data/` |
| socket, pid files, daemon log | | `.../docker/run/` |

## Commands

```bash
cd ~/arrjanitor
docker/dev/rootless-docker.sh install          # one-time download (already done 2026-12-27)
docker/dev/rootless-docker.sh start            # start the daemon in the background
docker/dev/rootless-docker.sh status
eval "$(docker/dev/rootless-docker.sh env)"    # PATH, DOCKER_HOST, DOCKER_CONFIG for this shell
docker version
docker/dev/build.sh                            # build arrjanitor:dev from HEAD (+ uncommitted packaging files)
docker/smoke-test.sh                           # health, uid 99:100, /config ownership + UMASK, restart, PUID=0 refused
docker/dev/upgrade-test.sh OLD NEW             # empty-ish config on OLD, then NEW: migration, backup, settings kept
docker/dev/upgrade-world-test.sh OLD NEW       # owner world on OLD, then NEW: same results, history and decisions kept,
                                               # nothing newly ready; an approval given on OLD is executed as given;
                                               # own containers and volume, the demo is not touched
docker/dev/upgrade-hostile-test.sh OLD NEW [CASE...]  # OLD's database while NEW starts: reset-password during the
                                               # migration, readers while serving, kill -9 at several delays, corrupt
                                               # database (must refuse and name the backup), backups/ full, /config full
                                               # (AJ_FULL_FREE_PCT, AJ_KILL_DELAYS); port 18497, throwaway volumes
docker/dev/recovery-test.sh OLD NEW [CASE...]  # rc.3+: stops the 0008 migration half way every time (injected exit),
                                               # recovery, rc.2 half-migrated /config (AJ_RC2_IMAGE), exit-4 refusals,
                                               # restart loop, restore-backup, false-positive hunt; port 18495;
                                               # last-release: AJ_LAST_IMAGE stopped at 4 points of the new migration
AJ_VIA=VIA docker/dev/upgrade-world-test.sh OLD NEW  # OLD -> VIA -> NEW (same revision: NEW must not migrate)
docker/dev/upgrade-owner-test.sh OLD NEW       # 3,608 torrents, 12 done, 6 pending, 38 waiting: the upgrade and the
                                               # first daily checks approve and remove nothing
python docker/dev/identity_test.py OLD_SRC     # (in backend/, with uv run) every scenario world on two source trees:
                                               # same decisions, same calls and requests
docker/dev/scale-compare.sh OLD NEW            # 3,700 torrents: scan time and Deluge calls per run, old against new
AJ_E2E_REQUIRE_ALL=1 pytest -m e2e             # in backend/, release runs: no test may skip or be expected to fail
                                               # with AJ_LONG_DAYS=42 AJ_LONG_SEEDS=1,2,3 (weeks of use) and
                                               # AJ_FORCE_SEEDS=60 (random changes under a forced removal)
AJ_DEMO_WORLD=scale docker/dev/demo.sh start && backend/.venv/bin/python docker/dev/scale_measure.py TOKEN [--clean-cross-seeds]
docker/dev/rootless-docker.sh stop             # stop the daemon (containers stop with it)
```

## Release scripts (docs/RELEASING.md)

```bash
docker/dev/release-check.sh [vX.Y.Z[-rc.N]]   # every version file agrees (+ equals the tag); CI runs it on every push
docker/dev/release-notes.sh X.Y.Z[-rc.N]      # the notes the release job puts in the draft GitHub Release
docker/dev/verify-published.sh X.Y.Z[-rc.N] [sha256:INDEX]   # after a tag run: anonymous pull, both arches, labels,
                                              # moving tags, smoke test by digest; exit 2 = not fetchable (private?)
AJ_IMAGE=127.0.0.1:PORT/arrjanitor docker/dev/verify-published.sh ...   # against a local test registry
```

## Lint exactly like CI

```bash
docker/dev/ci-lint.sh    # the packaging job's lint steps, same commands, same tool versions
```

The workflow runs `shellcheck docker/entrypoint.sh docker/smoke-test.sh docker/dev/*.sh` with the
shellcheck **preinstalled on ubuntu-24.04 runners, 0.9.0**, at default severity, so info-level
findings fail the job. Newer shellcheck reports less: 0.12.0 does not flag SC2015
(`A && B || C`) when C is a function call, which let one through to CI in rc.4. So `ci-lint.sh`
uses `~/.local/share/arrjanitor-toolchain/qa-bin/shellcheck-0.9.0` (official static release,
tarball sha256 `700324c6dd0ebea0117591c6cc9d7350d9c7c5c287acbad7630fa17b1d4d9e2f`) and refuses to run
with any other version. hadolint must be 2.17.0, as pinned in the workflow. If the runner image or the
workflow changes a version, change it here too.

Run the image locally (loopback only):

```bash
mkdir -p /tmp/aj-config
docker run -d --name aj -p 127.0.0.1:18484:8484 -v /tmp/aj-config:/config arrjanitor:dev
curl -s http://127.0.0.1:18484/api/v1/health
docker rm -f aj
# Files in /tmp/aj-config are owned by subordinate uids (e.g. 100098 for PUID 99); remove them with
docker run --rm -v /tmp/aj-config:/c busybox:1.37 sh -c 'rm -rf /c/* /c/.[!.]*'
```

## How it works / why these settings

- **User namespace**: rootlesskit maps container root to uid 1000 (the invoking host user) and container uids 1..65536 to the
  subordinate range 100000-165535 from `/etc/subuid`/`/etc/subgid`, via the setuid `newuidmap`/`newgidmap`
  that the VM already has. Inside the image, PUID 99 shows up on the host as uid 100098.
- **Network**: `slirp4netns` and `pasta` are not installed, so the daemon uses rootlesskit's **built-in**
  `gvisor-tap-vsock` driver (a user-space TCP/IP stack compiled into the rootlesskit binary) with the
  `builtin` port driver. Containers cannot reach the host's 127.0.0.1 (`--disable-host-loopback`).
- **Firewall**: the VM has no `iptables`, so dockerd runs with `--firewall-backend=nftables`; `nft` is executed
  inside the rootless network namespace only. It never touches the host's rules.
- **Published ports** default to `127.0.0.1` (`--ip=127.0.0.1`), so `-p 18484:8484` is loopback-only. Always
  write `-p 127.0.0.1:...` anyway.
- **Storage**: native `overlayfs` in the user namespace (kernel 6.12); no fuse-overlayfs needed.
- `/usr/sbin` is added to `PATH` only for the daemon (it needs `sysctl` and `nft` inside its namespace).
- Images pulled: `python:3.13-slim-trixie`, `node:26-trixie-slim`, `ghcr.io/astral-sh/uv:0.14.0`, `busybox:1.37`.
  Nothing is ever pushed.

Limits of rootless mode on this VM (fine for development): no cpuset/io cgroup controls; `docker stats`
memory/cpu work; ports below 1024 cannot be published.

## Acceptance demo (app + mock services)

```bash
cd ~/arrjanitor
docker/dev/demo.sh start     # builds arrjanitor:<version> (e.g. 2.0.0-rc.1) from HEAD + the mocks image, starts both
AJ_DEMO_NOBUILD=1 docker/dev/demo.sh start   # reuse the images already built (no rebuild)
docker/dev/demo.sh status    # URL, setup token (while setup is pending), service URLs to type into the UI
docker/dev/demo.sh stop      # removes the containers and the network; the app state volume is kept
docker/dev/demo.sh reset     # stop and delete the app state: the next start is a first run again
AJ_DEMO_WORLD=scale docker/dev/demo.sh start   # owner scale: 1 Deluge with ~3,700 torrents, ~49k Sonarr history, 21k Plex items
```

The UI is at `http://127.0.0.1:18484` (`AJ_DEMO_PORT` changes the port). `AJ_DEMO_BIND=<address>` is an
**optional** override that publishes the UI on another host address (default `127.0.0.1`, loopback only). Anything
else opens the demo to that network and prints a warning; only use it once the owner has approved it. The mock
ports are always published on `127.0.0.1` only. The setup token is printed by
`start`/`status`, is in `docker logs aj-demo`, and in `/config/setup-token` inside the container. In the UI add:

| Service | URL | Secret |
|---|---|---|
| Sonarr | `http://aj-demo-mocks:18989` | API key `mock-sonarr-key` |
| Radarr | `http://aj-demo-mocks:17878` | API key `mock-radarr-key` |
| Deluge | `http://aj-demo-mocks:18112` | password `mock-deluge` |
| qBittorrent | `http://aj-demo-mocks:18080` | `admin` / `mock-qbit` |
| Plex | `http://aj-demo-mocks:32401` | token `mock-plex-token`; path mappings `/data/movies -> /media/movies`, `/data/tv -> /media/tv` |

**Why two containers.** Rootless Docker here runs with `--disable-host-loopback`, so a container cannot reach the
host's `127.0.0.1`, and the mocks only listen on loopback. The mocks therefore run in their own container
(`arrjanitor-mocks:dev`, `docker/dev/mocks.Dockerfile`, built on the app image so it needs no extra downloads) on a
private Docker network `aj-demo`, started as `python -m arrjanitor_mocks --scenario <name> --host 0.0.0.0` so they
listen on all interfaces inside that container only.
The app reaches them by container name. Their ports are also published on `127.0.0.1` so the host can use the
mock control API: `GET /__mock__/calls` (recorded removals with their delete-data flag), `GET /__mock__/requests`,
`PUT /__mock__/faults {"mode":"auth","paths":[]}` to break a service and `{"mode":null}` to heal it.

**The worlds** are the mocks' built-in scenarios (`backend/mocks/arrjanitor_mocks/worlds.py`, deterministic, dates
rebased to "now" when the mocks start). `AJ_DEMO_WORLD=owner` uses the scenario `demo`; any other value is passed as
the scenario name (`scale`, or one of the test scenarios such as `d29_inplace_upgrade_plex_stale`):

- `owner` (`demo`): 346 torrents (Deluge 254, qBittorrent 92), Radarr 120 movies (half upgraded: waiting for grace, waiting
  for seed time, cross-seeded in the same client and in the other client, still listed by Plex), Sonarr 18 series
  with a season pack each (fully replaced by renamed singles, fully replaced in place with the same file names,
  partly replaced), 45 non-arr torrents, 300 Plex items. Every 5th movie and every 3rd pack use
  `tracker.privatehd.example`, meant for a tracker rule (30 days and ratio 2.0).
- `scale`: Sonarr + Deluge + Plex only; 3,700 torrents (~29k files), 49,094 Sonarr history records. Grabbed and
  still present: 1,000 season packs (40 fully replaced) + 500 singles. Not grabbed: 2,200 (59.5 %): 350 link-folder
  cross-seeds (40 of superseded packs, 20 second copies, 200 of current packs, 90 of current singles) and 1,850
  others (music, audiobooks, ebooks, unmanaged video, ISOs).
- `owner` and `scale` also carry link-folder cross-seeds (`/downloads/cross-seed/linkdir/<Tracker>/`, label
  `cross-seed`) for the optional cross-seed cleanup (`clean_cross_seeds`); the test scenarios `d34_*` to `d41_*` are
  the SPEC 5.6 cases (each file's `notes` gives the expected outcome).

To simulate an in-place upgrade or a stale Plex in a running demo, edit the world through the control API
(`GET`/`PUT /__mock__/world` on any mock port), for example set a Plex part's `size` back to the old file's size.

The mocks keep their world in memory: a restart of the mocks brings back torrents that ArrJanitor removed. The app
state lives in the volume `aj-demo-config` (`aj-demo-config-scale` for the scale world).
