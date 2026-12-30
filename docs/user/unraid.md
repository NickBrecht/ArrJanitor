# Unraid template

The template is [`unraid/arrjanitor.xml`](../../unraid/arrjanitor.xml). Installing it is described in
[Install: Unraid](install.md#unraid). This page explains which image tag it follows, how updates reach you, and the
conventions the template is checked against.

## Which tag the template follows

Unraid offers an update only when the image behind the **same** tag changes. A template pinned to one version (for
example `:2.1.0`) would therefore never offer the next one. The template uses a moving tag instead:

| ArrJanitor version | Repository in the template | Marked Beta |
|---|---|---|
| Final release (2.1.0 and later) | `ghcr.io/nickbrecht/arrjanitor:latest` | no |
| Release candidate (`X.Y.Z-rc.N`) | `ghcr.io/nickbrecht/arrjanitor:rc` | yes (`<Beta>true</Beta>`) |

`:latest` is never given to a release candidate. `:rc` follows every release candidate and also moves to each final
release, so a container on `:rc` got 2.1.0 as well.

## Updates

- **On `:latest`** (the default): when a new version is published, the Docker tab shows *update ready* for ArrJanitor.
  Read the release notes in the [CHANGELOG](../../CHANGELOG.md) (also shown under *Changes* in the template), then
  apply the update. Database migrations run at the first start after a verified backup; see
  [Upgrading](upgrading.md).
- **Pinned to a version**: edit the container and set *Repository* to the version you want, for example
  `ghcr.io/nickbrecht/arrjanitor:2.1.0`. Unraid will not offer updates for a pinned tag. Pinning is also how
  you go back to an older version ([Upgrading: going back](upgrading.md#going-back-to-an-older-version)).
- **Installed while ArrJanitor was a release candidate:** Unraid keeps the *Repository* you installed with. On `:rc` you
  get final releases and every future test version. To get final releases only, change *Repository* once to
  `ghcr.io/nickbrecht/arrjanitor:latest`. The first candidates (2.0.0-rc.1 to rc.3) were pinned to their version and get
  no updates until you do.

Unraid's own template settings (port, `/config` path, PUID/PGID and so on) are kept when you change the tag.

## How the template is checked

`unraid/validate_template.py` checks the template in CI (and in `docker/dev/ci-lint.sh`); the release check
`docker/dev/release-check.sh` applies the tag rule above to every release tag. The conventions it enforces:

- Well-formed XML with root `<Container version="2">`. Every top-level element is one Unraid's Docker manager or
  Community Applications understands; v1-era and deprecated elements (`Date`, `Base`, `Description`, `Donate*`)
  are not used. `<Beta>` is a current element and is used for the pre-release channel.
- Required and non-empty: `Name`, `Repository`, `Registry`, `Network`, `Support`, `Project`, `Overview`,
  `Category`, `WebUI`, `TemplateURL`, `Icon`. No element appears twice except `Config` and `Screenshot`.
- `Repository` is lowercase. `:rc` needs `<Beta>true</Beta>`; `:latest` must not be Beta.
- Elements the Docker manager writes itself (`MyIP`, `PostArgs`, `CPUset`, `DateInstalled`, `Requires`) are left
  out rather than added empty.
- `Privileged` is false. Categories are from the Community Applications list. URLs (`Support`, `Project`,
  `TemplateURL`, `Registry`, `ReadMe`) are https; `Icon` and `Screenshot` are https links to PNG or JPG files.
- `Overview` is plain text of reasonable length.
- Each `Config` has the attributes `Name`, `Target`, `Default`, `Mode` (not for variables and labels),
  `Description`, `Type`, `Display`, `Required` and `Mask`. **The value lives in `Default`, and the element text is
  empty.** Ports have a numeric target and `tcp`/`udp`; paths an absolute target and `rw`/`ro`. No target is used
  twice. A required setting has a default. Variables whose name looks like a secret are masked.
- `WebUI` is `http://[IP]:[PORT:8484]/`, and port 8484 is one of the template's `Port` settings.

Run the check yourself with `python3 unraid/validate_template.py unraid/arrjanitor.xml`.
