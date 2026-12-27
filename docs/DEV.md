# Developer setup (VM, no sudo)

Everything installs into `~/.local/share/arrjanitor-toolchain` (tools, caches) or project-local dirs
(`backend/.venv`, `frontend/node_modules`). Nothing goes into system paths or `~/.cache`.

Toolchain used for development (2026-12-27):

| Tool | Version | Location |
|---|---|---|
| uv / uvx | 0.14.0 | `~/.local/share/arrjanitor-toolchain/bin/` |
| Node.js LTS (npm 11.21.3) | v26.15.1 | `~/.local/share/arrjanitor-toolchain/node` -> `node-v26.15.1-linux-x64` |
| Python | 3.13.5 (system) | `/usr/bin/python3.13` (uv never downloads Python) |

## 1. Environment (paste into every shell, or source a file you keep outside the repo)

```bash
export AJ_TOOLCHAIN="$HOME/.local/share/arrjanitor-toolchain"
export PATH="$AJ_TOOLCHAIN/bin:$AJ_TOOLCHAIN/node/bin:$PATH"
export UV_CACHE_DIR="$AJ_TOOLCHAIN/uv-cache"
export UV_PYTHON_DOWNLOADS=never
export UV_PYTHON=python3.13
export npm_config_cache="$AJ_TOOLCHAIN/npm-cache"
export npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false
```

Check: `uv --version` -> `uv 0.14.0`, `node --version` -> `v26.15.1`.

## 2. Backend

```bash
cd ~/arrjanitor/backend
uv sync                                   # creates backend/.venv from uv.lock (incl. dev group)
uv run pytest -q                          # all backend tests (unit + api; e2e when present)
uv run pytest -q tests/engine             # one layer's tests
uv run ruff check . && uv run ruff format --check .
uv run python scripts/export_openapi.py   # after ANY API change -> docs/api/openapi.json
uv run python scripts/export_openapi.py --check   # CI: fails if openapi.json is stale
```

Run the server (dev; never use /config on the VM):

```bash
cd ~/arrjanitor/backend
ARRJANITOR_CONFIG_DIR=$HOME/arrjanitor/dev-config ARRJANITOR_HOST=127.0.0.1 uv run python -m arrjanitor
# logs: stdout + dev-config/logs/arrjanitor.log; ARRJANITOR_SCHEDULER=false disables scheduled scans
# -> http://127.0.0.1:8484/api/v1/health   http://127.0.0.1:8484/api/v1/docs
```

Serve the built UI from the backend as production does:

```bash
ARRJANITOR_CONFIG_DIR=$HOME/arrjanitor/dev-config ARRJANITOR_HOST=127.0.0.1 \
  ARRJANITOR_STATIC_DIR=$HOME/arrjanitor/frontend/dist uv run python -m arrjanitor
```

`dev-config/` is git-ignored. Delete it to get a fresh first-run (setup screen) state.
First-run setup needs the one-time token printed as `Setup token: ...` in the log (also in
`dev-config/setup-token` until setup is done). Open the UI by IP or `localhost`; any other host name must be listed in
`ARRJANITOR_ALLOWED_HOSTS` (SPEC 8.6) or requests get 400 `invalid_host`.

Dependencies: keep `pyproject.toml` and `uv.lock` in one change (`uv add <pkg>`, then commit both). New runtime
dependencies need a reason in the pull request (licence, size, maintenance); image builds use `uv sync --frozen`.

## 3. Frontend

```bash
cd ~/arrjanitor/frontend
npm install           # or `npm ci` once package-lock.json is committed
npm run gen:api       # regenerate src/api/schema.d.ts from ../docs/api/openapi.json
npm run dev           # http://127.0.0.1:5173, proxies /api to http://127.0.0.1:8484 (ARRJANITOR_BACKEND overrides)
npm run build         # tsc -b && vite build -> frontend/dist
npm run lint          # oxlint
```

`gen:api` runs `openapi-typescript@7.13.0` through npx because it declares a TypeScript 5 peer dependency
and the scaffold uses TypeScript 7; installing it as a devDependency fails with ERESOLVE.

## 4. Mock servers (Integrations, M1)

Mocks live in `backend/mocks/arrjanitor_mocks` (on pytest's `pythonpath`; not shipped in the image).
Planned CLI, see SPEC section 9: `uv run python -m arrjanitor_mocks --scenario <file.json>`
(run from `backend/` with `PYTHONPATH=mocks`).

## 5. Verified on 2026-12-27

| Command | Result |
|---|---|
| `uv sync` | 31 packages resolved, venv created with system Python 3.13.5 |
| `uv run pytest -q` | phase 0: 17 passed; M1/M2 API: `uv run pytest -q tests/api` 61 passed (1 Starlette deprecation warning) |
| `uv run ruff check .` / `ruff format --check .` | clean |
| `uv run python scripts/export_openapi.py --check` | up to date |
| `uv run python -m arrjanitor` + `curl /api/v1/health` | `{"status":"ok","version":"2.0.0-rc.2"}` (DISPLAY_VERSION; package version 2.0.0rc2) |
| same with `ARRJANITOR_STATIC_DIR=../frontend/dist`, `curl /` and `/rules` | index.html served (SPA fallback) |
| `npm install`, `npm run gen:api`, `npm run build`, `npm run lint` | OK, 218 kB JS bundle, lint clean |
