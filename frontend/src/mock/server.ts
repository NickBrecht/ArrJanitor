// Dev-only in-memory implementation of the REST contract (docs/api/openapi.json).
// Loaded only when VITE_API_MOCK is set (see src/api/setup.ts); never part of a production build.
import type { RawRequest, RawResponse, Transport } from '../api/client'
import type { Audit, Force, ForceItem, ForcePreview, UnmetRule, Candidate, CandidateStatus, CandidateVerb, ErrorCode, Exclusion, Run } from '../api/types'
import { MASK } from '../api/types'
import * as fx from './fixtures'

const LATENCY_MS = Number(new URLSearchParams(window.location.search).get('mock_latency') ?? 250)
const STORE = 'arrjanitor-mock-auth'

// Auth state survives reloads (sessionStorage) so setup/login flows can be demonstrated.
// ?mock_auth=setup | login | in resets it.
interface AuthMock {
  setup: boolean
  loggedIn: boolean
  username: string
  password: string
}
function loadAuth(): AuthMock {
  const forced = new URLSearchParams(window.location.search).get('mock_auth')
  const base: AuthMock = { setup: true, loggedIn: true, username: 'admin', password: 'password123' }
  if (forced === 'setup') return { ...base, setup: false, loggedIn: false }
  if (forced === 'login') return { ...base, loggedIn: false }
  if (forced === 'in') return base
  try {
    const s = sessionStorage.getItem(STORE)
    if (s) return JSON.parse(s) as AuthMock
  } catch {
    /* ignore */
  }
  return base
}
const auth = loadAuth()
const saveAuth = () => sessionStorage.setItem(STORE, JSON.stringify(auth))
saveAuth()
const CSRF = 'mock-csrf-token'

class HttpErr extends Error {
  status: number
  code: ErrorCode
  details: unknown
  constructor(status: number, code: ErrorCode, message: string, details: unknown = null) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
}
const notFound = (what = 'resource') => new HttpErr(404, 'not_found', `${what} not found`)
export const MOCK_SETUP_TOKEN = 'mock-setup-token'
const conflict = (m: string) => new HttpErr(409, 'conflict', m)
const invalid = (field: string, msg: string) => new HttpErr(422, 'validation_error', 'request validation failed', [{ loc: ['body', field], msg, type: 'value_error' }])

const nowIso = () => new Date().toISOString()
let nextId = 100
let runningRun: Run | null = null
let nextRunAt = new Date(Date.now() + 37 * 60_000).toISOString()

function page<T>(items: T[], q: URLSearchParams) {
  const p = Math.max(1, Number(q.get('page') ?? 1))
  const size = Math.min(500, Math.max(1, Number(q.get('page_size') ?? 50)))
  return { items: items.slice((p - 1) * size, p * size), total: items.length, page: p, page_size: size }
}

