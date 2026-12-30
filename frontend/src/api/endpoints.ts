// One typed function per endpoint in docs/api/openapi.json (SPEC 8.3).
import { request, type QueryValue } from './client'
import type * as T from './types'

const get = <R>(path: string, query?: Record<string, QueryValue>) => request<R>('GET', path, { query })
const post = <R>(path: string, body?: unknown) => request<R>('POST', path, { body })
const patch = <R>(path: string, body: unknown) => request<R>('PATCH', path, { body })
const put = <R>(path: string, body: unknown) => request<R>('PUT', path, { body })
const del = (path: string) => request<null>('DELETE', path)

export interface CandidateQuery {
  page?: number
  page_size?: number
  status?: T.CandidateStatus[]
  client_id?: number
  rule_id?: number
  tracker_host?: string
  /** torrent name, media title or hash prefix */
  q?: string
  sort?: T.CandidateSort
  order?: T.SortOrder
  /** true: only cross-seeds (SPEC 5.6); false: only torrents Sonarr/Radarr grabbed */
  cross_seed?: boolean
  /** superseded | unregistered (SPEC 5.7) */
  kind?: T.CandidateKind
  /** true: only candidates approved in advance (SPEC 6.7) */
  advance?: boolean
  /** few seeders, or an unknown number (SPEC 6.9) */
  rare?: boolean
  /** true: automatic mode would remove it without asking (SPEC 5.10) */
  would_remove?: boolean
}
export interface AuditQuery {
  page?: number
  page_size?: number
  event?: T.AuditEvent[]
  run_id?: number
  hash?: string
  since?: string
  until?: string
  include_dry_run?: boolean
  /** data group id (SPEC 5.6 X10) */
  group?: string
}
export interface TorrentQuery {
  page?: number
  page_size?: number
  client_id?: number
  superseded?: boolean
  arr_only?: boolean
  hash?: string
  /** headline reason, e.g. still_in_media_server (kept by a media server) */
  reason?: T.ReasonCode
  q?: string
  /** true: only cross-seeds matched to arr-grabbed torrents (SPEC 5.6); false: the others */
  cross_seed?: boolean
}

