## What and why

<!-- What does this change, and which problem does it solve? Link the issue if there is one. -->

## How it was tested

<!-- Commands you ran and their result. Every path that removes, pauses or labels a torrent needs a test,
including its dry-run behaviour. -->

## Checklist

- [ ] Tests added or updated; `uv run pytest -q` passes in `backend/`
- [ ] `uv run ruff check .` and `uv run ruff format --check .` are clean
- [ ] If the API changed: `scripts/export_openapi.py` re-run and `npm run gen:api` committed
- [ ] If the frontend changed: `npm run build`, `npm test` and `npm run lint` pass
- [ ] If the Dockerfile, shell scripts, workflow or Unraid template changed: `docker/dev/ci-lint.sh` passes
- [ ] User docs and CHANGELOG updated where behaviour changed
- [ ] No secrets, real hosts or real library data (titles, hashes, paths) in code, fixtures or screenshots
