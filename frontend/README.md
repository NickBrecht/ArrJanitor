# ArrJanitor frontend

React 19 + TypeScript + Vite. No UI framework, router or data library: a tiny history router
(`src/lib/router.tsx`), a fetch hook (`src/lib/useApi.ts`) and one stylesheet (`src/index.css`).
System fonts only, no CDNs: the app runs offline on a LAN.

Toolchain exports: see `docs/DEV.md` section 1.

```bash
npm run gen:api     # regenerate src/api/schema.d.ts from ../docs/api/openapi.json (never hand-edit it)
npm run dev         # real backend on 127.0.0.1:8484 (ARRJANITOR_BACKEND overrides)
npm run dev:mock    # every endpoint answered by the in-memory mock (no backend needed)
npm run dev:hybrid  # real backend; mock answers only 501/502/504 or when the backend is down
npm run build       # tsc -b && vite build -> dist/ (the mock is not bundled)
npm run lint        # oxlint
```

## Layout

| Path | What |
|---|---|
| `src/api/schema.d.ts` | generated from the OpenAPI contract |
| `src/api/types.ts` | aliases over the generated types (`Candidate = components['schemas']['CandidateOut']`, ...) |
| `src/api/client.ts` | fetch wrapper: JSON, `X-CSRF-Token` on POST/PUT/PATCH/DELETE, `ApiError` with field errors, 401 handler |
| `src/api/endpoints.ts` | one typed function per endpoint |
| `src/api/setup.ts` | picks the transport from `VITE_API_MOCK` (unset / `on` / `fallback`) |
| `src/mock/` | dev-only in-memory backend implementing the contract (lifecycle rules, CSRF, 409s, 422s) |
| `src/lib/` | router, contexts, hooks, formatting, enum wording (`labels.ts`) |
| `src/components/` | shell, dialogs (native `<dialog>`), toasts, form fields, states |
| `src/pages/` | one file per screen |

## Mock switches (URL query, mock modes only)

`?mock_auth=setup|login|in` (first-run, logged out, logged in), `?mock_mode=manual|auto`,
`?mock_latency=<ms>` (default 250), `?mock_empty=1` (empty lists), `?mock_fail=/dashboard`
(HTTP 500 for paths with that prefix), `?mock_plex=down` (Plex test/sync fails),
`?mock_indexed=1` (all clients' file lists indexed; by default qBittorrent is still indexing),
`?mock_noscheduler=1` (`next_run_at` null), `?mock_host=bad` (every request gets 400 `invalid_host`). The first-run setup token
in the mock is `mock-setup-token`. Mock state lives in memory and resets on reload.

## Conventions

- Secrets come back as `********`. Forms show "saved" and send nothing (or the mask) unless the user types a
  new value; changing a URL's origin requires the secret again (`secret_required`).
- Destructive actions always confirm; approving candidates states the bytes that will be deleted and needs a
  tick-box acknowledgement.
- Tables turn into cards below 760 px; the sidebar becomes a drawer below 900 px.
