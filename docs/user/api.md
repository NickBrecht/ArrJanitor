# API quick guide

Everything the web UI does goes through the REST API under `/api/v1`, so scripts can do it too. The full reference,
with every field and a "Try it out" button, is served by the app at `http://<host>:8484/api/v1/docs` (the same
OpenAPI document is in the repository as [docs/api/openapi.json](../api/openapi.json)).

## Authentication

Scripts send the API key in the `X-Api-Key` header, like Sonarr and Radarr. Create or replace the key in
**Settings > API key > Regenerate** (it is shown once). Requests with an API key need no CSRF token; the browser
session (cookie plus `X-CSRF-Token`) is for the UI.

```bash
export AJ=http://192.168.1.20:8484/api/v1
export KEY=your-api-key
curl -s -H "X-Api-Key: $KEY" "$AJ/system/status"
```

`GET /api/v1/health` needs no key (it is what the container healthcheck uses). A wrong key gets `401`, and the log
notes the rejected attempts with the client address (never the key). Treat the key like a password: it can approve
removals.

## The calls a script needs

**1. Start a scan** (or a dry run). Answers `202` with the run; `409` if a run is already in progress.

```bash
curl -s -X POST -H "X-Api-Key: $KEY" -H 'content-type: application/json' -d '{"dry_run": false}' "$AJ/runs"
```

**2. Wait for it to finish.** `status` is `running`, then `succeeded`, `partial` (a source could not be read; no
action ran) or `failed`; `stats` holds the counts.

```bash
curl -s -H "X-Api-Key: $KEY" "$AJ/runs/42"
```

**3. List candidates**, filtered by status (`waiting`, `eligible`, `pending_approval`, `done`, ...), client, rule,
tracker, `kind` (`superseded`, `unregistered`) or text; paged (`page`, `page_size`), answers `{"items": [...], "total":
N, ...}`.

```bash
curl -s -H "X-Api-Key: $KEY" "$AJ/candidates?status=pending_approval&page_size=100"
```

**4. Approve** (manual mode; in automatic mode only candidates with `requires_approval`; `409` otherwise), one or many.
Approving starts the action at once; the answer names the run that applies it (`apply_run_id`).

```bash
curl -s -X POST -H "X-Api-Key: $KEY" "$AJ/candidates/17/approve"
curl -s -X POST -H "X-Api-Key: $KEY" -H 'content-type: application/json' \
  -d '{"verb": "approve", "ids": [17, 18, 19]}' "$AJ/candidates/bulk"
```

With `"preview": true` the bulk call changes nothing and answers how many torrents, and how many bytes, would go
without and with their data (`approve_totals`). For a candidate of kind `unregistered` the single call takes
`{"delete_data": true}` or `false` to override what happens to its data.

Each candidate has a `summary`, one sentence saying what happened and what it waits for.

The other verbs are `skip`, `exclude`, `reset` and `cancel` (see [Modes and approvals](modes.md#approving)).

**Approve in advance.** A `waiting` candidate is refused (`409`) unless you say that you mean it:

```bash
curl -s -X POST -H "X-Api-Key: $KEY" -H 'content-type: application/json' \
  -d '{"in_advance": true}' "$AJ/candidates/17/approve"
```

The bulk call takes `in_advance`, too. `approval` in every candidate says what is possible now and why not;
`advance_approval` holds the expected date. `cancel` takes it back, and `"advance": "true"` as a list filter shows them.
The daily check is described by `daily_check` in `GET /dashboard`.

**Force a removal.** Two calls: ask what would happen, then confirm exactly that with the `token` from the answer (valid
for 10 minutes, once). There is no filter form, and at most 50 torrents.

```bash
curl -s -X POST -H "X-Api-Key: $KEY" -H 'content-type: application/json' \
  -d '{"items": [{"id": 17}]}' "$AJ/candidates/force/preview"
curl -s -X POST -H "X-Api-Key: $KEY" -H 'content-type: application/json' \
  -d '{"token": "..."}' "$AJ/candidates/force"
curl -s -H "X-Api-Key: $KEY" "$AJ/candidates/force/3"
```

Read `items`, `warnings` and `refused` of the preview before you confirm. The second call answers `202` and starts a
fresh scan; poll the third one until `status` is `done`, `refused` (nothing was removed, `preview` shows the new
situation) or `failed`. An item can carry `"whole_group": true` (all torrents that share its data) and `"delete_data":
false`.

**5. Read what happened**: the audit log, newest first, filtered by `run_id`, `event`, `hash`, time range or data
group. Dry runs are included; leave them out with `include_dry_run=false`.

```bash
curl -s -H "X-Api-Key: $KEY" "$AJ/audit?run_id=42"
```

The dashboard numbers (reclaimable space, counts per status, last run, file-list indexing) are one call:
`GET /api/v1/dashboard`. Settings are `GET` / `PATCH /api/v1/settings`, for example
`{"mode": "manual"}` or `{"scheduler_enabled": false}`.

## Prowlarr, rare torrents, logging

`GET /unregistered/would-remove` is the record of "Show only": every torrent that automatic mode would have removed,
with `outcome` and `totals`; `wrong` counts the ones that work again. Candidates carry `listing` (what was found on the
tracker's site), `seeders` and `rare`; the list takes `rare=true` and `would_remove=true`. `/prowlarr` and `/logging`
hold the settings.

## Errors

Errors are JSON: `{"error": {"code": "...", "message": "...", "details": {...}}}` with the HTTP status (`401`
missing or wrong key, `404`, `409` not allowed in this state, `422` invalid input, `429` too many failed logins).
Secrets are masked in every response: API keys and passwords of your services are never returned.

## Compatibility

Within `/api/v1` changes are additive (new fields and endpoints); breaking changes would go to `/api/v2`. Release
candidates may still change, and such changes are listed in the [CHANGELOG](../../CHANGELOG.md).
