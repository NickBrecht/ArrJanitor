# Contributing

Thanks for helping. ArrJanitor can delete data, so it is built on one rule above all others: **every path that
removes, pauses or labels a torrent must be dry-run-able and tested.** Pull requests that add destructive
behaviour without a test are not merged.

Before a large change, please open an issue first so we can agree on the approach.

## Development setup

Prerequisites:

| Tool | Version |
|---|---|
| Python | 3.12 or newer (CI and the image use 3.13) |
| [uv](https://docs.astral.sh/uv/) | 0.14 |
| Node.js | 24 or newer (CI uses 26) |
| Docker | only for building and testing the image |

Backend (`backend/`):

```bash
cd backend
uv sync                      # creates backend/.venv from uv.lock, including the dev tools
uv run pytest -q             # all tests: unit, API, integrations and end-to-end against mock servers
uv run pytest -q tests/engine          # one area
uv run pytest -q -m e2e tests/e2e      # only the end-to-end tests
uv run ruff check . && uv run ruff format --check .
```

Run the server locally (keep the config directory outside `/config`):

```bash
ARRJANITOR_CONFIG_DIR=$PWD/../dev-config ARRJANITOR_HOST=127.0.0.1 uv run python -m arrjanitor
# http://127.0.0.1:8484, API docs at /api/v1/docs; the setup token is printed in the log
```

Frontend (`frontend/`):

```bash
cd frontend
npm ci
npm run dev:mock      # UI with built-in mock data, no backend needed
npm run dev           # UI against a backend on http://127.0.0.1:8484
npm run build && npm test && npm run lint
```

More detail, including serving the built UI from the backend: [docs/DEV.md](docs/DEV.md). (That page describes the
maintainer's own toolchain paths; any installation of the versions above works.)

### Mock servers

All tests run against mock Sonarr, Radarr, Deluge, qBittorrent, Transmission and Plex servers in
`backend/mocks/arrjanitor_mocks`. They are on pytest's path and are not shipped in the image. **Tests never talk to
real services**, and fixtures must not contain real data: use invented titles, hashes, hosts and paths. If you
capture a response from a real installation to improve a mock, sanitize it first.

### API changes

The API schema is committed. After any change to the API:

```bash
cd backend && uv run python scripts/export_openapi.py      # writes docs/api/openapi.json
cd ../frontend && npm run gen:api                          # regenerates src/api/schema.d.ts
```

CI fails if either file is stale (`export_openapi.py --check`). Changes inside `/api/v1` must be additive; see
[docs/SPEC.md](docs/SPEC.md) section 8.

### Database changes

Schema changes go through an Alembic migration in `backend/src/arrjanitor/db/migrations`. Each migration step must
work as one transaction; the tests check this. See SPEC section 3 for the migration policy.

### Container, scripts and template

```bash
docker build -t arrjanitor:local .
docker/smoke-test.sh arrjanitor:local
docker/dev/ci-lint.sh        # shellcheck 0.9.0, hadolint 2.17.0, actionlint, Unraid template check
```

`ci-lint.sh` runs the same lint steps as CI with the same tool versions; point it at your binaries with
`SHELLCHECK=`, `HADOLINT=` and `ACTIONLINT=`. Upgrade and recovery test scripts are described in
[docker/dev/README.md](docker/dev/README.md).

## Commits and pull requests

- Keep pull requests small and focused on one thing. Explain what changes for users and why.
- Include tests. For anything that acts on a torrent: the action itself, its dry run, and the case where it must
  **not** act.
- Run the backend tests, ruff, and (if touched) the frontend checks and `docker/dev/ci-lint.sh` before pushing.
- Change `pyproject.toml` and `uv.lock` together (`uv add <package>`). New runtime dependencies need a reason
  (licence, size, maintenance) in the pull request.
- Update the user docs in `docs/user/` and add a line to the CHANGELOG when behaviour changes.
- Never commit secrets, real host names or addresses, or real library data (titles, hashes, paths), including in
  screenshots.
- Write commit messages in the imperative ("Add Transmission label support"), with a short body when the reason is
  not obvious.

## Adding a download client

1. Add the kind to `ClientKind` in `backend/src/arrjanitor/contracts/models.py`.
2. Write the adapter in `backend/src/arrjanitor/integrations/clients/<name>.py`, based on `AdapterBase`
   (`clients/base.py`). It must implement the `DownloadClientAdapter` protocol in `contracts/download_client.py`:
   `kind`, `capabilities`, `test_connection`, `list_torrents`, `fetch_files`, `remove(delete_data=...)`, `pause`,
   `add_tag` and `close`. Writes act on exactly one torrent hash and must never accept client wildcards.
3. Register it in `backend/src/arrjanitor/integrations/factory.py` (`make_download_client`).
4. Add a mock server in `backend/mocks/arrjanitor_mocks/<name>_app.py` and adapter tests in
   `backend/tests/integrations/`. Add the client to the end-to-end scenarios where the other clients appear.
5. Give every Test failure a clear message in `integrations/diagnose.py` style, ending with its bracketed code.
6. Document it in `backend/src/arrjanitor/integrations/README.md` and `docs/user/support-matrix.md`. Keep the Test
   message table word for word the same in both. State honestly what was verified against a real instance.
7. Frontend: add the label in `frontend/src/lib/labels.ts` and the form fields in `frontend/src/pages/Sources.tsx`,
   and add mock fixtures. Regenerate the OpenAPI schema and `schema.d.ts`.

## Adding a media server

Same pattern: add a `MediaServerKind` in `contracts/models.py`, implement the `MediaServerClient` protocol from
`contracts/media_server.py` (`kind`, `test_connection`, `list_files`, `close`) in
`integrations/media/<name>.py` (Plex in `integrations/media/plex.py` is the example), register it in
`make_media_server_client`, and add a mock, tests, docs and the frontend form as above. A media server listing must be
all-or-nothing: a listing that cannot be read completely fails the scan instead of returning a partial list.

## Security

Please do not report vulnerabilities in public issues; see [SECURITY.md](SECURITY.md).

## Licence

By contributing you agree that your contribution is licensed under the [MIT licence](LICENSE).
