# Releasing ArrJanitor

This page covers how a version becomes a git tag, an image on `ghcr.io/nickbrecht/arrjanitor`, and a GitHub Release.
It is in four parts:

- [what CI does for each kind of tag](#what-a-tag-publishes);
- [the one-time steps the owner clicks in GitHub](#one-time-steps);
- [the steps for every release](#every-release);
- [going from a release candidate to 2.0.0](#from-a-release-candidate-to-200), and
  [withdrawing a bad release](#withdrawing-a-bad-release-yanking).

CI is `.github/workflows/ci.yml`. Pushing a tag is the only thing that publishes anything. Branch pushes and pull
requests build the image but never push it.

## What a tag publishes

Tags are `v` + SemVer: `v2.0.0-rc.5`, `v2.0.0`, `v2.0.1`, `v2.1.0-beta.1`. Release candidates are `-rc.N`, with N
counting up from 1. The version in the files is the same without the `v` (the Python package uses PEP 440:
`2.0.0rc5`). A tag is never reused once anything was published from it.

A `v*` tag runs every job from a branch push, and then also:

1. **`packaging`**: `docker/dev/release-check.sh <tag>` fails the run unless the tag equals the version in every
   version file (list below), CHANGELOG has a `## <version> - <date>` section, and the Unraid template has a
   `<Changes>` entry and the right channel (`:rc` + `<Beta>true</Beta>` for a release candidate, `:latest` without
   Beta for a final release).
2. **`image`**: builds linux/amd64 and linux/arm64, runs the smoke test on amd64, then logs in to ghcr.io with the
   workflow's `GITHUB_TOKEN` and pushes. This job is the only one with `packages: write`. Tags pushed:

   | Git tag | Image tags |
   |---|---|
   | `v2.0.0-rc.5` | `2.0.0-rc.5`, `rc`, `sha-<short commit>` |
   | `v2.1.0-beta.1` (alpha/beta) | `2.1.0-beta.1`, `sha-<short commit>` |
   | `v2.0.0` (final) | `2.0.0`, `2.0`, `2`, `latest`, `rc`, `sha-<short commit>` |

   - **A pre-release never moves `latest`, `2` or `2.0`.**
   - `rc` follows every release candidate and every final release. Unraid only offers an update when the digest
     behind the **same** tag changes, so a template pinned to `:2.0.0-rc.4` would never offer rc.5. `rc` also
     moves on a final release, so containers on `:rc` land on 2.0.0 instead of staying on the last candidate.
   - Moving tags follow the most recently **pushed** tag. Release in order: a `v2.0.1` pushed after `v2.1.0-rc.1`
     moves `rc` back to 2.0.1.

   The image carries:
   - OCI labels, and annotations on the index and on each platform manifest: title, description, licence MIT,
     source and url `https://github.com/NickBrecht/ArrJanitor`, version, revision (commit) and created;
   - a provenance attestation (`mode=max`) and an SBOM.

   The run summary shows the index digest and the exact `verify-published.sh` command.
3. **`release`** (`contents: write` on this job only): creates a **draft** GitHub Release named
   `ArrJanitor <version>`.
   - The notes come from `docs/releases/<version>.md` if it exists, else from the CHANGELOG section. The image tag
     and digest are appended.
   - A `-rc`/`-beta`/`-alpha` tag is marked pre-release and not latest; a final tag is marked latest.
   - If a release for the tag already exists (for example one made by hand), nothing changes.
   - Publishing the draft is manual.

Preview the notes locally with `docker/dev/release-notes.sh 2.0.0-rc.5`.

Concurrency: runs on a tag are never cancelled. A branch push and a tag push of the same commit run side by side;
only the tag run pushes.

## One-time steps

Do these in the GitHub web UI as the repository owner. Each one is needed once, not per release.

1. **Repository description** (shown on the repo page and in search; the image labels no longer depend on it).
   - Repo page: gear icon next to **About** (right column).
   - **Description**: `Removes superseded Sonarr/Radarr torrents once private-tracker seeding rules allow it.`
   - **Topics**: `sonarr radarr deluge qbittorrent transmission unraid torrent`. **Save changes**.
   - The current text is the 2020 one: "A python script designed to clean up Radarr/Sonarr downloads in Deluge."
2. **Actions allowed** (already true if CI ran on `v2`).
   - **Settings** -> **Actions** -> **General** -> *Actions permissions*: "Allow all actions and reusable
     workflows", or "Allow NickBrecht, and select non-NickBrecht, actions" with these listed: `actions/*`,
     `docker/*`, `astral-sh/setup-uv@*`.
   - *Workflow permissions* can stay "Read repository contents and packages permissions": each job asks for what
     it needs.
3. **Merge `v2` into `master`.** `v2` descends from `master` (`f833fbc`), so this is a fast-forward:
   `git checkout master && git merge --ff-only v2 && git push origin master`. `master` is already the default
   branch, and the Unraid `TemplateURL`/`Icon`/`Screenshot` URLs point at it.
4. **First tag** (see [Every release](#every-release)). The first push creates the package
   `ghcr.io/nickbrecht/arrjanitor`, linked to this repository (pushed by its workflow, with
   `org.opencontainers.image.source` set). New packages are **private**: an anonymous pull is refused, and
   `docker/dev/verify-published.sh` says "anonymous pull ... DENIED".
5. **Make the package public**, after the first tag's `image` job has passed.
   - Your profile (avatar, top right) -> **Your profile** -> **Packages** tab -> **arrjanitor**. Or the repo page,
     right column **Packages** -> **arrjanitor**.
   - **Package settings** (right column, bottom).
   - *Danger Zone* -> **Change visibility** -> **Public**. Type `arrjanitor` to confirm -> **I understand the
     consequences, change package visibility**.
   - GitHub does not let a public package be made private again.
6. **Check the package's repository link and access**, on the same *Package settings* page.
   - The package page shows "ArrJanitor" under its name. If it shows **Connect Repository** instead, click it and
     pick `NickBrecht/ArrJanitor`.
   - *Manage Actions access*: `ArrJanitor` is listed with role **Write**. If it is missing: **Add Repository** ->
     `ArrJanitor` -> role **Write**.
   - *Inherit access from source repository* can stay ticked.
   - If the first push failed with `403 ... permission_denied: write_package`, a package of that name already
     existed and was not created by this repository. Add the repository with Write as above, then re-run the
     failed run: **Actions** -> the tag's run -> **Re-run failed jobs**.
7. **Optional: protect release tags.**
   - **Settings** -> **Rules** -> **Rulesets** -> **New ruleset** -> **New tag ruleset**.
   - Name `release tags`, *Enforcement* **Active**, *Target tags* -> **Add target** -> **Include by pattern** `v*`.
   - Tick **Restrict updates** and **Restrict deletions**.
   - *Bypass list*: **Add bypass** -> **Repository admin**, so you can still delete an unpublished tag. **Create**.
8. **Leave "immutable releases" off** for now (**Settings** -> **General** -> *Releases*). Withdrawing a release
   candidate below edits and may delete releases.

## Every release

1. **Bump the version** to `X.Y.Z[-rc.N]` in every file that `docker/dev/release-check.sh` checks:
   - `backend/src/arrjanitor/__init__.py`: `DISPLAY_VERSION` (SemVer) and `__version__` (PEP 440);
   - `backend/pyproject.toml`, then `uv lock` (updates `backend/uv.lock`);
   - `frontend/package.json`, then `npm install --package-lock-only` (updates `frontend/package-lock.json`);
   - `docs/api/openapi.json`: `uv run python scripts/export_openapi.py` in `backend/`;
   - `CHANGELOG.md`: a `## X.Y.Z[-rc.N] - YYYY-MM-DD` section;
   - `unraid/arrjanitor.xml`: a `### X.Y.Z[-rc.N] (YYYY-MM-DD)` entry at the top of `<Changes>`, and the channel
     (`:rc` + `<Beta>true</Beta>` while only release candidates exist);
   - optional: `docs/releases/X.Y.Z[-rc.N].md`, the release notes, with a verified / not verified block;
   - also the mock server's version string, and the docs that name the tag.
2. **Check locally:**
   - `docker/dev/release-check.sh vX.Y.Z[-rc.N]`;
   - `docker/dev/ci-lint.sh` (same shellcheck/hadolint versions as CI);
   - the backend and frontend tests.
3. **Merge** the release commit to `master` (fast-forward) and push. Wait for CI on `master` to pass.
4. **Tag that commit** and push the tag:
   ```bash
   git tag -a v2.0.0-rc.5 -m "ArrJanitor 2.0.0-rc.5" <commit on master>
   git push origin v2.0.0-rc.5
   ```
5. **Wait for the tag's run.** The `image` job's summary shows the index digest.
6. **Verify what was published,** anonymously, as a user gets it:
   ```bash
   docker/dev/verify-published.sh 2.0.0-rc.5 sha256:<index digest from the run summary>
   ```
   The script checks:
   - the tag resolves without a login, and both platforms are in the index;
   - the labels and annotations on the index and on both platforms;
   - the moving tags (`rc` = this candidate; `latest`/`2`/`2.0` not);
   - it pulls by digest and runs `docker/smoke-test.sh`, and `/api/v1/health` must report the version.

   Exit 2 means the image cannot be fetched (not published, or the package is still private: one-time step 5).
7. **Publish the draft release:** **Releases** (repo page, right column) -> the draft `ArrJanitor X.Y.Z[-rc.N]` ->
   pencil icon (**Edit**). Check the notes and that *Set as a pre-release* is ticked for an rc. Then **Publish
   release**.

### Verifying an image by digest

The digest of the multi-arch index identifies the release exactly. Tags can move, digests cannot.

```bash
docker buildx imagetools inspect ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.5        # "Digest:" = index digest
docker pull ghcr.io/nickbrecht/arrjanitor@sha256:<index digest>                     # pull exactly that image
docker buildx imagetools inspect ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.5 --format '{{json .Provenance}}'
docker buildx imagetools inspect ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.5 --format '{{json .SBOM}}'
```

- The digest must equal the one in the tag run's summary, and the one appended to the GitHub Release notes.
- The provenance names the repository, the workflow, the commit (`org.opencontainers.image.revision`) and the build
  arguments.

## From a release candidate to 2.0.0

The final release is the last release candidate that had no open defects, rebuilt with the version changed. Make
no code changes between that rc and the final tag.

1. Bump every version file to `2.0.0` (PEP 440 `2.0.0`). Add a `## 2.0.0 - <date>` CHANGELOG section summarising
   2.0.0 against the 2020 script, plus anything since the last rc. Write `docs/releases/2.0.0.md`.
2. Unraid template:
   - `<Repository>ghcr.io/nickbrecht/arrjanitor:latest</Repository>`;
   - remove `<Beta>true</Beta>`;
   - add a `### 2.0.0 (<date>)` `<Changes>` entry.

   `release-check.sh` and `validate_template.py` refuse a final version that is still on `:rc`, or that is `:latest`
   with Beta.
3. Docs that name `:2.0.0-rc.N` (README, `docs/user/install.md`) switch to `:latest`, or to `:2.0.0` for pinning.
4. Steps 2 to 7 of [Every release](#every-release) with tag `v2.0.0`.
   - CI pushes `2.0.0`, `2.0`, `2`, `latest` and `rc`.
   - The draft release is not a pre-release and is marked latest.
   - `verify-published.sh 2.0.0 <digest>` checks that `latest`, `2`, `2.0` and `rc` all point at it.
5. Unraid containers installed from the rc template keep `:rc` (Unraid never rewrites an installed template). They
   get 2.0.0 because `rc` moved. The 2.0.0 release notes should tell those users to change *Repository* to
   `:latest`, so they leave the candidate channel.

## Withdrawing a bad release (yanking)

Users may already have pulled the image. Prefer publishing a fixed next version over deleting anything.

1. **Release:** open it -> **Edit**. Put `**Withdrawn:** <reason>; use <good version>.` at the top. For a final
   release, untick *Set as the latest release* if a newer good one exists. Delete the release only if it was never
   published (still a draft).
2. **Moving tags** (`rc`, and for a final release `latest`/`2`/`2.0`) must point at the last good release.
   - **Re-run the good tag's workflow:** **Actions** -> the run for `v<good>` -> **Re-run all jobs**. It rebuilds
     and pushes that tag's image tags again. The content is the same, but the digest changes, because the created
     timestamp changes.
   - Or **re-point without rebuilding**, from a machine logged in to ghcr.io with a token that has
     `write:packages`:
     ```bash
     docker buildx imagetools create -t ghcr.io/nickbrecht/arrjanitor:rc ghcr.io/nickbrecht/arrjanitor@sha256:<good index digest>
     ```
     Repeat for `latest`, `2` and `2.0` if they moved.
3. **Image version:** keep it, so that installs pinned to it keep working. Delete it only if it is harmful (for
   example it damages data). Package page -> **View and manage all versions** (right column) -> the version with
   that digest -> **...** -> **Delete version**. This removes every tag on that digest (including `sha-...`).
   `docker pull ...:<bad tag>` then fails.
4. **Git tag:** a tag from which an image or release was published stays. The fix gets the next version number.
   - If the run failed **before** the `image` job pushed anything, and no release was published, the tag may be
     deleted and pushed again on the fixed commit:
     `git push --delete origin vX.Y.Z-rc.N && git tag -d vX.Y.Z-rc.N`.
     With the optional tag ruleset this needs the admin bypass.
5. Add a line to CHANGELOG under the withdrawn version saying why.
