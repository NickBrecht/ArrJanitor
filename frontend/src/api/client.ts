// Thin fetch wrapper: JSON, CSRF header, uniform errors (SPEC 8.1/8.2).
// The transport is swappable so a dev-only mock can answer instead of the backend (see src/mock/).
import type { ErrorCode, ErrorResponse } from './types'

export const API_BASE = '/api/v1'

export interface RawRequest {
  method: string
  path: string // relative to API_BASE, without query string
  query: URLSearchParams
  body?: unknown
  headers: Record<string, string>
}

export interface RawResponse {
  status: number
  body: unknown
}

export type Transport = (req: RawRequest) => Promise<RawResponse>

export class ApiError extends Error {
  readonly status: number
  readonly code: ErrorCode | 'network_error'
  readonly details: unknown

  constructor(status: number, code: ApiError['code'], message: string, details: unknown = null) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }

  /** Field-level messages from a 422 validation_error, keyed by the last `loc` element. */
  fieldErrors(): Record<string, string> {
    const out: Record<string, string> = {}
    if ((this.code !== 'validation_error' && this.code !== 'secret_required') || !Array.isArray(this.details)) return out
    for (const d of this.details as { loc?: unknown[]; msg?: string }[]) {
      const key = d.loc && d.loc.length ? String(d.loc[d.loc.length - 1]) : '_'
      if (!out[key]) out[key] = d.msg ?? 'Invalid value'
    }
    return out
  }
}

export const fetchTransport: Transport = async (req) => {
  const qs = req.query.toString()
  const init: RequestInit = {
    method: req.method,
    headers: { Accept: 'application/json', ...req.headers },
    credentials: 'same-origin',
  }
  if (req.body !== undefined) {
    init.body = JSON.stringify(req.body)
    ;(init.headers as Record<string, string>)['Content-Type'] = 'application/json'
  }
  let res: Response
  try {
    res = await fetch(`${API_BASE}${req.path}${qs ? `?${qs}` : ''}`, init)
  } catch {
    throw new ApiError(0, 'network_error', 'Cannot reach the ArrJanitor server. Check that it is running.')
  }
  let body: unknown = null
  if (res.status !== 204) {
    const text = await res.text()
    if (text) {
      try {
        body = JSON.parse(text)
      } catch {
        body = null
      }
    }
  }
  return { status: res.status, body }
}

let transport: Transport = fetchTransport
let csrfToken: string | null = null
let unauthorizedHandler: ((code: ErrorCode) => void) | null = null

export function setTransport(t: Transport) {
  transport = t
}
export function setCsrfToken(token: string | null | undefined) {
  csrfToken = token ?? null
}
/** Called when any request comes back 401 (session expired or setup required). */
export function onUnauthorized(handler: ((code: ErrorCode) => void) | null) {
  unauthorizedHandler = handler
}

export type QueryValue = string | number | boolean | null | undefined | (string | number)[]

export function buildQuery(q?: Record<string, QueryValue>): URLSearchParams {
  const p = new URLSearchParams()
  if (!q) return p
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === '') continue
    if (Array.isArray(v)) v.forEach((x) => p.append(k, String(x)))
    else p.set(k, String(v))
  }
  return p
}

export const invalidHostHelp = (host: string = window.location.hostname) =>
  `ArrJanitor refused the host name "${host}" you opened it with. ` +
  'Open it by IP address or localhost instead, or add this host name to the ARRJANITOR_ALLOWED_HOSTS container variable ' +
  '(comma separated, e.g. tower.local,aj.example.org) and restart the container. This check protects against DNS rebinding.'

/** Server messages that need a plain-language replacement in the UI. */
export function friendlyMessage(code: string | undefined, message: string | undefined): string | undefined {
  if (code === 'invalid_host') return invalidHostHelp()
  return message
}

const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export async function request<T>(
  method: string,
  path: string,
  opts: { query?: Record<string, QueryValue>; body?: unknown; silent401?: boolean } = {},
): Promise<T> {
  const headers: Record<string, string> = {}
  if (MUTATING.has(method) && csrfToken) headers['X-CSRF-Token'] = csrfToken
  const res = await transport({ method, path, query: buildQuery(opts.query), body: opts.body, headers })
  if (res.status >= 200 && res.status < 300) return res.body as T
  const err = (res.body as ErrorResponse | null)?.error
  const apiErr = new ApiError(
    res.status,
    err?.code ?? (res.status === 401 ? 'unauthorized' : 'internal_error'),
    friendlyMessage(err?.code, err?.message) ?? `Request failed (HTTP ${res.status})`,
    err?.details ?? null,
  )
  if (res.status === 401 && !opts.silent401 && unauthorizedHandler) unauthorizedHandler(apiErr.code as ErrorCode)
  throw apiErr
}
