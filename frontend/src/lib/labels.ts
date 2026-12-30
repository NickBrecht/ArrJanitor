// Human wording for API enums (SPEC 5, 6). Keep wording aligned with the spec.
import type {
  ArrKind,
  AuditEvent,
  Candidate,
  Dashboard,
  CandidateKind,
  CandidateStatus,
  CandidateVerb,
  ClientKind,
  ClientListHold,
  MediaServerKind,
  MediaStatus,
  Mode,
  ReasonCode,
  RuleAction,
  Rule,
  Run,
  RunStatus,
  RunTrigger,
} from '../api/types'
import { formatBytes, formatCount, formatHours, formatRatio, formatRelative, plural } from './format'

export type Tone = 'ok' | 'warn' | 'danger' | 'info' | 'muted' | 'accent'

export const MODE_LABEL: Record<Mode, string> = {
  report: 'Report only',
  manual: 'Manual approval',
  auto: 'Automatic',
}
export const MODE_TONE: Record<Mode, Tone> = { report: 'info', manual: 'warn', auto: 'danger' }
export const MODE_HELP: Record<Mode, string> = {
  report: 'Scans and reports candidates. Nothing is ever removed, paused or tagged.',
  manual: 'Candidates that pass every safety rule wait in the review queue. Approving one runs its action.',
  auto: 'Candidates that pass every safety rule are acted on automatically on each run, up to the per-run cap.',
}

export const STATUS_LABEL: Record<CandidateStatus, string> = {
  waiting: 'Waiting',
  eligible: 'Eligible',
  pending_approval: 'Pending approval',
  approved: 'Approved',
  skipped: 'Skipped',
  excluded: 'Excluded',
  done: 'Done',
  failed: 'Failed',
  gone: 'Gone',
  not_superseded: 'Not superseded',
  kept: 'Kept',
}
export const STATUS_TONE: Record<CandidateStatus, Tone> = {
  waiting: 'info',
  eligible: 'accent',
  pending_approval: 'warn',
  approved: 'warn',
  skipped: 'muted',
  excluded: 'muted',
  done: 'ok',
  failed: 'danger',
  gone: 'muted',
  not_superseded: 'muted',
  kept: 'muted',
}
export const STATUS_HELP: Record<CandidateStatus, string> = {
  waiting: 'Superseded, but not ready yet: something below still has to happen first.',
  eligible: 'Passes every safety rule.',
  pending_approval: 'Passes every safety rule and waits for your approval.',
  approved: 'Approved; the action runs in the next apply run.',
  skipped: 'You skipped it. It stays skipped until reset.',
  excluded: 'You excluded it by hash. It is never acted on.',
  done: 'The action was carried out.',
  failed: 'The action failed. In manual mode it needs a new approval.',
  gone: 'The torrent is no longer in the download client.',
  not_superseded: 'No longer superseded (for example re-imported).',
  kept: 'Kept by an exclusion or the cross-seed policy.',
}
/** Status help that depends on the mode (SPEC 6.6): what happens next to an eligible / pending candidate. */
export function statusHelp(status: CandidateStatus, mode: Mode | null, kind: CandidateKind = 'superseded', requiresApproval = false): string {
  if (kind === 'unregistered') return unregisteredStatusHelp(status, mode)
  if (status === 'pending_approval' && mode === 'auto' && requiresApproval) return 'Passes every safety rule, but needs your approval, in automatic mode too.'
  if (status === 'eligible') {
    if (mode === 'auto') return 'Passes every safety rule. Automatic mode: its action runs in the next scan.'
    if (mode === 'manual') return 'Passes every safety rule. Manual approval mode: it moves to Pending approval when the queue is refreshed.'
    return 'Passes every safety rule. Report-only mode: nothing will be done.'
  }
  if (status === 'pending_approval' && mode === 'auto') return 'Passes every safety rule. Automatic mode: its action runs in the next scan without approval.'
  if (status === 'pending_approval' && mode === 'report') return STATUS_HELP_REPORT
  return STATUS_HELP[status]
}

/** Said wherever an unregistered torrent waits: nothing is owed to the tracker. */
export const MAKING_SURE = 'You owe no seeding for it. This wait only makes sure that the tracker is not just having an outage.'
export const MAKING_SURE_SHORT = 'No seeding owed; ruling out an outage of the tracker:'

