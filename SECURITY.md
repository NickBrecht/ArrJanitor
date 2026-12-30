# Security policy

ArrJanitor holds the API keys of your Sonarr and Radarr instances and the credentials of your download clients, and
it can ask those clients to delete data. Security reports are welcome and taken seriously.

## Reporting a vulnerability

Please report vulnerabilities **privately** through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability** (GitHub private vulnerability reporting). Do not open a public issue for a
vulnerability.

Include the version (shown at the bottom of the sidebar, or `GET /api/v1/system/status`), how you run it (Docker,
Unraid, reverse proxy) and the steps to reproduce. Never include real API keys, passwords, Plex tokens or tracker
passkeys; mask them.

This is a hobby project maintained in spare time, so there is no guaranteed response time. You will get an answer
in the advisory, and a fix is released as soon as it is ready. Credit is given in the advisory and the CHANGELOG
unless you prefer otherwise.

## Supported versions

| Version | Supported |
|---|---|
| Latest 2.x release or release candidate | yes |
| Release candidates of an older version | no, please upgrade |
| The 2020 script in `legacy/` | no |

## Design and known limits

How ArrJanitor protects credentials, sessions and the host, and what is out of scope, is described in the
[threat model](docs/security/threat-model.md). In short: it is meant for a LAN. Do not expose it to the internet
without a VPN or a reverse proxy with its own authentication.