function requireStr(body: Record<string, unknown>, field: string, max = 255) {
  const v = body[field]
  if (typeof v !== 'string' || v.length < 1) throw invalid(field, 'Field required')
  if (v.length > max) throw invalid(field, `String should have at most ${max} characters`)
}
function checkUrl(body: Record<string, unknown>) {
  if (body.url !== undefined && !/^https?:\/\//.test(String(body.url))) throw invalid('url', "String should match pattern '^https?://'")
}

function audit(a: Partial<Audit> & Pick<Audit, 'event' | 'message'>) {
  fx.pushAudit({ action: null, bytes_freed: null, client_id: null, client_name: null, details: {}, dry_run: false, hash: null, reasons: [], result: 'ok', rule_id: null, rule_name: null, size_bytes: null, torrent_name: null, run_id: null, actor: `user:${auth.username}`, ts: nowIso(), ...a })
}

function fakeTest(url: string, kind: string, secret: string | null | undefined) {
  if (url.includes('fail') || url.includes(':1/')) return { ok: false, code: null, message: `Cannot connect to ${url}: connection refused`, version: null }
  if (secret === 'wrong') return { ok: false, message: 'Authentication failed (HTTP 401). Check the credentials.', version: null }
  const versions: Record<string, string> = { plex: '1.41.3.9314', prowlarr: '2.0.5.5160', sonarr: '4.0.14.2939', radarr: '5.26.2.10099', deluge: '2.1.1', qbittorrent: 'v5.1.2', transmission: '4.0.6' }
  return { ok: true, message: `Connected to ${kind} ${versions[kind] ?? ''}`.trim(), version: versions[kind] ?? null }
}

function startRun(trigger: Run['trigger'], dry_run: boolean): Run {
  if (runningRun) throw conflict('a run is already in progress')
  const id = Math.max(...fx.runs.map((r) => r.id)) + 1
  const run: Run = { id, trigger, mode: fx.settings.mode, dry_run, status: 'running', started_at: nowIso(), finished_at: null, error: null, failures: [], stats: { torrents_seen: 0, arr_grabbed: 0, superseded: 0, eligible: 0, waiting: 0, actions_planned: 0, actions_ok: 0, actions_failed: 0, actions_dry_run: 0, bytes_reclaimable: 0, bytes_freed: 0, evaluated: true, kept_by_media_server: 0, waiting_for_indexing: 0, groups: [], groups_aborted: 0, cross_seeds: 0, actions_aborted: 0, unregistered: 0, tracker_holds: [], removals_unconfirmed: 0, removed_in_advance: 0, forced: 0, approvals_withdrawn: 0, listing_checks: 0, listing_no_answer: 0, prowlarr_error: null, would_remove: 0 } }
  fx.runs.unshift(run)
  runningRun = run
  audit({ event: 'run_started', run_id: id, actor: trigger === 'scheduled' ? 'scheduler' : `user:${auth.username}`, result: null, message: `${trigger} run started (${run.mode}${dry_run ? ', dry run' : ''})` })
  window.setTimeout(() => finishRun(run), 4000)
  return run
}

const LINKED_MSG = '1 other torrent in this client has the same files in another directory; if it was linked with symlinks, deleting this data would break it'

/** SPEC 6.4 + 6.6 at scan time: cross_seeds_use_hardlinks decides whether a possible linked copy's data is deleted;
 * an approval that no longer covers the (more destructive) action goes back to pending approval. */
function applyLinkedCopies(run: Run) {
  const hard = fx.settings.cross_seeds_use_hardlinks
  for (const c of fx.candidates) {
    if (!c.possible_linked_copies.length || c.decision === 'keep' || ['done', 'gone', 'excluded'].includes(c.status)) continue
    if (fx.rules.find((r) => r.id === c.rule_id)?.action !== 'remove_with_data' || c.delete_data === hard) continue
    c.delete_data = hard
    c.planned_action = hard ? 'remove_with_data' : 'remove_keep_data'
    c.reclaimable_bytes = hard ? c.size_bytes : 0
    c.reclaimable_uncertain = hard
    c.reasons = hard ? c.reasons.filter((r) => r.code !== 'possible_linked_copy') : [...c.reasons, { code: 'possible_linked_copy', message: LINKED_MSG }]
    c.updated_at = nowIso()
    if (hard && c.status === 'approved') {
      c.status = 'pending_approval'
      c.decided_at = c.decided_by = null
      c.approval_revoked = { at: nowIso(), cause: 'more_destructive', in_advance: false, message: '', from_action: 'remove_keep_data', to_action: 'remove_with_data' }
      audit({ event: 'candidate_status', run_id: run.id, actor: 'system', client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, size_bytes: c.size_bytes, message: `${c.name}: approved -> pending_approval (approval revoked: the action is now remove with data, more destructive than approved)` })
    }
  }
}

/** Released holds end at the next scan; their torrents go back to the normal checks. */
function endReleasedHolds() {
  for (const h of fx.trackers.filter((x) => x.released)) {
    Object.assign(h, { hold: null, held: 0, since: null, until: null, released: false })
    for (const c of fx.candidates) {
      if (c.tracker_host !== h.tracker_host || c.status !== 'waiting') continue
      c.reasons = c.reasons.filter((x) => x.code !== 'unregistered_tracker_hold')
      c.status = fx.settings.mode === 'report' ? 'eligible' : 'pending_approval'
      c.decision = 'eligible'
    }
  }
}

function finishRun(run: Run) {
  fx.markRare()
  endReleasedHolds()
  applyLinkedCopies(run)
  let freed = 0
  let ok = 0
  if (run.trigger === 'apply' || fx.settings.mode === 'auto') {
    for (const c of fx.candidates) {
      const held = c.reasons.some((r) => r.code === 'file_lists_incomplete')
      const go = !held && !c.advance_approval && (c.status === 'approved' || (fx.settings.mode === 'auto' && c.status === 'eligible' && !c.requires_approval))
      if (!go || run.dry_run) continue
      c.status = 'done'
      c.executed_at = nowIso()
      c.result_message = c.delete_data ? 'Removed torrent and data' : 'Done'
      freed += c.reclaimable_bytes
      ok++
      audit({ event: 'action', run_id: run.id, actor: 'system', action: c.planned_action, client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, rule_id: c.rule_id, rule_name: c.rule_name, size_bytes: c.size_bytes, bytes_freed: c.reclaimable_bytes, reasons: c.reasons, message: c.result_message })
    }
  }
  const sup = fx.candidates.filter((c) => c.kind === 'superseded' && c.status !== 'not_superseded' && c.status !== 'gone')
  run.stats = { ...run.stats, torrents_seen: 412, arr_grabbed: 377, superseded: sup.length, eligible: fx.candidates.filter((c) => ['eligible', 'pending_approval'].includes(c.status)).length, waiting: fx.candidates.filter((c) => c.status === 'waiting').length, actions_planned: ok, actions_ok: ok, actions_dry_run: run.dry_run ? 6 : 0, bytes_freed: freed, bytes_reclaimable: sup.reduce((s, c) => s + c.reclaimable_bytes, 0), evaluated: true, cross_seeds: fx.candidates.filter((c) => c.is_cross_seed).length, unregistered: unregisteredNow().length, tracker_holds: fx.trackerHolds(), kept_by_media_server: keptByMedia(), waiting_for_indexing: fx.candidates.filter(isHeld).length }
  run.status = 'succeeded'
  run.finished_at = nowIso()
  runningRun = null
  nextRunAt = new Date(Date.now() + fx.settings.scan_interval_minutes * 60_000).toISOString()
  for (const i of fx.instances) if (i.enabled && !i.last_error) i.last_sync_at = nowIso()
  for (const c of fx.clients) if (c.enabled && !c.last_error) c.last_sync_at = nowIso()
  for (const c of fx.mediaServers) if (c.enabled && !c.last_error) c.last_sync_at = nowIso()
  audit({ event: 'run_finished', run_id: run.id, actor: 'system', result: 'succeeded', message: `Run finished: ${run.stats.superseded} superseded, ${run.stats.eligible} eligible` })
}

const unregisteredNow = () => fx.candidates.filter((c) => c.kind === 'unregistered' && c.status !== 'not_superseded' && c.status !== 'gone' && c.status !== 'done')
const isHeld = (c: Candidate) => ['eligible', 'pending_approval', 'approved'].includes(c.status) && c.reasons.some((r) => r.code === 'file_lists_incomplete')
const keptByMedia = () => fx.torrents.filter((t) => t.headline_reason === 'still_in_media_server').length

const STICKY: CandidateStatus[] = ['skipped', 'excluded', 'done', 'gone']
function checkVerb(c: Candidate, verb: CandidateVerb): void {
  const from = c.status
  if (verb === 'approve' && from === 'approved' && c.advance_approval) return // ready: approving again removes it at once
  if (verb === 'approve') {
    if (fx.settings.mode !== 'manual' && !(fx.settings.mode === 'auto' && c.requires_approval)) throw conflict('approve is only allowed in manual approval mode')
    if (from !== 'pending_approval' && from !== 'failed') throw conflict(`cannot approve a candidate in status ${from}`)
  }
}
/** SPEC 5.7 U7: the owner's choice overrides delete and keep, never keep_required; null = the default. */
function chooseData(c: Candidate, deleteData: boolean | null) {
  if (!c.unregistered) { if (deleteData !== null) throw conflict('the data choice is only for unregistered torrents'); return }
  if (deleteData && c.unregistered.data_choice === 'keep_required') throw conflict('something still uses these files')
  const del = deleteData ?? c.unregistered.data_choice === 'delete'
  c.unregistered.delete_data_chosen = deleteData
  c.delete_data = del
  c.planned_action = del ? 'remove_with_data' : 'remove_keep_data'
  c.reclaimable_bytes = del ? c.size_bytes : 0
}
const HOUR = 3_600_000
const has = (c: Candidate, code: string) => c.reasons.some((x) => x.code === code)
/** The next daily check at or after `from`, in the browser's zone. */
function dailyAt(from: number): string {
  const [h, m] = fx.settings.daily_check_time.split(':').map(Number)
  const d = new Date(Math.max(from, Date.now()))
  d.setHours(h, m, 0, 0)
  if (d.getTime() < Math.max(from, Date.now())) d.setDate(d.getDate() + 1)
  return d.toISOString()
}
function dueNow() {
  const next = dailyAt(Date.now())
  const due = fx.candidates.filter((c) => c.advance_approval && (c.status === 'approved' || (c.eligible_at !== null && c.eligible_at <= next))).length
  const limit = fx.settings.max_actions_per_run
  const runs_next = Math.min(due, limit)
  return { limit_per_run: limit, due_next: due, runs_next, last_removal_at: due ? new Date(Date.parse(next) + (limit ? Math.ceil(due / limit) - 1 : 0) * 24 * HOUR).toISOString() : null, message: due ? `${due} torrent(s) are due at the next check and ${runs_next} of them are removed then.` : '' }
}
function unmetOf(c: Candidate): UnmetRule[] {
  if (c.status !== 'waiting') return []
  const days = (s: number) => (s / 86400).toFixed(1).replace(/\.0$/, '')
  if (c.unregistered && c.kind === 'unregistered') {
    const u = c.unregistered
    const out: UnmetRule[] = []
    if (has(c, 'unregistered_not_persistent')) out.push({ code: 'unregistered_not_persistent', unit: 'scans', have: u.scans, need: u.required_scans, until: u.confirmed_from, message: `reported as deleted in ${u.scans} of ${u.required_scans} scans, for ${Math.round((Date.now() - Date.parse(u.since)) / HOUR)} of ${fx.settings.unregistered_min_hours} hours` })
    if (has(c, 'unregistered_tracker_hold')) out.push({ code: 'unregistered_tracker_hold', unit: null, have: null, need: null, until: fx.trackers.filter((t) => t.tracker_host === c.tracker_host).map(fx.holdUntil)[0] ?? null, message: `the hold on ${c.tracker_host}: too few torrents there to tell a deleted one from a tracker problem` })
    if (has(c, 'unregistered_still_listed')) out.push({ code: 'unregistered_still_listed', unit: null, have: null, need: null, until: null, message: "the tracker's own site still lists it" })
    return out
  }
  const rule = fx.rules.find((x) => x.id === c.rule_id)
  if (!rule || has(c, 'no_tracker_host')) return []
  const out: UnmetRule[] = []
  const seed = c.seeding_time_s
  const seedOk = rule.min_seed_time_hours === null || (seed !== null && seed >= rule.min_seed_time_hours * 3600)
  const ratioOk = rule.min_ratio === null || (c.ratio !== null && c.ratio >= rule.min_ratio)
  const either = rule.seed_requirement === 'any' && rule.min_seed_time_hours !== null && rule.min_ratio !== null
  if (!(either && (seedOk || ratioOk))) {
    if (!seedOk) out.push({ code: 'seed_time_not_met', unit: 'seconds', have: seed, need: rule.min_seed_time_hours! * 3600, until: null, message: seed === null ? 'the client does not say how long it has seeded' : `seeded ${days(seed)} of ${days(rule.min_seed_time_hours! * 3600)} days` })
    if (!ratioOk) out.push({ code: 'ratio_not_met', unit: 'ratio', have: c.ratio, need: rule.min_ratio, until: null, message: c.ratio === null ? 'the client gives no ratio' : `ratio ${c.ratio.toFixed(2)} of ${rule.min_ratio!.toFixed(2)}` })
  }
  const from = Date.parse(c.reappeared_at ?? c.superseded_at)
  const waited = (Date.now() - from) / 1000
  if (waited < rule.grace_hours * 3600) out.push({ code: 'grace_not_elapsed', unit: 'seconds', have: waited, need: rule.grace_hours * 3600, until: new Date(from + rule.grace_hours * HOUR).toISOString(), message: `waited ${days(waited)} of ${days(rule.grace_hours * 3600)} days since it ${c.reappeared_at ? 'came back' : 'was replaced'}` })
  return out
}
const NEVER_ENDS: [string, string][] = [
  ['no_tracker_host', 'The client reports no tracker, so no rule can be chosen. Remove it by hand in the client, or exclude it.'],
  ['unregistered_other_trackers', 'Another tracker may still have it, and waiting does not change that. Remove it by hand in the client if you are sure.'],
  ['unregistered_tracker_unhealthy', 'Its tracker has problems, so its answer cannot be trusted. You can approve it when the tracker works again.'],
]
function approvalOf(c: Candidate): Candidate['approval'] {
  const mode = fx.settings.mode
  const waiting = c.status === 'waiting'
  let now = c.status === 'approved' && !!c.advance_approval
  try { checkVerb(c, 'approve'); now = true } catch { /* not now */ }
  const never = NEVER_ENDS.find(([code]) => has(c, code)) ?? (has(c, 'unregistered_still_listed') ? ['', 'The tracker says it is gone, but its own site still lists it. You can approve it when both agree, or remove it now.'] : undefined)
  const autoDoesIt = mode === 'auto' && !c.requires_approval
  const later = waiting && mode !== 'report' && fx.settings.daily_check_enabled && !autoDoesIt && !never
  const message = now ? '' : mode === 'report' ? 'Report-only mode never removes anything. Change the mode in Settings to approve.' : !waiting ? (c.status === 'skipped' || c.status === 'excluded' ? `You ${c.status} it. Reset it first.` : '') : never ? never[1] : autoDoesIt ? 'Automatic mode removes it by itself when it is ready.' : !fx.settings.daily_check_enabled ? 'It is not ready, and the daily check that would remove it later is switched off in Settings.' : 'It is not ready yet. Approve it for later, and the daily check removes it when it is.'
  return { can_approve_now: now, can_approve_in_advance: later, ready_at: c.eligible_at, message, can_force: waiting && mode !== 'report' && (!never || has(c, 'unregistered_still_listed')) && !has(c, 'unregistered_not_confirmed') }
}
/** SPEC 5.10 A1, "Show only". */
function autoRemoval(c: Candidate): Candidate['auto_removal'] {
  if (c.kind !== 'unregistered' || fx.settings.unregistered_auto !== 'show_only' || ['not_superseded', 'done', 'gone'].includes(c.status)) return null
  const reasons: NonNullable<Candidate['auto_removal']>['reasons'] = c.status === 'waiting' ? c.reasons.filter((x) => x.code.startsWith('unregistered_') && x.code !== 'unregistered_data_kept') : []
  const checks = c.listing?.checks ?? []
  const firstOther = checks.findIndex((x) => x.verdict === 'listed' || x.verdict === 'maybe_listed')
  const absent = (firstOther < 0 ? checks : checks.slice(0, firstOther)).filter((x) => x.verdict === 'absent').length
  if (c.unregistered?.data_choice === 'delete') reasons.push({ code: 'auto_data_not_kept', message: 'You decide about torrents whose files would be deleted.' })
  if (absent < 2) reasons.push({ code: 'auto_not_confirmed', message: fx.prowlarr.current ? `Its site has to be looked at twice, a day apart, without finding it. So far: ${absent}.` : 'Prowlarr is not set up, so its site cannot be looked at.' })
  const ready = reasons.length === 0
  return { ready, reasons, confirmed_at: checks.filter((x) => x.verdict === 'absent').slice(0, 2).map((x) => x.checked_at), since: ready ? checks[0].checked_at : null, message: ready ? 'It would be removed without asking; its files would stay.' : `It would not be removed without asking: ${reasons[0].message}` }
}
function out(c: Candidate): Candidate {
  const a = c.advance_approval
  const ready_at = c.status === 'approved' ? nowIso() : c.eligible_at
  return { ...c, unmet: unmetOf(c), approval: approvalOf(c), auto_removal: autoRemoval(c), advance_approval: a ? { ...a, ready_at: c.status === 'approved' ? a.ready_at : ready_at, expected_removal_at: ready_at && fx.settings.daily_check_enabled ? dailyAt(Date.parse(ready_at)) : null } : null, summary: fx.summarize(c) }
}
function approveInAdvance(c: Candidate) {
  c.advance_approval = { approved_by: `user:${auth.username}`, approved_at: nowIso(), action: c.planned_action ?? 'remove_keep_data', delete_data: c.delete_data, unaccounted_files: c.unaccounted_files, rare: c.rare, ready_at: c.eligible_at, ready_at_when_approved: c.eligible_at, expected_removal_at: null, waits_for: c.data_group.filter((m) => !fx.candidates.find((x) => x.id === m.candidate_id)?.advance_approval).map((m) => ({ candidate_id: m.candidate_id, client_id: m.client_id, client_name: m.client_name, hash: m.hash, name: m.name, status: m.status })) }
  c.approval_revoked = null
  for (const x of fx.candidates) if (x.advance_approval) x.advance_approval.waits_for = x.advance_approval.waits_for.filter((m) => m.candidate_id !== c.id)
  audit({ event: 'user_decision', hash: c.hash, torrent_name: c.name, client_id: c.client_id, client_name: c.client_name, size_bytes: c.size_bytes, action: c.planned_action, message: `approved in advance: ${c.name}` })
}

// ---------- forced removal (SPEC 6.8) ----------
const FORCE_DEMO = new URLSearchParams(window.location.search).get('mock_force') // refused | expire
const tokens = new Map<string, ForcePreview>()
const forces = new Map<number, Force>()
function forcePreview(items: { id: number; delete_data?: boolean | null; whole_group?: boolean }[], worse = false): ForcePreview {
  const list = new Map<number, ForceItem>()
  const add = (id: number, requested: boolean, keep: boolean, whole: boolean) => {
    const c = fx.candidates.find((x) => x.id === id)
    if (!c) throw notFound('candidate')
    if (list.has(id)) return
    const others = c.data_group.filter((m) => m.present)
    const alone = others.length > 0 && !whole
    const del = c.delete_data && !keep && !alone
    const blockers = [
      ...c.reasons.filter((x) => ['no_tracker_host', 'unregistered_tracker_unhealthy', 'unregistered_other_trackers', 'unregistered_not_confirmed'].includes(x.code) || (x.code === 'vanished_sharer' && del)),
      ...(['skipped', 'excluded', 'kept', 'done', 'gone', 'not_superseded'].includes(c.status) ? [{ code: 'excluded_hash' as const, message: c.status === 'skipped' || c.status === 'excluded' ? `you ${c.status} it; reset it first` : 'it is not a candidate any more' }] : []),
    ]
    const overrides = unmetOf(c).map((o) => (worse && o.code === 'seed_time_not_met' && o.have !== null ? { ...o, have: o.have * 0.5, message: `seeded ${((o.have * 0.5) / 86400).toFixed(1)} of ${(o.need! / 86400).toFixed(0)} days` } : o))
    const videos = c.unaccounted_files + (worse ? 1 : 0)
    list.set(id, {
      candidate_id: id, client_id: c.client_id, client_name: c.client_name, hash: c.hash, name: c.name, kind: c.kind, tracker_host: c.tracker_host, rule_name: c.rule_name, requested, group: others.length ? `g-${Math.min(id, ...others.map((m) => m.candidate_id ?? id))}` : null,
      action: del ? 'remove_with_data' : 'remove_keep_data', delete_data: del, size_bytes: c.size_bytes, bytes_freed: del ? c.size_bytes : 0,
      data_message: del ? 'Nothing else uses them.' : alone ? 'Another torrent uses the same files.' : keep ? 'You chose to keep them.' : (c.reasons.find((x) => x.code === 'unregistered_data_kept')?.message ?? 'Something else may use them.'),
      overrides, blockers, hit_and_run: c.kind === 'superseded' && overrides.some((o) => ['seed_time_not_met', 'ratio_not_met', 'seed_data_unknown'].includes(o.code)), unaccounted_files: videos, seeders: c.seeders, rare: c.rare,
      not_included: alone ? others.map((m) => ({ candidate_id: m.candidate_id, client_id: m.client_id, client_name: m.client_name, hash: m.hash, name: m.name, status: m.status })) : [],
    })
    if (whole) for (const m of others) if (m.candidate_id !== null) add(m.candidate_id, false, keep, true)
  }
  if (new Set(items.map((i) => i.id)).size !== items.length) throw invalid('items', 'every torrent may be named only once')
  for (const i of items) add(i.id, true, i.delete_data === false, !!i.whole_group)
  const xs = [...list.values()]
  const blocked = xs.filter((x) => x.blockers.length)
  const sum = (ys: ForceItem[], k: 'size_bytes' | 'bytes_freed') => ({ count: ys.length, bytes: ys.reduce((n, x) => n + x[k], 0) })
  const refused = xs.length > 50 ? `This is ${xs.length} torrents; at most 50 can be forced at once. Choose fewer.` : fx.settings.mode === 'report' ? 'Report only never removes anything; change the mode first.' : blocked.length ? `${blocked[0].name}${blocked.length > 1 ? ` and ${blocked.length - 1} more` : ''} cannot be removed ahead of time.` : null
  const hr = xs.filter((x) => x.hit_and_run)
  const p: ForcePreview = {
    max_items: 50, token: refused ? null : `mock-token-${nextId++}-${Date.now()}`, expires_at: refused ? null : new Date(Date.now() + (FORCE_DEMO === 'expire' ? 4000 : 600_000)).toISOString(), evaluated_at: fx.runs.find((x) => x.status === 'succeeded')?.started_at ?? null,
    items: xs, torrent_only: sum(xs.filter((x) => !x.delete_data), 'size_bytes'), with_data: sum(xs.filter((x) => x.delete_data), 'bytes_freed'), refused,
    warnings: hr.length ? [`${hr.length === 1 ? 'One torrent has' : `${hr.length} torrents have`} not met the seeding rules. ${hr.length === 1 ? 'Its tracker' : 'Their trackers'} may count this as hit and run, which can cost you your account.`] : [],
  }
  if (p.token) tokens.set(p.token, p)
  return p
}
function confirmForce(token: string): Force {
  const p = tokens.get(token)
  tokens.delete(token)
  if (!p) throw conflict('this check was used already or is not known; check again')
  if (Date.parse(p.expires_at!) < Date.now()) throw conflict('this check is older than 10 minutes; check again')
  const f: Force = { id: nextId++, status: 'running', requested_by: `user:${auth.username}`, requested_at: nowIso(), run_id: null, message: 'Checking everything once more.', results: [], preview: null }
  forces.set(f.id, f)
  const refuse = FORCE_DEMO === 'refused' && !confirmForce.refusedOnce
  window.setTimeout(() => {
    if (refuse) {
      confirmForce.refusedOnce = true
      Object.assign(f, { status: 'refused', message: 'The fresh scan found a worse situation than you confirmed, so nothing was removed.', preview: forcePreview(p.items.filter((x) => x.requested).map((x) => ({ id: x.candidate_id, whole_group: x.group !== null && x.not_included.length === 0 })), true) })
      return
    }
    for (const x of p.items) {
      const c = fx.candidates.find((y) => y.id === x.candidate_id)!
      Object.assign(c, { status: 'done', executed_at: nowIso(), result_message: x.delete_data ? 'Removed torrent and data ahead of time' : 'Removed ahead of time, data kept', advance_approval: null })
      audit({ event: 'action', actor: `user:${auth.username}`, action: x.action, hash: c.hash, torrent_name: c.name, client_id: c.client_id, client_name: c.client_name, size_bytes: c.size_bytes, bytes_freed: x.bytes_freed, message: c.result_message! })
    }
    audit({ event: 'force', message: `${p.items.length} torrent(s) removed ahead of time` })
    Object.assign(f, { status: 'done', message: `${p.items.length} torrent${p.items.length === 1 ? '' : 's'} removed.`, results: p.items.map((x) => ({ candidate_id: x.candidate_id, name: x.name, result: 'ok', error: null, bytes_freed: x.bytes_freed })) })
  }, 2500)
  return f
}
confirmForce.refusedOnce = false

function applyVerb(c: Candidate, verb: CandidateVerb): void {
  const from = c.status
  switch (verb) {
    case 'approve':
      checkVerb(c, verb)
      c.status = 'approved'
      break
    case 'cancel':
      if (!c.advance_approval && from !== 'approved') throw conflict('there is no approval to cancel')
      if (from === 'approved') c.status = 'pending_approval'
      c.advance_approval = null
      break
    case 'skip':
      if (STICKY.includes(from)) throw conflict(`cannot skip a candidate in status ${from}`)
      c.status = 'skipped'
      break
    case 'exclude':
      if (from === 'excluded' || from === 'done' || from === 'gone') throw conflict(`cannot exclude a candidate in status ${from}`)
      c.status = 'excluded'
      if (!fx.exclusions.some((e) => e.kind === 'hash' && e.value === c.hash))
        fx.exclusions.push({ id: nextId++, kind: 'hash', value: c.hash, note: c.name.slice(0, 255), created_at: nowIso() })
      break
    case 'reset':
      if (from !== 'skipped' && from !== 'approved' && from !== 'excluded') throw conflict(`cannot reset a candidate in status ${from}`)
      if (from === 'excluded') fx.exclusions.splice(0, fx.exclusions.length, ...fx.exclusions.filter((e) => !(e.kind === 'hash' && e.value === c.hash)))
      c.status = 'waiting'
      break
  }
  c.decided_at = nowIso()
  c.decided_by = `user:${auth.username}`
  if (verb !== 'cancel') c.advance_approval = null // SPEC 6.7 V5: every verb ends it
  c.approval_revoked = null // SPEC 6.6: cleared by every owner verb
  c.updated_at = nowIso()
  audit({ event: 'user_decision', hash: c.hash, torrent_name: c.name, client_id: c.client_id, client_name: c.client_name, size_bytes: c.size_bytes, action: c.planned_action, message: `${verb}: ${c.name} (${from} -> ${c.status})`, details: { verb, from, to: c.status } })
}

function dashboard() {
  const counts: Record<string, number> = {}
  for (const c of fx.candidates) counts[c.status] = (counts[c.status] ?? 0) + 1
  const active = fx.candidates.filter((c) => !['done', 'gone', 'not_superseded', 'excluded', 'kept', 'skipped'].includes(c.status))
  const ready = active.filter((c) => ['eligible', 'pending_approval', 'approved'].includes(c.status))
  const freed = fx.audit.filter((a) => a.event === 'action' && !a.dry_run).reduce((s, a) => s + (a.bytes_freed ?? 0), 0)
  const last = fx.runs.find((r) => r.status !== 'running') ?? null
  return {
    mode: fx.settings.mode,
    reclaimable_bytes: active.reduce((s, c) => s + c.reclaimable_bytes, 0),
    ready_bytes: ready.filter((c) => !isHeld(c)).reduce((s, c) => s + c.reclaimable_bytes, 0),
    ready_after_indexing_bytes: ready.filter(isHeld).reduce((s, c) => s + c.reclaimable_bytes, 0),
    reclaimable_uncertain_bytes: active.filter((c) => c.reclaimable_uncertain).reduce((s, c) => s + c.reclaimable_bytes, 0),
    ready_uncertain_bytes: ready.filter((c) => !isHeld(c) && c.reclaimable_uncertain).reduce((s, c) => s + c.reclaimable_bytes, 0),
    kept_by_media_server: keptByMedia(),
    evaluated_at: fx.runs.find((r) => r.status === 'succeeded')?.started_at ?? null,
    freed_bytes_30d: freed,
    freed_bytes_total: freed + 212 * 1024 ** 3,
    candidate_counts: counts,
    would_remove: fx.candidates.filter((c) => autoRemoval(c)?.ready).length,
    would_remove_not_yet: fx.candidates.filter((c) => c.kind === 'unregistered' && autoRemoval(c)?.ready === false).length,
    would_remove_wrong: fx.wouldRemoveHistory().filter((r) => r.outcome === 'working_again').length,
    rare: fx.candidates.filter((c) => c.rare && !['done', 'gone', 'not_superseded', 'excluded'].includes(c.status)).length,
    rare_pending: fx.candidates.filter((c) => c.rare && c.status === 'pending_approval').length,
    prowlarr_error: fx.prowlarr.current?.last_error ?? null,
    log_error: fx.logging.status?.last_error ?? null,
    daily_check: {
      enabled: fx.settings.daily_check_enabled, time: fx.settings.daily_check_time, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, next_at: fx.settings.daily_check_enabled ? dailyAt(Date.now()) : null,
      approved_waiting: fx.candidates.filter((c) => c.advance_approval && c.status === 'waiting').length, approved_ready: fx.candidates.filter((c) => c.advance_approval && c.status === 'approved').length,
      last_at: new Date(Date.parse(dailyAt(Date.now())) - 24 * HOUR).toISOString(), last_run_id: 118, last_result: '2 torrents removed, 1 approval withdrawn.', ...dueNow(),
    },
    unregistered_pending: fx.candidates.filter((c) => c.kind === 'unregistered' && c.status === 'pending_approval').length,
    tracker_holds: fx.settings.clean_unregistered ? fx.trackerHolds() : [],
    unregistered_counts: fx.candidates.filter((c) => c.kind === 'unregistered').reduce<Record<string, number>>((n, c) => ({ ...n, [c.status]: (n[c.status] ?? 0) + 1 }), {}),
    client_list_holds: fx.clients.filter((c) => c.list_hold).map((c) => ({ client_id: c.id, client_name: c.name, hold: c.list_hold! })),
    last_run: last,
    next_run_at: fx.settings.scheduler_enabled && !NO_SCHEDULER ? (fx.settings.full_scan_daily ? dailyAt(Date.now()) : nextRunAt) : null,
    next_recheck_at: fx.settings.recheck_enabled && !NO_SCHEDULER ? new Date(Date.parse(fx.runs[0]?.started_at ?? nowIso()) + fx.settings.recheck_interval_minutes * 60_000).toISOString() : null,
    last_recheck: fx.runs.find((r) => r.trigger === 'recheck') ?? null,
    last_full_scan: fx.runs.find((r) => ['manual', 'scheduled', 'daily_check'].includes(r.trigger) && r.status !== 'running') ?? null,
    file_indexing: fx.clients.filter((c) => c.enabled && c.file_lists_indexed < c.file_lists_total).map((c) => ({ client_id: c.id, client_name: c.name, indexed: c.file_lists_indexed, total: c.file_lists_total })),
    running_run_id: runningRun?.id ?? null,
    recent_actions: fx.audit.filter((a) => a.event === 'action').slice(0, 10),
    sources: {
      instances_total: fx.instances.length,
      instances_enabled: fx.instances.filter((i) => i.enabled).length,
      instances_failing: fx.instances.filter((i) => i.enabled && i.last_error).length,
      clients_total: fx.clients.length,
      clients_enabled: fx.clients.filter((c) => c.enabled).length,
      clients_failing: fx.clients.filter((c) => c.enabled && c.last_error).length,
      media_servers_total: fx.mediaServers.length,
      media_servers_enabled: fx.mediaServers.filter((c) => c.enabled).length,
      media_servers_failing: fx.mediaServers.filter((c) => c.enabled && c.last_error).length,
    },
  }
}

type Body = Record<string, unknown>
type Handler = (m: RegExpMatchArray, q: URLSearchParams, b: Body) => unknown
interface Route {
  method: string
  re: RegExp
  fn: Handler
  status?: number
  public?: boolean
}

function crud<T extends { id: number; name: string; updated_at: string }>(
  base: string,
  list: T[],
  label: string,
  secret: 'api_key' | 'password' | 'token',
  make: (b: Body) => T,
): Route[] {
  const find = (id: string) => list.find((x) => x.id === Number(id)) ?? (() => { throw notFound(label) })()
  return [
    { method: 'GET', re: new RegExp(`^${base}$`), fn: () => list },
    {
      method: 'POST', re: new RegExp(`^${base}/test$`), fn: (_m, _q, b) => {
        checkUrl(b)
        let s = b[secret] as string | null | undefined
        if (s === MASK && b.id) s = 'stored'
        return fakeTest(String(b.url), String(b.kind), s)
      },
    },
    {
      method: 'POST', re: new RegExp(`^${base}$`), status: 201, fn: (_m, _q, b) => {
        requireStr(b, 'name', 64)
        requireStr(b, 'url', 512)
        checkUrl(b)
        if (secret !== 'password') requireStr(b, secret)
        if (list.some((x) => x.name === b.name)) throw conflict(`${label} named "${String(b.name)}" already exists`)
        const item = make(b)
        list.push(item)
        audit({ event: 'config_changed', message: `${label} "${item.name}" created` })
        return item
      },
    },
    { method: 'GET', re: new RegExp(`^${base}/(\\d+)$`), fn: (m) => find(m[1]) },
    {
      method: 'PATCH', re: new RegExp(`^${base}/(\\d+)$`), fn: (m, _q, b) => {
        const item = find(m[1]) as T & Record<string, unknown>
        checkUrl(b)
        if (b.url !== undefined && new URL(String(b.url)).origin !== new URL(String(item.url)).origin && (b[secret] === undefined || b[secret] === MASK) && item[secret])
          throw new HttpErr(422, 'secret_required', 'request validation failed', [{ loc: ['body', secret], msg: 'required when the URL origin changes', type: 'secret_required' }])
        if (b.name !== undefined && list.some((x) => x.name === b.name && x.id !== item.id)) throw conflict(`${label} named "${String(b.name)}" already exists`)
        const fields: string[] = []
        for (const [k, v] of Object.entries(b)) {
          if (v === undefined || v === null && k !== secret) continue
          if (k === secret) {
            if (v === MASK) continue
            ;(item as Record<string, unknown>)[k] = v === '' ? null : MASK
          } else (item as Record<string, unknown>)[k] = v
          fields.push(k)
        }
        item.updated_at = nowIso()
        if (fields.length) audit({ event: 'config_changed', message: `${label} "${item.name}" changed: ${fields.join(', ')}`, details: { fields } })
        return item
      },
    },
    {
      method: 'DELETE', re: new RegExp(`^${base}/(\\d+)$`), status: 204, fn: (m) => {
        const item = find(m[1])
        list.splice(list.indexOf(item), 1)
        audit({ event: 'config_changed', message: `${label} "${item.name}" deleted` })
        return null
      },
    },
    {
      method: 'POST', re: new RegExp(`^${base}/(\\d+)/test$`), fn: (m) => {
        const item = find(m[1]) as T & { url: string; kind: string; last_error: string | null }
        const r = fakeTest(item.url, item.kind, item.last_error?.includes('Authentication') ? 'wrong' : 'stored')
        return r
      },
    },
  ]
}

const routes: Route[] = [
  { method: 'GET', re: /^\/health$/, public: true, fn: () => ({ status: 'ok', version: '2.1.0-rc.1 (mock)' }) },
  { method: 'GET', re: /^\/system\/status$/, fn: () => ({ version: '2.1.0-rc.1 (mock)', python_version: '3.13.5', db_revision: '0001', setup_required: !auth.setup, started_at: fx.iso(50 * 3600_000) }) },
  {
    method: 'GET', re: /^\/auth\/state$/, public: true, fn: () => ({
      setup_required: !auth.setup,
      authenticated: auth.loggedIn,
      username: auth.loggedIn ? auth.username : null,
      method: auth.loggedIn ? 'session' : null,
      csrf_token: auth.loggedIn ? CSRF : null,
    }),
  },
  {
    method: 'POST', re: /^\/auth\/setup$/, public: true, status: 201, fn: (_m, _q, b) => {
      if (auth.setup) throw conflict('setup already completed')
      requireStr(b, 'setup_token', 128)
      // The real server prints the token to the container log; the mock accepts this fixed value.
      if (String(b.setup_token).trim() !== MOCK_SETUP_TOKEN) throw new HttpErr(401, 'setup_token_invalid', 'wrong setup token: see the container log or <config>/setup-token')
      requireStr(b, 'username', 64)
      if (typeof b.password !== 'string' || b.password.length < 8) throw invalid('password', 'String should have at least 8 characters')
      Object.assign(auth, { setup: true, loggedIn: true, username: b.username, password: b.password })
      saveAuth()
      return { username: auth.username, csrf_token: CSRF, expires_at: new Date(Date.now() + 720 * 3600_000).toISOString() }
    },
  },
  {
    method: 'POST', re: /^\/auth\/login$/, public: true, fn: (_m, _q, b) => {
      if (!auth.setup) throw new HttpErr(401, 'setup_required', 'setup required')
      if (b.username !== auth.username || b.password !== auth.password) throw new HttpErr(401, 'unauthorized', 'invalid username or password')
      auth.loggedIn = true
      saveAuth()
      return { username: auth.username, csrf_token: CSRF, expires_at: new Date(Date.now() + 720 * 3600_000).toISOString() }
    },
  },
  { method: 'POST', re: /^\/auth\/logout$/, status: 204, fn: () => { auth.loggedIn = false; saveAuth(); return null } },
  {
    method: 'PUT', re: /^\/auth\/password$/, status: 204, fn: (_m, _q, b) => {
      if (b.current_password !== auth.password) throw new HttpErr(401, 'unauthorized', 'current password is wrong')
      if (typeof b.new_password !== 'string' || b.new_password.length < 8) throw invalid('new_password', 'String should have at least 8 characters')
      auth.password = b.new_password
      saveAuth()
      audit({ event: 'auth', message: 'Password changed; other sessions ended' })
      return null
    },
  },
  { method: 'GET', re: /^\/settings$/, fn: () => fx.settings },
  {
    method: 'PATCH', re: /^\/settings$/, fn: (_m, _q, b) => {
      const n = (k: string, lo: number, hi: number) => { if (b[k] !== undefined && b[k] !== null && (Number(b[k]) < lo || Number(b[k]) > hi)) throw invalid(k, `Input should be between ${lo} and ${hi}`) }
      n('scan_interval_minutes', 5, 10080)
      n('recheck_interval_minutes', 30, 1440)
      n('max_actions_per_run', 0, 1000)
      n('session_ttl_hours', 1, 8760)
      n('file_fetch_batch_size', 1, 100)
      n('unregistered_min_scans', 2, 100)
      n('unregistered_min_hours', 1, 720)
      n('outage_hold_days', 2, 365)
      n('file_fetch_pause_ms', 0, 10000)
      n('file_fetch_max_batches', 1, 1000)
      const fields = Object.keys(b).filter((k) => b[k] !== undefined && b[k] !== null)
      for (const k of fields) (fx.settings as unknown as Body)[k] = b[k]
      if (fields.includes('scan_interval_minutes') || fields.includes('scheduler_enabled')) nextRunAt = new Date(Date.now() + fx.settings.scan_interval_minutes * 60_000).toISOString()
      if (fields.includes('mode')) {
        // Same table as the server (SPEC 6.6 mode change): one summary audit entry with details.moved.
        const moved: Record<string, number> = {}
        for (const c of fx.candidates) {
          const prev = c.status
          if (fx.settings.mode === 'report' || (fx.settings.mode === 'auto' && !c.requires_approval)) c.advance_approval = null
          if ((fx.settings.mode === 'manual' || c.requires_approval) && fx.settings.mode !== 'report' && c.status === 'eligible') c.status = 'pending_approval'
          if (fx.settings.mode !== 'manual' && !(fx.settings.mode === 'auto' && c.requires_approval) && (c.status === 'pending_approval' || c.status === 'approved')) c.status = 'eligible'
          if (c.status !== prev) moved[`${prev} -> ${c.status}`] = (moved[`${prev} -> ${c.status}`] ?? 0) + 1
        }
        const total = Object.values(moved).reduce((n, x) => n + x, 0)
        if (total) audit({ event: 'candidate_status', result: 'ok', message: `mode changed to ${fx.settings.mode}: ${total} candidate(s) re-planned`, details: { mode: fx.settings.mode, moved } })
      }
      if (fields.length) audit({ event: 'config_changed', message: `Settings changed: ${fields.join(', ')}`, details: { fields } })
      return fx.settings
    },
  },
  {
    method: 'POST', re: /^\/settings\/api-key\/regenerate$/, fn: () => {
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, '0')).join('')
      audit({ event: 'config_changed', message: 'API key regenerated', details: { fields: ['api_key'] } })
      return { api_key: key }
    },
  },
  ...crud('/instances', fx.instances, 'Instance', 'api_key', (b) => ({ id: nextId++, name: String(b.name), kind: b.kind as 'sonarr', url: String(b.url), api_key: MASK, enabled: b.enabled !== false, verify_tls: b.verify_tls !== false, timeout_s: Number(b.timeout_s ?? 30), last_sync_at: null, last_error: null, created_at: nowIso(), updated_at: nowIso() })),
  ...crud('/media-servers', fx.mediaServers, 'Media server', 'token', (b) => ({ id: nextId++, name: String(b.name), kind: 'plex' as const, url: String(b.url), token: MASK, enabled: b.enabled !== false, verify_tls: b.verify_tls !== false, timeout_s: Number(b.timeout_s ?? 60), path_mappings: (b.path_mappings as { server_prefix: string; arr_prefix: string }[]) ?? [], last_sync_at: null, last_error: null, last_file_count: null, created_at: nowIso(), updated_at: nowIso() })),
  ...crud('/download-clients', fx.clients, 'Download client', 'password', (b) => ({ id: nextId++, name: String(b.name), kind: b.kind as 'deluge', url: String(b.url), username: (b.username as string) || null, password: b.password ? MASK : null, enabled: b.enabled !== false, verify_tls: b.verify_tls !== false, timeout_s: Number(b.timeout_s ?? 30), last_sync_at: null, last_error: null, file_lists_indexed: 0, file_lists_total: 0, created_at: nowIso(), updated_at: nowIso() })),
  {
    method: 'POST', re: /^\/download-clients\/(\d+)\/accept-list$/, fn: (m, _q, b) => {
      const c = fx.clients.find((x) => x.id === Number(m[1]))
      if (!c) throw notFound('Download client')
      if (!c.list_hold?.can_accept) throw conflict('this list is not on hold or cannot be accepted')
      if (b.listed !== c.list_hold.listed) throw conflict('the count changed')
      c.list_hold = { ...c.list_hold, accepted: true, can_accept: false }
      audit({ event: 'client_list_accepted', client_id: c.id, client_name: c.name, message: `${c.name}: list of ${c.list_hold.listed} torrents accepted` })
      return c
    },
  },
  { method: 'GET', re: /^\/prowlarr$/, fn: () => fx.prowlarr.current },
  {
    method: 'PUT', re: /^\/prowlarr$/, fn: (_m, _q, b) => {
      checkUrl(b)
      const old = fx.prowlarr.current
      fx.prowlarr.current = { ...(b as unknown as NonNullable<typeof old>), api_key: MASK, last_ok_at: old?.last_ok_at ?? null, last_error: null, created_at: old?.created_at ?? nowIso(), updated_at: nowIso() }
      audit({ event: 'config_changed', message: 'Prowlarr changed' })
      return fx.prowlarr.current
    },
  },
  { method: 'DELETE', re: /^\/prowlarr$/, status: 204, fn: () => { fx.prowlarr.current = null; return null } },
  { method: 'POST', re: /^\/prowlarr\/test$/, fn: (_m, _q, b) => fakeTest(String(b.url), 'prowlarr', b.api_key as string) },
  { method: 'GET', re: /^\/prowlarr\/indexers$/, fn: () => { if (fx.prowlarr.current?.last_error) throw conflict('Prowlarr does not answer'); return fx.indexers } },
  { method: 'GET', re: /^\/prowlarr\/pairs$/, fn: () => fx.pairs },
  {
    method: 'PUT', re: /^\/prowlarr\/pairs\/([^/]+)$/, fn: (m, _q, b) => {
      const p = fx.pairs.find((x) => x.tracker_host === decodeURIComponent(m[1]))
      if (!p) throw notFound('tracker')
      const ix = fx.indexers.find((x) => x.id === b.indexer_id)
      Object.assign(p, { indexer_id: ix?.id ?? null, indexer_name: ix?.name ?? null, state: ix ? 'confirmed' : 'none', problem: null })
      return p
    },
  },
  {
    method: 'POST', re: /^\/prowlarr\/pairs\/([^/]+)\/test$/, fn: (m) => {
      const p = fx.pairs.find((x) => x.tracker_host === decodeURIComponent(m[1]))
      const ix = fx.indexers.find((x) => x.id === p?.indexer_id)
      if (!p || !ix) throw conflict('there is no indexer for this tracker')
      ix.searches_24h++
      p.last_checked_at = nowIso()
      if (!ix.healthy) return { ok: false, by_hash: false, message: `${ix.problem}. Nothing is wrong with the pair itself.` }
      p.state = 'proven'
      return { ok: true, by_hash: true, message: 'Found one of your working torrents there. The pair is right.' }
    },
  },
  { method: 'GET', re: /^\/logging$/, fn: () => fx.logging },
  {
    method: 'PATCH', re: /^\/logging$/, fn: (_m, _q, b) => {
      Object.assign(fx.logging.remote, b)
      fx.logging.status = fx.logging.remote.enabled ? (fx.logging.status ?? { queued: 0, sent: 0, dropped: 0, last_sent_at: null, last_error: null, last_error_at: null }) : null
      return fx.logging
    },
  },
  {
    method: 'POST', re: /^\/logging\/test$/, fn: (_m, _q, b) => {
      if (String(b.host).includes('fail')) return { ok: false, message: `Cannot connect to ${b.host}: connection refused` }
      return { ok: true, code: '4f1c09ae', message: String(b.protocol).endsWith('_udp') ? 'Sent. UDP does not confirm that it arrived: search your log server for "4f1c09ae".' : 'The log server accepted it. Search your log server for "4f1c09ae".' }
    },
  },
  { method: 'GET', re: /^\/unregistered\/messages$/, fn: () => fx.trackerMessages },
  { method: 'GET', re: /^\/unregistered\/trackers$/, fn: () => (fx.settings.clean_unregistered ? fx.trackers.map((t) => ({ ...t, until: fx.holdUntil(t) })) : []) },
  {
    method: 'GET', re: /^\/unregistered\/would-remove$/, fn: (_m, q) => {
      const all = fx.wouldRemoveHistory()
      const page = Number(q.get('page') ?? 1), page_size = Number(q.get('page_size') ?? 50)
      const n = (o: string) => all.filter((r) => r.outcome === o).length
      const totals = Object.fromEntries(['still_deleted', 'removed', 'working_again', 'listed_again', 'left_client'].map((o) => [o, n(o)]))
      return { items: all.slice((page - 1) * page_size, page * page_size), total: all.length, page, page_size, totals, wrong: n('working_again'), since: all.length ? all.map((r) => r.first_at).sort()[0] : null }
    },
  },
  { method: 'GET', re: /^\/unregistered\/marks$/, fn: () => fx.messageMarks },
  {
    method: 'POST', re: /^\/unregistered\/marks$/, status: 201, fn: (_m, _q, b) => {
      requireStr(b, 'message', 300)
      const host = (b.tracker_host as string | null) ?? null
      const rows = fx.trackerMessages.filter((x) => x.message === b.message && (host === null || x.tracker_host === host))
      if (b.meaning === 'removed' && rows.some((x) => !x.can_mark_removed)) throw conflict('this message is about a tracker problem')
      const key = String(b.message).toLowerCase().replace(/\d+/g, '#')
      const old = fx.messageMarks.findIndex((x) => x.message_key === key && x.tracker_host === host)
      if (old >= 0) fx.messageMarks.splice(old, 1)
      const mark = { id: nextId++, message: String(b.message), message_key: key, tracker_host: host, meaning: b.meaning as 'removed', created_at: nowIso() }
      fx.messageMarks.push(mark)
      for (const x of rows) Object.assign(x, { mark_id: mark.id, tracker_class: b.meaning === 'removed' ? 'unregistered' : 'blank' })
      audit({ event: 'config_changed', message: `Tracker message "${mark.message}" marked: ${mark.meaning}` })
      return mark
    },
  },
  {
    method: 'DELETE', re: /^\/unregistered\/marks\/(\d+)$/, status: 204, fn: (m) => {
      const i = fx.messageMarks.findIndex((x) => x.id === Number(m[1]))
      if (i < 0) throw notFound('mark')
      for (const x of fx.trackerMessages) if (x.mark_id === fx.messageMarks[i].id) Object.assign(x, { mark_id: null, tracker_class: x.builtin_class })
      fx.messageMarks.splice(i, 1)
      return null
    },
  },
  {
    method: 'POST', re: /^\/unregistered\/holds\/release$/, fn: (_m, _q, b) => {
      const h = fx.trackers.find((x) => x.tracker_host === b.tracker_host && x.hold)
      if (!h) throw notFound('hold')
      if (!h.can_release) throw conflict('this hold ends when the tracker works again')
      Object.assign(h, { released: true, can_release: false }) // the hold itself ends at the next scan
      return { released: h.held }
    },
  },
  {
    method: 'GET', re: /^\/rules$/, fn: () => [...fx.rules].sort((a, b) => (a.is_default ? 1 : 0) - (b.is_default ? 1 : 0) || a.priority - b.priority || a.id - b.id),
  },
  {
    method: 'POST', re: /^\/rules$/, status: 201, fn: (_m, _q, b) => {
      requireStr(b, 'name', 64)
      if (b.action === 'tag' && !b.action_tag) throw invalid('action_tag', 'action_tag is required for the tag action')
      const pats = (b.tracker_patterns as string[]) ?? []
      for (const p of pats) if (!/^(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(p)) throw invalid('tracker_patterns', `"${p}" is not a lowercase host name`)
      const r = { id: nextId++, is_default: false, created_at: nowIso(), updated_at: nowIso(), action_tag: null, min_ratio: null, min_seed_time_hours: null, ...b } as unknown as (typeof fx.rules)[number]
      fx.rules.push(r)
      audit({ event: 'config_changed', message: `Rule "${r.name}" created` })
      return r
    },
  },
  {
    method: 'PATCH', re: /^\/rules\/(\d+)$/, fn: (m, _q, b) => {
      const r = fx.rules.find((x) => x.id === Number(m[1]))
      if (!r) throw notFound('rule')
      if (r.is_default && (b.enabled === false || (Array.isArray(b.tracker_patterns) && b.tracker_patterns.length))) throw conflict('the default rule cannot be disabled or given tracker patterns')
      const action = (b.action ?? r.action) as string
      if (action === 'tag' && !(b.action_tag ?? r.action_tag)) throw invalid('action_tag', 'action_tag is required for the tag action')
      for (const p of (b.tracker_patterns as string[] | undefined) ?? []) if (!/^(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(p)) throw invalid('tracker_patterns', `"${p}" is not a lowercase host name`)
      const fields: string[] = []
      for (const [k, v] of Object.entries(b)) {
        if (v === undefined) continue
        if (v === null && k !== 'min_ratio' && k !== 'min_seed_time_hours' && k !== 'action_tag') continue
        ;(r as unknown as Body)[k] = v
        fields.push(k)
      }
      r.updated_at = nowIso()
      audit({ event: 'config_changed', message: `Rule "${r.name}" changed: ${fields.join(', ')}`, details: { fields } })
      return r
    },
  },
  {
    method: 'DELETE', re: /^\/rules\/(\d+)$/, status: 204, fn: (m) => {
      const r = fx.rules.find((x) => x.id === Number(m[1]))
      if (!r) throw notFound('rule')
      if (r.is_default) throw conflict('the default rule cannot be deleted')
      fx.rules.splice(fx.rules.indexOf(r), 1)
      audit({ event: 'config_changed', message: `Rule "${r.name}" deleted` })
      return null
    },
  },
  { method: 'GET', re: /^\/exclusions$/, fn: () => fx.exclusions },
  {
    method: 'POST', re: /^\/exclusions$/, status: 201, fn: (_m, _q, b) => {
      requireStr(b, 'value')
      const value = String(b.value).trim().toLowerCase()
      if (fx.exclusions.some((e) => e.kind === b.kind && e.value === value)) throw conflict('that exclusion already exists')
      const e: Exclusion = { id: nextId++, kind: b.kind as 'label', value, note: (b.note as string) || null, created_at: nowIso() }
      fx.exclusions.push(e)
      audit({ event: 'config_changed', message: `Exclusion ${e.kind} "${e.value}" added` })
      return e
    },
  },
  {
    method: 'DELETE', re: /^\/exclusions\/(\d+)$/, status: 204, fn: (m) => {
      const i = fx.exclusions.findIndex((x) => x.id === Number(m[1]))
      if (i < 0) throw notFound('exclusion')
      fx.exclusions.splice(i, 1)
      return null
    },
  },
  { method: 'GET', re: /^\/runs$/, fn: (_m, q) => page(fx.runs.filter((r) => !q.get('status') || r.status === q.get('status')), q) },
  { method: 'POST', re: /^\/runs$/, status: 202, fn: (_m, _q, b) => startRun('manual', b.dry_run === true) },
  { method: 'GET', re: /^\/runs\/(\d+)$/, fn: (m) => fx.runs.find((r) => r.id === Number(m[1])) ?? (() => { throw notFound('run') })() },
  {
    method: 'GET', re: /^\/torrents$/, fn: (_m, q) => {
      const s = q.get('q')?.toLowerCase()
      return page(fx.torrents.filter((t) =>
        (!q.get('client_id') || t.client_id === Number(q.get('client_id'))) &&
        (q.get('superseded') === null || String(t.superseded) === q.get('superseded')) &&
        (q.get('arr_only') !== 'true' || t.arr_instance_ids.length > 0) &&
        (!q.get('hash') || t.hash === q.get('hash')?.trim().toLowerCase()) &&
        (!q.get('reason') || t.headline_reason === q.get('reason')) &&
        (q.get('cross_seed') === null || t.is_cross_seed === (q.get('cross_seed') === 'true')) &&
        (!s || t.name.toLowerCase().includes(s))), q)
    },
  },
  {
    method: 'GET', re: /^\/candidates$/, fn: (_m, q) => {
      const st = q.getAll('status')
      const s = q.get('q')?.trim().toLowerCase()
      const isHash = !!s && /^[0-9a-f]{6,64}$/.test(s)
      const tracker = q.get('tracker_host')?.trim().toLowerCase().replace(/\.$/, '')
      const sort = q.get('sort') ?? 'superseded_at'
      const desc = q.get('order') === 'desc'
      const val = (c: Candidate): string | number | null =>
        sort === 'name' ? c.name.toLowerCase() : sort === 'size_bytes' ? c.size_bytes : sort === 'reclaimable_bytes' ? c.reclaimable_bytes : sort === 'eligible_at' ? c.eligible_at : c.superseded_at
      const items = fx.candidates
        .filter((c) =>
          (!st.length || st.includes(c.status)) &&
          (q.get('rare') === null || c.rare === (q.get('rare') === 'true')) &&
          (q.get('would_remove') === null || (autoRemoval(c)?.ready ?? false) === (q.get('would_remove') === 'true')) &&
          (q.get('advance') === null || !!c.advance_approval === (q.get('advance') === 'true')) &&
          (!q.get('kind') || c.kind === q.get('kind')) &&
          (!q.get('client_id') || c.client_id === Number(q.get('client_id'))) &&
          (!q.get('rule_id') || c.rule_id === Number(q.get('rule_id'))) &&
          (!tracker || c.tracker_host === tracker) &&
          (q.get('cross_seed') === null || c.is_cross_seed === (q.get('cross_seed') === 'true')) &&
          (!s || c.name.toLowerCase().includes(s) || c.media.some((m) => m.title.toLowerCase().includes(s)) || (isHash && c.hash.startsWith(s))))
        .sort((a, b) => {
          const x = val(a), y = val(b)
          if (x === null || y === null) return x === y ? a.id - b.id : x === null ? 1 : -1 // nulls last in both orders
          const r = x < y ? -1 : x > y ? 1 : a.id - b.id
          return desc ? -r : r
        })
      return page(items.map(out), q)
    },
  },
  { method: 'GET', re: /^\/candidates\/(\d+)$/, fn: (m) => out(fx.candidates.find((c) => c.id === Number(m[1])) ?? (() => { throw notFound('candidate') })()) },
  { method: 'POST', re: /^\/candidates\/force\/preview$/, fn: (_m, _q, b) => forcePreview(b.items as { id: number }[]) },
  { method: 'POST', re: /^\/candidates\/force$/, status: 202, fn: (_m, _q, b) => confirmForce(String(b.token)) },
  { method: 'GET', re: /^\/candidates\/force\/(\d+)$/, fn: (m) => forces.get(Number(m[1])) ?? (() => { throw notFound('request') })() },
  {
    method: 'POST', re: /^\/candidates\/bulk$/, fn: (_m, _q, b) => {
      const ids = (b.ids as number[]) ?? []
      if (ids.length > 500) throw invalid('ids', 'List should have at most 500 items')
      const verb = b.verb as CandidateVerb
      const updated: number[] = []
      const later: number[] = []
      const errors: { id: number; code: ErrorCode; message: string }[] = []
      for (const id of ids) {
        const c = fx.candidates.find((x) => x.id === id)
        if (!c) { errors.push({ id, code: 'not_found', message: 'candidate not found' }); continue }
        try {
          const a = approvalOf(c)!
          if (verb === 'approve' && b.in_advance === true && !a.can_approve_now && a.can_approve_in_advance) { later.push(id); if (b.preview !== true) approveInAdvance(c); updated.push(id); continue }
          if (verb === 'approve') { if (!a.can_approve_now) throw conflict(a.message); if (c.unregistered && c.kind === 'unregistered' && b.preview !== true) chooseData(c, null) }
          if (b.preview !== true) applyVerb(c, verb)
          updated.push(id)
        } catch (e) { const he = e as HttpErr; errors.push({ id, code: he.code, message: he.message }) }
      }
      const total = (del: boolean) => {
        // a preview shows the defaults: an earlier per-item choice does not count
        const xs = fx.candidates.filter((c) => updated.includes(c.id) && (c.unregistered ? c.unregistered.data_choice === 'delete' : c.delete_data) === del)
        return { count: xs.length, bytes: xs.reduce((n, c) => n + c.size_bytes, 0) }
      }
      const approve_totals = verb === 'approve' ? { torrent_only: total(false), with_data: total(true), in_advance: { count: later.length, bytes: fx.candidates.filter((c) => later.includes(c.id)).reduce((n, c) => n + c.size_bytes, 0) } } : null
      const run = verb === 'approve' && b.preview !== true && updated.length > later.length && !runningRun ? startRun('apply', false) : null
      return { updated, errors, apply_run_id: run?.id ?? null, preview: b.preview === true, approve_totals }
    },
  },
  {
    method: 'POST', re: /^\/candidates\/(\d+)\/(approve|cancel|skip|exclude|reset)$/, fn: (m, _q, b) => {
      const c = fx.candidates.find((x) => x.id === Number(m[1]))
      if (!c) throw notFound('candidate')
      if (m[2] === 'approve' && b.in_advance === true && !approvalOf(c)!.can_approve_now) {
        if (!approvalOf(c)!.can_approve_in_advance) throw conflict(approvalOf(c)!.message)
        if (typeof b.delete_data === 'boolean') chooseData(c, b.delete_data)
        approveInAdvance(c)
        return { candidate: out(c), apply_run_id: null }
      }
      if (m[2] === 'approve') { checkVerb(c, 'approve'); chooseData(c, typeof b.delete_data === 'boolean' ? b.delete_data : null) }
      applyVerb(c, m[2] as CandidateVerb)
      const run = m[2] === 'approve' && !runningRun ? startRun('apply', false) : null
      return { candidate: out(c), apply_run_id: run?.id ?? null }
    },
  },
  {
    method: 'GET', re: /^\/audit$/, fn: (_m, q) => {
      const ev = q.getAll('event')
      const since = q.get('since')
      const until = q.get('until')
      const h = q.get('hash')?.toLowerCase()
      const run = q.get('run_id')
      const dry = q.get('include_dry_run') !== 'false'
      return page(fx.audit.filter((a) => (!ev.length || ev.includes(a.event)) && (!h || a.hash === h) && (!run || a.run_id === Number(run)) && (!since || a.ts >= since) && (!until || a.ts <= until) && (dry || !a.dry_run) && (!q.get('group') || a.group === q.get('group'))), q)
    },
  },
  { method: 'GET', re: /^\/dashboard$/, fn: () => dashboard() },
]

// Demo switches for UI states: ?mock_fail=/dashboard (HTTP 500 for paths with that prefix), ?mock_empty=1.
const FAIL = new URLSearchParams(window.location.search).get('mock_fail')
// ?mock_host=bad: every request gets the Host-check rejection (400 invalid_host).
const BAD_HOST = new URLSearchParams(window.location.search).get('mock_host') === 'bad'
// ?mock_mode=manual|auto starts the mock in that mode (state is in memory and resets on reload).
// ?mock_plex=down makes the Plex server fail (token rejected).
if (new URLSearchParams(window.location.search).get('mock_plex') === 'down' && fx.mediaServers[0]) fx.mediaServers[0].last_error = 'Plex rejected the token (HTTP 401)'
// ?mock_noscheduler=1: process started without a scheduler (next_run_at null although the setting is on).
const NO_SCHEDULER = !!new URLSearchParams(window.location.search).get('mock_noscheduler')
// File-list indexing: qBittorrent is still indexing by default, and with two clients that defers every
// data-deleting candidate (SPEC 4.4). ?mock_indexed=1 starts with every client fully indexed.
if (new URLSearchParams(window.location.search).get('mock_indexed')) for (const c of fx.clients) c.file_lists_indexed = c.file_lists_total
else {
  const pending = fx.clients.filter((c) => c.enabled && c.file_lists_indexed < c.file_lists_total)
  const msg = `still indexing file lists (${pending.map((c) => `${c.name} ${c.file_lists_indexed.toLocaleString('en-US')} of ${c.file_lists_total.toLocaleString('en-US')}`).join('; ')}); data is not deleted until every torrent's file list is known`
  if (pending.length) for (const c of fx.candidates) if (c.delete_data && ['eligible', 'pending_approval', 'approved'].includes(c.status)) c.reasons = [...c.reasons, { code: 'file_lists_incomplete', message: msg }]
}
/** SPEC 6.7: one approved in advance that waits, one that is ready, one whose approval was withdrawn. */
function demoAdvance() {
  const [a, b, w] = ['Weekly.Bulletin.S05E07', 'Weekly.Bulletin.S05E08', 'Weekly.Bulletin.S05E09'].map((n) => fx.candidates.find((c) => c.name.startsWith(n)))
  if (!a || !b || !w) return
  approveInAdvance(a)
  a.advance_approval!.ready_at_when_approved = new Date(Date.parse(a.eligible_at!) - 48 * HOUR).toISOString()
  approveInAdvance(b)
  Object.assign(b, { status: 'approved', decision: 'eligible', reasons: [{ code: 'eligible', message: 'Seed time 19 d >= 14 d' }, { code: 'awaits_daily_check', message: 'Approved in advance; the next daily check removes it' }] })
  w.approval_revoked = { at: fx.iso(5 * HOUR), cause: 'more_unaccounted_files', from_action: 'remove_with_data', to_action: null, in_advance: true, message: 'Your approval was withdrawn: 1 video file in it was never imported, and you were shown none when you approved.' }
  w.unaccounted_files = 1
  w.requires_approval = true
}
const START_MODE = new URLSearchParams(window.location.search).get('mock_mode')
if (START_MODE === 'manual' || START_MODE === 'auto') {
  fx.settings.mode = START_MODE
  if (START_MODE === 'manual') demoAdvance()
  for (const c of fx.candidates) if (c.status === 'eligible' && (START_MODE === 'manual' || c.requires_approval)) c.status = 'pending_approval'
}
// ?mock_hold=list_dropped|list_empty|daemon_changed|list_unstable: Deluge's torrent list is not trusted (SPEC 4.6).
const HOLD = new URLSearchParams(window.location.search).get('mock_hold')
if (HOLD) {
  const listed = HOLD === 'list_empty' ? 0 : HOLD === 'list_dropped' ? 412 : 3391
  fx.clients[0].list_hold = { reason: HOLD as 'list_empty', known: 3400, listed, missing: 3400 - listed, since: fx.iso(1.4 * 3600_000), last_seen_at: fx.iso(0.4 * 3600_000), accepted: false, can_accept: HOLD !== 'list_unstable' }
  fx.clients[0].last_error = `torrent list not trusted: ${listed} of 3400 known torrents listed`
}
// ?mock_prowlarr=none|down, ?mock_log=down: not set up, or not answering.
const PW = new URLSearchParams(window.location.search).get('mock_prowlarr')
if (PW === 'none') fx.prowlarr.current = null
if (PW === 'down' && fx.prowlarr.current) fx.prowlarr.current.last_error = 'Prowlarr did not answer within 30 seconds.'
if (new URLSearchParams(window.location.search).get('mock_log') === 'down') fx.logging.status = { queued: 212, sent: 1284, dropped: 37, last_sent_at: fx.iso(3 * 3600_000), last_error: 'Connection refused by logs.example.org', last_error_at: fx.iso(120_000) }
// ?mock_unregistered=off: the check is off (the real default).
if (new URLSearchParams(window.location.search).get('mock_unregistered') === 'off') {
  fx.settings.clean_unregistered = false
  fx.candidates.splice(0, fx.candidates.length, ...fx.candidates.filter((c) => c.kind === 'superseded'))
}
if (new URLSearchParams(window.location.search).get('mock_empty')) {
  for (const l of [fx.instances, fx.clients, fx.mediaServers, fx.candidates, fx.torrents, fx.runs, fx.audit, fx.exclusions] as unknown[][]) l.length = 0
  fx.rules.splice(0, fx.rules.length, ...fx.rules.filter((r) => r.is_default))
}

function handle(req: RawRequest): RawResponse {
  if (BAD_HOST) return { status: 400, body: { error: { code: 'invalid_host', message: 'Host header not allowed; set ARRJANITOR_ALLOWED_HOSTS to the name you use', details: null } } }
  if (FAIL && req.path.startsWith(FAIL)) return { status: 500, body: { error: { code: 'internal_error', message: 'Simulated server error (mock_fail)', details: null } } }
  const route = routes.find((r) => r.method === req.method && r.re.test(req.path))
  if (!route) return { status: 404, body: { error: { code: 'not_found', message: `no mock for ${req.method} ${req.path}`, details: null } } }
  try {
    if (!route.public) {
      if (!auth.setup) throw new HttpErr(401, 'setup_required', 'setup required')
      if (!auth.loggedIn) throw new HttpErr(401, 'unauthorized', 'not authenticated')
      if (req.method !== 'GET' && req.headers['X-CSRF-Token'] !== CSRF) throw new HttpErr(403, 'csrf_failed', 'missing or invalid X-CSRF-Token header')
    }
    const body = route.fn(req.path.match(route.re)!, req.query, (req.body ?? {}) as Body)
    // Return copies so UI code cannot mutate mock state by accident.
    return { status: route.status ?? 200, body: body === null ? null : structuredClone(body) }
  } catch (e) {
    if (e instanceof HttpErr) return { status: e.status, body: { error: { code: e.code, message: e.message, details: e.details } } }
    return { status: 500, body: { error: { code: 'internal_error', message: String(e), details: null } } }
  }
}

export const mockTransport: Transport = (req) =>
  new Promise((resolve) => window.setTimeout(() => resolve(handle(req)), LATENCY_MS * (0.5 + Math.random())))
// ?mock_blind=1: the site of a tracker cannot be checked.
if (new URLSearchParams(window.location.search).get('mock_blind')) {
  const p = fx.pairs.find((x) => x.tracker_host === 'tracker.public.example')!
  Object.assign(p, { cannot_check: true, failing_since: new Date(Date.now() - 4 * 24 * HOUR).toISOString(), problem: `cannot be checked: on 4 days in a row none of the working torrents that were looked for (8 so far) was found on '${p.indexer_name}'. Is this the right site for the tracker?` })
  for (const c of fx.candidates.filter((x) => x.kind === 'unregistered' && x.tracker_host === p.tracker_host && x.listing))
    c.listing = { contradicts: false, next_check_at: new Date(Date.now() + 20 * HOUR).toISOString(), checks: [4, 28, 52].map((h) => ({ checked_at: new Date(Date.now() - h * HOUR).toISOString(), verdict: 'no_answer', cause: 'control_failed', indexer_name: p.indexer_name!, message: 'a working torrent of this tracker was not found either, so the search proves nothing' })) }
}
// ?mock_expires=1: holds after a suspected outage end by themselves.
if (new URLSearchParams(window.location.search).get('mock_expires')) fx.settings.outage_hold_expires = true