/** Unregistered torrents (SPEC 5.7 U8): no tracker rule applies, and each one needs an approval, in automatic mode too. */
function unregisteredStatusHelp(status: CandidateStatus, mode: Mode | null): string {
  if (status === 'waiting') return MAKING_SURE
  if (status === 'eligible') return mode === 'report' ? 'Ready for your decision. Report-only mode: nothing will be done.' : 'Ready. It needs your approval.'
  if (status === 'pending_approval') return mode === 'report' ? STATUS_HELP_REPORT : 'Ready. It is removed only if you approve it, in automatic mode too.'
  if (status === 'not_superseded') return 'The tracker lists the torrent again, or the check was turned off.'
  return STATUS_HELP[status]
}
const STATUS_HELP_REPORT = 'Was waiting for approval; report-only mode does nothing with it.'

/** "Not superseded" makes no sense for a torrent that was a candidate because its tracker had deleted it. */
export function statusLabel(status: CandidateStatus, kind: CandidateKind = 'superseded'): string {
  if (kind === 'unregistered' && status === 'waiting') return 'Making sure' // "Waiting" reads like a seeding duty
  return kind === 'unregistered' && status === 'not_superseded' ? 'No longer unregistered' : STATUS_LABEL[status]
}

export const ALL_STATUSES = Object.keys(STATUS_LABEL) as CandidateStatus[]

export const ACTION_LABEL: Record<RuleAction, string> = {
  remove_with_data: 'Remove torrent and data',
  remove_keep_data: 'Remove torrent, keep data',
  pause: 'Pause',
  tag: 'Add label/tag only',
}
export const ACTION_TONE: Record<RuleAction, Tone> = {
  remove_with_data: 'danger',
  remove_keep_data: 'warn',
  pause: 'info',
  tag: 'info',
}

export const VERB_LABEL: Record<CandidateVerb, string> = {
  approve: 'Approve',
  cancel: 'Cancel approval',
  skip: 'Skip',
  exclude: 'Exclude',
  reset: 'Reset',
}

export const REASON_LABEL: Record<ReasonCode, string> = {
  not_grabbed_by_arr: 'Not grabbed by Sonarr/Radarr',
  never_imported: 'Never imported',
  still_current: 'Still in use by the library',
  current_file_unmatched: 'Current file could not be attributed',
  media_file_missing: 'Library file missing',
  media_removed: 'Removed from library',
  in_arr_queue: 'Still in the arr queue',
  instance_unavailable: 'An instance was unavailable',
  still_in_media_server: 'Still listed in media server',
  media_server_unavailable: 'Media server unavailable',
  not_complete: 'Download not complete',
  superseded: 'Superseded',
  superseded_cross_seed: 'Superseded cross-seed',
  cross_seed_unmatched: 'Cross-seed: not every file matched',
  cross_seed_parent_not_superseded: 'Cross-seed: original not superseded',
  excluded_label: 'Excluded by label',
  excluded_hash: 'Excluded by hash',
  grace_not_elapsed: 'Grace period not elapsed',
  seed_time_not_met: 'Seed time not met',
  ratio_not_met: 'Ratio not met',
  seed_data_unknown: 'Seed data unknown',
  cross_seed_skipped: 'Cross-seed: skipped',
  cross_seed_data_kept: 'Cross-seed: data kept',
  possible_linked_copy: 'Possible linked copy: data kept',
  unread_client_data_kept: 'Data kept: an unread client may use it',
  file_list_unusable: 'File list unusable: data never deleted',
  group_waiting: 'Waiting for torrents with the same data',
  group_incomplete: 'Group not complete this run',
  eligible: 'Eligible',
  cap_reached: 'Per-run cap reached',
  not_approved: 'Not approved yet',
  report_mode: 'Report-only mode',
  file_lists_incomplete: 'Waiting for file-list indexing',
  no_tracker_host: 'No tracker reported',
  vanished_sharer: 'A torrent with the same files disappeared',
  awaits_full_scan: 'Ready at the next full scan',
  awaits_daily_check: 'Approved, removed by the next daily check',
  unregistered_still_listed: 'Still listed on the site',
  listing_absent: 'Not found on the site',
  listing_maybe: 'Perhaps still on the site',
  listing_no_answer: 'The site gave no answer',
  rare_torrent: 'Rare: few seeders',
  seeders_unknown: 'Number of seeders not known',
  auto_data_not_kept: 'Its files would be deleted',
  auto_not_confirmed: 'Not confirmed twice by the site',
  auto_few_others: 'Too few other torrents work there',
  unregistered: 'Unregistered',
  unregistered_not_persistent: 'Not confirmed for long enough yet',
  unregistered_tracker_hold: 'On hold: the tracker may have a problem',
  unregistered_tracker_unhealthy: 'The tracker has problems',
  unaccounted_files: 'Video files never imported',
  unregistered_other_trackers: 'Other trackers may still have it',
  unregistered_not_confirmed: 'Tracker not checked in this scan',
  unregistered_data_kept: 'Files kept',
}
const BLOCKING: ReasonCode[] = [
  'grace_not_elapsed',
  'seed_time_not_met',
  'ratio_not_met',
  'seed_data_unknown',
  'excluded_label',
  'excluded_hash',
  'cross_seed_skipped',
  'still_current',
  'current_file_unmatched',
  'still_in_media_server',
  'media_server_unavailable',
  'file_lists_incomplete',
  'cross_seed_unmatched',
  'cross_seed_parent_not_superseded',
  'group_waiting',
  'no_tracker_host',
  'vanished_sharer',
  'unregistered_not_persistent',
  'unregistered_tracker_hold',
  'unregistered_tracker_unhealthy',
  'unregistered_other_trackers',
  'unregistered_not_confirmed',
  'unaccounted_files',
  'unregistered_still_listed',
  'rare_torrent',
  'seeders_unknown',
]
export function reasonTone(code: ReasonCode): Tone {
  if (code === 'eligible' || code === 'unregistered' || code === 'superseded' || code === 'superseded_cross_seed') return 'accent'
  if (code === 'cross_seed_data_kept' || code === 'possible_linked_copy' || code === 'unread_client_data_kept' || code === 'file_list_unusable') return 'warn'
  if (BLOCKING.includes(code)) return 'warn'
  return 'muted'
}

