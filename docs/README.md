# Documentation

## For users

| Page | What it covers |
|---|---|
| [Install](user/install.md) | Image tags, Unraid, Docker and Compose, environment variables, reverse proxies, building the image yourself, locked out |
| [Unraid template](user/unraid.md) | Which tag the template follows, updates in Unraid, how the template is checked |
| [First run](user/first-run.md) | Setup token, adding Sonarr/Radarr, download clients and Plex, rules, the first dry run |
| [Modes and approvals](user/modes.md) | Report only, manual approval, automatic; dry runs; approving, skipping, excluding; approving in advance and the daily check; forcing a removal; candidate statuses |
| [How the safety rules work](user/safety-rules.md) | The full reference: superseded detection, tracker rules, cross-seed protection, actions, the cap |
| [Cross-seeds and cross-seed cleanup](user/cross-seeds.md) | What a cross-seed is, how its data is protected, the hardlinks setting, optional cleanup |
| [Unregistered torrents](user/unregistered.md) | Torrents their tracker has deleted: how they are recognised, tracker messages, holds, a Deluge setting against false "unreachable" errors, what happens to the data |
| [Prowlarr as a second opinion](user/prowlarr.md) | Checking on the tracker's own site whether a torrent is really gone; pairs, limits, "Show only" and its record |
| [Logging](user/logging.md) | Log format, sending events to a log server (GELF, syslog), what is never sent |
| [Plex check and path mappings](user/plex.md) | Why Plex keeps torrents, path mappings, in-place upgrades, emptying the trash |
| [Supported versions and "Test failed" messages](user/support-matrix.md) | Versions per integration, what is verified against real services, every Test message |
| [Upgrading](user/upgrading.md) | Backups, interrupted upgrades, exit code 4, `restore-backup`, going back to an older version |
| [API quick guide](user/api.md) | `X-Api-Key`, the calls a script needs, errors |
| [FAQ and known limitations](user/faq.md) | Common questions and the limits of the current release |
| [CHANGELOG](../CHANGELOG.md) | Release notes and the current known limits |
| [Release notes](releases/) | The text of each GitHub release |

The full API reference is served by the app at `/api/v1/docs`; the same schema is in
[api/openapi.json](api/openapi.json).

## Security

- [Security policy](../SECURITY.md): how to report a vulnerability privately, supported versions.
- [Threat model and security review](security/threat-model.md).

## For contributors

- [Contributing](../CONTRIBUTING.md): development setup, tests, lint, pull requests, adding a download client or
  media server.
- [Developer setup](DEV.md): toolchain, running the backend, frontend and mock servers.
- [Specification](SPEC.md): architecture, data model, migration policy, API stability promise.
- [Integrations](../backend/src/arrjanitor/integrations/README.md): the developers' support matrix and adapter
  details.
- [Container test scripts](../docker/dev/README.md): image build, smoke, upgrade and recovery tests.
- [Releasing](RELEASING.md): what a tag publishes, the steps for every release, withdrawing a bad release.
- [Release checklist](RELEASE_CHECKLIST.md).