export const api = {
  health: () => get<T.Health>('/health'),
  systemStatus: () => get<T.SystemStatus>('/system/status'),

  auth: {
    state: () => request<T.AuthState>('GET', '/auth/state', { silent401: true }),
    setup: (setup_token: string, username: string, password: string) =>
      request<T.Session>('POST', '/auth/setup', { body: { setup_token, username, password }, silent401: true }),
    login: (username: string, password: string) =>
      request<T.Session>('POST', '/auth/login', { body: { username, password }, silent401: true }),
    logout: () => request<null>('POST', '/auth/logout', { silent401: true }),
    changePassword: (current_password: string, new_password: string) =>
      request<null>('PUT', '/auth/password', { body: { current_password, new_password } }),
  },

  settings: {
    get: () => get<T.Settings>('/settings'),
    update: (body: T.SettingsPatch) => patch<T.Settings>('/settings', body),
    regenerateApiKey: () => post<{ api_key: string }>('/settings/api-key/regenerate'),
  },

  instances: {
    list: () => get<T.Instance[]>('/instances'),
    create: (body: T.InstanceIn) => post<T.Instance>('/instances', body),
    update: (id: number, body: T.InstancePatch) => patch<T.Instance>(`/instances/${id}`, body),
    remove: (id: number) => del(`/instances/${id}`),
    test: (body: T.InstanceTestIn) => post<T.TestResult>('/instances/test', body),
    testSaved: (id: number) => post<T.TestResult>(`/instances/${id}/test`),
  },

  clients: {
    list: () => get<T.Client[]>('/download-clients'),
    create: (body: T.ClientIn) => post<T.Client>('/download-clients', body),
    update: (id: number, body: T.ClientPatch) => patch<T.Client>(`/download-clients/${id}`, body),
    remove: (id: number) => del(`/download-clients/${id}`),
    test: (body: T.ClientTestIn) => post<T.TestResult>('/download-clients/test', body),
    testSaved: (id: number) => post<T.TestResult>(`/download-clients/${id}/test`),
    /** SPEC 4.6 L3: `listed` repeats the count shown; 409 when it changed */
    acceptList: (id: number, listed: number) => post<T.Client>(`/download-clients/${id}/accept-list`, { listed }),
  },

  mediaServers: {
    list: () => get<T.MediaServer[]>('/media-servers'),
    create: (body: T.MediaServerIn) => post<T.MediaServer>('/media-servers', body),
    update: (id: number, body: T.MediaServerPatch) => patch<T.MediaServer>(`/media-servers/${id}`, body),
    remove: (id: number) => del(`/media-servers/${id}`),
    test: (body: T.MediaServerTestIn) => post<T.TestResult>('/media-servers/test', body),
    testSaved: (id: number) => post<T.TestResult>(`/media-servers/${id}/test`),
  },

  rules: {
    list: () => get<T.Rule[]>('/rules'),
    create: (body: T.RuleIn) => post<T.Rule>('/rules', body),
    update: (id: number, body: T.RulePatch) => patch<T.Rule>(`/rules/${id}`, body),
    remove: (id: number) => del(`/rules/${id}`),
  },

  exclusions: {
    list: () => get<T.Exclusion[]>('/exclusions'),
    create: (body: T.ExclusionIn) => post<T.Exclusion>('/exclusions', body),
    remove: (id: number) => del(`/exclusions/${id}`),
  },

  runs: {
    list: (q: { page?: number; page_size?: number; status?: T.RunStatus } = {}) =>
      get<T.Page<T.Run>>('/runs', { ...q }),
    get: (id: number) => get<T.Run>(`/runs/${id}`),
    start: (dry_run: boolean) => post<T.Run>('/runs', { dry_run }),
  },

  torrents: {
    list: (q: TorrentQuery = {}) => get<T.Page<T.Torrent>>('/torrents', { ...q }),
  },

  candidates: {
    list: (q: CandidateQuery = {}) => get<T.Page<T.Candidate>>('/candidates', { ...q }),
    get: (id: number) => get<T.Candidate>(`/candidates/${id}`),
    /** Only for approve. deleteData: unregistered torrents (SPEC 5.7 U7), omitted = the default shown. inAdvance: a
     * torrent that still waits; the daily check removes it once it is ready (SPEC 6.7). */
    act: (id: number, verb: T.CandidateVerb, opts: { deleteData?: boolean; inAdvance?: boolean } = {}) =>
      post<T.CandidateActionOut>(
        `/candidates/${id}/${verb}`,
        opts.deleteData === undefined && !opts.inAdvance ? undefined : { ...(opts.deleteData === undefined ? {} : { delete_data: opts.deleteData }), ...(opts.inAdvance ? { in_advance: true } : {}) },
      ),
    /** preview: changes nothing, answers what approving these ids would do */
    bulk: (ids: number[], verb: T.CandidateVerb, opts: { preview?: boolean; inAdvance?: boolean } = {}) =>
      post<T.CandidateBulkOut>('/candidates/bulk', { ids, verb, preview: opts.preview ?? false, in_advance: opts.inAdvance ?? false }),
    /** SPEC 6.8: remove named torrents ahead of time. The preview changes nothing; its token confirms exactly it, once. */
    forcePreview: (items: T.ForceItemIn[]) => post<T.ForcePreview>('/candidates/force/preview', { items }),
    force: (token: string) => post<T.Force>('/candidates/force', { token }),
    forceStatus: (id: number) => get<T.Force>(`/candidates/force/${id}`),
  },

  /** SPEC 5.7: torrents their tracker has deleted */
  unregistered: {
    messages: () => get<T.TrackerMessage[]>('/unregistered/messages'),
    marks: () => get<T.MessageMark[]>('/unregistered/marks'),
    mark: (body: T.MessageMarkIn) => post<T.MessageMark>('/unregistered/marks', body),
    unmark: (id: number) => del(`/unregistered/marks/${id}`),
    trackers: () => get<T.TrackerHealth[]>('/unregistered/trackers'),
    /** every torrent that automatic removal would have removed, and what became of it (SPEC 5.10); wrong ones first */
    history: (page: number, page_size: number) => get<T.WouldRemovePage>('/unregistered/would-remove', { page, page_size }),
    releaseHold: (tracker_host: string) => post<{ released: number }>('/unregistered/holds/release', { tracker_host }),
  },

  /** SPEC 5.9: a second opinion on torrents that their tracker says it deleted */
  prowlarr: {
    get: () => get<T.Prowlarr | null>('/prowlarr'),
    save: (body: T.ProwlarrIn) => put<T.Prowlarr>('/prowlarr', body),
    remove: () => del('/prowlarr'),
    test: (body: T.ProwlarrIn) => post<T.TestResult>('/prowlarr/test', body),
    indexers: () => get<T.Indexer[]>('/prowlarr/indexers'),
    pairs: () => get<T.Pair[]>('/prowlarr/pairs'),
    pair: (host: string, indexer_id: number | null) => put<T.Pair>(`/prowlarr/pairs/${encodeURIComponent(host)}`, { indexer_id }),
    testPair: (host: string, indexer_id: number) => post<T.PairTest>(`/prowlarr/pairs/${encodeURIComponent(host)}/test`, { indexer_id }),
  },

  /** SPEC 11.1 */
  logging: {
    get: () => get<T.Logging>('/logging'),
    update: (body: T.LoggingPatch) => patch<T.Logging>('/logging', body),
    test: (body: T.LoggingPatch) => post<T.LogTest>('/logging/test', body),
  },

  audit: {
    list: (q: AuditQuery = {}) => get<T.Page<T.Audit>>('/audit', { ...q }),
  },

  dashboard: () => get<T.Dashboard>('/dashboard'),
}