export const MEDIA_STATUS_LABEL: Record<MediaStatus, string> = {
  current: 'Still current',
  replaced: 'Replaced',
  missing: 'File missing',
  removed: 'Removed',
  unknown: 'Unknown',
}
export const MEDIA_STATUS_TONE: Record<MediaStatus, Tone> = {
  current: 'warn',
  replaced: 'ok',
  missing: 'muted',
  removed: 'muted',
  unknown: 'warn',
}

export const RUN_STATUS_TONE: Record<RunStatus, Tone> = {
  running: 'info',
  succeeded: 'ok',
  partial: 'warn',
  failed: 'danger',
}
export const RUN_STATUS_LABEL: Record<RunStatus, string> = {
  running: 'Running',
  succeeded: 'Succeeded',
  partial: 'Partial',
  failed: 'Failed',
}

/** What started a run. */
export const TRIGGER_LABEL: Record<RunTrigger, string> = { scheduled: 'by schedule', manual: 'started by you', apply: 'after an approval', daily_check: 'daily check', force: 'removal ahead of time', recheck: 'by schedule' }

export const EVENT_LABEL: Record<AuditEvent, string> = {
  run_started: 'Run started',
  run_finished: 'Run finished',
  candidate_status: 'Status change',
  action: 'Action',
  user_decision: 'User decision',
  config_changed: 'Config changed',
  group_aborted: 'Group stopped',
  client_list_held: 'Client list on hold',
  client_list_accepted: 'Client list accepted',
  tracker_hold_started: 'Tracker on hold',
  tracker_hold_ended: 'Tracker hold ended',
  removal_confirmed: 'Removal checked',
  approval_withdrawn: 'Approval withdrawn',
  daily_check: 'Daily check',
  force: 'Removed ahead of time',
  listing_contradiction: 'Site and tracker disagree',
  would_remove: 'Would have been removed',
  auth: 'Auth',
}
export const ALL_EVENTS = Object.keys(EVENT_LABEL) as AuditEvent[]

/** "Still listed in Plex: Movie (2020)" for candidates kept by a media server, else null. */
export function mediaServerHeadline(c: Candidate): string | null {
  const listed = c.media_server_checks.find((s) => s.listed)
  if (listed) return `Still listed in ${listed.server_name}: ${listed.matches[0]?.item_title ?? 'an item'}`
  if (c.reasons.some((r) => r.code === 'media_server_unavailable')) return 'Media server unavailable: kept until it can be checked'
  return null
}

/** Short line under a candidate's status: why it is held back, when that is not obvious from the status. */
export function candidateHeadline(c: Candidate): string | null {
  const ms = mediaServerHeadline(c)
  if (ms) return ms
  for (const code of ['unregistered_still_listed', 'no_tracker_host', 'vanished_sharer', 'unregistered_tracker_unhealthy', 'unregistered_tracker_hold', 'unregistered_other_trackers', 'unregistered_not_confirmed', 'awaits_full_scan'] as const)
    if (c.reasons.some((r) => r.code === code)) return REASON_LABEL[code]
  if (c.reasons.some((r) => r.code === 'file_lists_incomplete')) return REASON_LABEL.file_lists_incomplete
  if (c.reasons.some((r) => r.code === 'group_waiting')) return REASON_LABEL.group_waiting
  if (c.reasons.some((r) => r.code === 'file_list_unusable')) return REASON_LABEL.file_list_unusable
  if (c.reasons.some((r) => r.code === 'unread_client_data_kept')) return REASON_LABEL.unread_client_data_kept
  return null
}

  // Wording follows SPEC 4.4.
export function indexingText(clientName: string, indexed: number, total: number): string {
  return `Indexing file lists for ${clientName}: ${formatCount(indexed)} of ${formatCount(total)} torrents. Torrents are not deleted until indexing is complete; this takes a few scans on large clients.`
}
export const INDEXING_MULTI_CLIENT_NOTE =
  'With several download clients, deleting data waits until every client is indexed: a torrent in one client can share files with a torrent in another, so one unindexed client holds back data deletion everywhere.'

export const MEDIA_SERVER_LABEL: Record<MediaServerKind, string> = { plex: 'Plex' }
export const ARR_LABEL: Record<ArrKind, string> = { sonarr: 'Sonarr', radarr: 'Radarr' }
export const CLIENT_LABEL: Record<ClientKind, string> = {
  deluge: 'Deluge',
  qbittorrent: 'qBittorrent',
  transmission: 'Transmission',
}

export function resultTone(result: string | null | undefined): Tone {
  switch (result) {
    case 'ok':
    case 'succeeded':
      return 'ok'
    case 'failed':
    case 'aborted':
      return 'danger'
    case 'dry_run':
      return 'info'
    case 'gone':
    case 'partial':
      return 'warn'
    default:
      return 'muted'
  }
}

/**
 * Verbs the UI offers per status (SPEC 6.6). The server is the authority and answers 409 otherwise.
 * approve: pending_approval/failed, manual mode only (with `requires_approval`: in automatic mode too). cancel: approved.
 * reset: skipped/excluded (removes the hash exclusion).
 */
const STICKY: CandidateStatus[] = ['skipped', 'excluded', 'done', 'gone']
export function allowedVerbs(status: CandidateStatus, mode: Mode, requiresApproval = false): CandidateVerb[] {
  const v: CandidateVerb[] = []
  if ((mode === 'manual' || (mode === 'auto' && requiresApproval)) && (status === 'pending_approval' || status === 'failed')) v.push('approve')
  if (!STICKY.includes(status)) v.push('skip')
  if (status !== 'excluded' && status !== 'done' && status !== 'gone') v.push('exclude')
  if (status === 'approved') v.push('cancel')
  if (status === 'skipped' || status === 'excluded') v.push('reset')
  return v
}

export function seedSummary(r: Pick<Rule, 'min_seed_time_hours' | 'min_ratio' | 'seed_requirement'>): string {
  const parts: string[] = []
  if (r.min_seed_time_hours !== null) parts.push(`seed ≥ ${formatHours(r.min_seed_time_hours)}`)
  if (r.min_ratio !== null) parts.push(`ratio ≥ ${formatRatio(r.min_ratio)}`)
  if (!parts.length) return 'No seed requirement'
  return parts.join(r.seed_requirement === 'all' ? ' and ' : ' or ')
}

/** A check of the list asks no Sonarr, Radarr or Plex, so it can say nothing about what was replaced. */
function recheckSummary(s: Run['stats']): string {
  if (!s.evaluated) return `${plural(s.torrents_seen, 'torrent')} looked at; what is ready is decided again after the next full scan`
  const parts = [`${plural(s.torrents_seen, 'torrent')} looked at`, `${s.eligible} ready`, `${s.waiting} waiting`]
  if (s.unregistered) parts.push(`${s.unregistered} unregistered`)
  if (s.would_remove) parts.push(`${s.would_remove} would have been removed automatically`)
  if (s.approvals_withdrawn) parts.push(`${plural(s.approvals_withdrawn, 'approval')} withdrawn`)
  return parts.join(' · ')
}

export function runSummary(r: Run): string {
  const s = r.stats
  if (r.trigger === 'recheck' && r.failures.length === 0) return recheckSummary(s)
  // Partial runs: detection was not trusted, so 0 superseded is not a statement about the library.
  if (!s.evaluated) {
    const names = r.failures.map((f) => f.name).join(', ')
    return `Not evaluated (partial run)${names ? `: ${names} could not be read` : ''} · ${plural(s.torrents_seen, 'torrent')} seen`
  }
  const parts = [`${plural(s.torrents_seen, 'torrent')} seen`, `${s.arr_grabbed} grabbed by Sonarr/Radarr`]
  if (s.cross_seeds) parts.push(plural(s.cross_seeds, 'cross-seed'))
  parts.push(`${s.superseded} superseded`, `${s.eligible} eligible`, `${s.waiting} waiting`)
  if (s.unregistered) parts.push(`${s.unregistered} unregistered`)
  if (s.kept_by_media_server) parts.push(`${s.kept_by_media_server} kept by media server`)
  if (s.waiting_for_indexing) parts.push(`${s.waiting_for_indexing} waiting for file-list indexing`)
  if (s.actions_ok || s.actions_failed) parts.push(`${s.actions_ok} actions OK, ${s.actions_failed} failed`)
  if (s.removals_unconfirmed) parts.push(`${plural(s.removals_unconfirmed, 'removal')} not confirmed yet`)
  if (s.actions_aborted > 0) parts.push(`${s.actions_aborted} not attempted`)
  if (s.actions_dry_run) parts.push(`${s.actions_dry_run} dry-run actions`)
  if (s.removed_in_advance) parts.push(`${s.removed_in_advance} approved in advance removed`)
  if (s.forced) parts.push(`${s.forced} removed ahead of time`)
  if (s.would_remove) parts.push(`${s.would_remove} would have been removed automatically`)
  if (s.approvals_withdrawn) parts.push(`${plural(s.approvals_withdrawn, 'approval')} withdrawn`)
  if (s.bytes_freed) parts.push(`${formatBytes(s.bytes_freed)} freed`)
  return parts.join(' · ')
}

type SourceFailure = Run['failures'][number]
const LIST_HOLD_CODES: Record<ClientListHold['reason'], true> = { list_empty: true, list_dropped: true, daemon_changed: true, list_unstable: true }

/** Plain-language explanation of one source failure in a run. */
export function failureHint(f: SourceFailure): string {
  if (f.source_kind === 'media_server')
    return `${f.name} could not be read, so ArrJanitor cannot tell whether it still lists these files. Every torrent stays kept until ${f.name} answers again; check its URL, token and that it is running (Media servers → Test).`
  if (f.code && f.code in LIST_HOLD_CODES) return `${f.name} was read, but its torrent list cannot be trusted, so nothing was changed. See the note at the top of the page.`
  if (f.source_kind === 'client' && f.error.startsWith('file list fetch failed'))
    return `The file lists of some torrents could not be read from ${f.name}. Without them ArrJanitor cannot match files safely, so nothing was decided this run. It retries on the next run; a large client may need a longer timeout (Download clients → Edit).`
  if (f.source_kind === 'client') return `${f.name} could not be read. Check its URL and password (Download clients → Test).`
  if (f.source_kind === 'arr') return `${f.name} could not be read. Check its URL and API key (Instances → Test).`
  return `${f.name} could not be read.`
}

/** Why a partial run changed nothing (SPEC: candidate lifecycle is frozen while any source failed). */
export const PARTIAL_RUN_HELP = 'Partial run: at least one source could not be read, so to stay safe nothing was removed and no candidate changed status. The next run tries again.'

/** Plain sentence for a mode-change re-plan audit entry (details.moved = {"eligible -> pending_approval": 30}). */
export function replanSummary(moved: Record<string, number>): string {
  const parts = Object.entries(moved).map(([k, n]) => {
    const [from, to] = k.split(' -> ') as [CandidateStatus, CandidateStatus]
    return `${n} ${STATUS_LABEL[from] ?? from} → ${STATUS_LABEL[to] ?? to}`
  })
  return parts.length ? `Queue updated: ${parts.join(', ')}.` : 'The queue needed no changes.'
}

/** Official Plex support articles (plain external links; the app fetches nothing from them). */
export const PLEX_HELP = {
  trash: 'https://support.plex.tv/articles/200289326-emptying-library-trash/',
  scan: 'https://support.plex.tv/articles/200289306-scanning-vs-refreshing-a-library/',
} as const

/** "as of the last evaluated run, 3 h ago" when the latest run was partial (its verdicts are the previous run's). */
export function staleNote(d: (Pick<Dashboard, 'last_run'> & { evaluated_at?: string | null }) | null | undefined, now = Date.now()): string | null {
  if (!d?.last_run || d.last_run.stats.evaluated) return null
  return d.evaluated_at ? `as of the last evaluated run, ${formatRelative(d.evaluated_at, now)}` : 'from before the latest (partial) run'
}

/** Dashboard space with an uncertain part (SPEC 6.4: hardlinked cross-seeds may keep the blocks): "up to 12.6 GiB". */
export function upTo(total: number, uncertain: number): string {
  return uncertain > 0 ? `up to ${formatBytes(total)}` : formatBytes(total)
}
export const MAY_NOT_FREE_HELP = 'Data is deleted, but another torrent in the same client has the same files in another folder. If it is a hardlink, the space is freed only when that torrent is removed too.'
export const HARDLINKS_LABEL = 'My cross-seeds use hardlinks or copies (not symlinks)'
export const HARDLINKS_WARNING = "Turn this on only if your cross-seed tool links files with hardlinks or copies them. If it uses symlinks, leave it off: deleting the original's data would break the cross-seed."

/** Server reason messages can carry raw enum values ("action: remove_with_data", "headline still_current"):
 * show the human labels instead. Only underscore codes and "action: <value>" are replaced, so plain words stay. */
export function humanizeMessage(msg: string): string {
  return msg
    .replace(/^recheck\b/i, 'Check of the list:')
    .replace(/\baction: (pause|tag)\b/g, (_m, a: RuleAction) => `action: ${ACTION_LABEL[a]}`)
    .replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (w) => (w in ACTION_LABEL ? ACTION_LABEL[w as RuleAction] : w in REASON_LABEL ? REASON_LABEL[w as ReasonCode].toLowerCase() : w in STATUS_LABEL ? STATUS_LABEL[w as CandidateStatus].toLowerCase() : w in TRIGGER_LABEL ? TRIGGER_LABEL[w as RunTrigger] : w))
}

export const CLEAN_CROSS_SEEDS_LABEL = 'Clean up cross-seeds'
export const CLEAN_CROSS_SEEDS_HELP =
  "A torrent Sonarr/Radarr did not grab (a cross-seed) is removed only when every file in it is proven to be an old version by superseded torrents they did grab. Each cross-seed follows its own tracker's rule (seed time, ratio, grace). Torrents that share the same data are removed together: an original that is ready may wait for its cross-seeds, so the data is deleted once, when all of them are ready."
export const CROSS_SEED_BADGE_HELP = 'Not grabbed by Sonarr/Radarr: the same files as the torrents listed under "Cross-seed of".'

const RESULT_LABEL: Record<string, string> = { ok: 'OK', succeeded: 'Succeeded', failed: 'Failed', dry_run: 'Dry run', gone: 'Gone', aborted: 'Stopped', partial: 'Partial', running: 'Running' }
/** Action/run result values as words ("dry_run" -> "Dry run", "aborted" -> "Stopped"). */
export function resultLabel(result: string): string {
  return RESULT_LABEL[result] ?? result
}

/** Data group ids are long: "g-7f3a91…". */
export const shortGroup = (g: string) => (g.length > 10 ? `${g.slice(0, 8)}…` : g)

/** A client could not give the size of some files; ArrJanitor asks again every scan. */
export function fileSizesUnknownText(n: number | null | undefined): string | null {
  return n && n > 0 ? `${plural(n, 'file size')} unknown; asked again every scan` : null
}
