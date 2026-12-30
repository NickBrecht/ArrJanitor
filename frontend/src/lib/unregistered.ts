// Wording and small calculations for unregistered torrents (SPEC 5.7) and client list holds (SPEC 4.6).
import type { Candidate, ClientListHold, Dashboard, Settings, TrackerClass, TrackerHealth, TrackerMessage } from '../api/types'
import { formatCount, formatDate, formatHours, plural } from './format'

/** "1 torrent", "3,400 torrents" */
export const count = (n: number) => `${formatCount(n)} ${n === 1 ? 'torrent' : 'torrents'}`

export const UNREGISTERED_BADGE_HELP = 'The tracker says that it no longer has this torrent.'
export const CLEAN_UNREGISTERED_LABEL = 'Find torrents that their tracker has deleted'
export const CLEAN_UNREGISTERED_HELP =
  'Trackers delete torrents, for example when a better version replaces them. Your client keeps them, but usually nobody downloads from you any more. ArrJanitor lists these torrents separately, and removes one only after you approve it, in automatic mode too.'
export const NO_SEEDING_RULES = 'Seed time, ratio and grace rules do not apply here: the tracker no longer has the torrent, so there is nothing left to seed for it.'

type Persist = Pick<NonNullable<Candidate['unregistered']>, 'scans' | 'required_scans' | 'confirmed_from'>

/** What is still missing before the tracker's answer counts as final; both parts must be done. */
export function persistence(u: Persist, now: number): { scansLeft: number; hoursLeft: number; done: boolean; text: string } {
  const scansLeft = Math.max(0, u.required_scans - u.scans)
  const hoursLeft = Math.max(0, (new Date(u.confirmed_from).getTime() - now) / 3_600_000)
  const parts = [scansLeft ? plural(scansLeft, 'more scan') : '', hoursLeft ? formatHours(Math.max(hoursLeft, 1 / 60)) : ''].filter(Boolean)
  return { scansLeft, hoursLeft, done: !parts.length, text: parts.length ? `${parts.join(' and ')} still needed` : 'Seen long enough' }
}

export interface FilesPlan {
  deleted: boolean
  label: string
  why: string
}
/** Whether approving also deletes the files, and why. `delete_data` is what the server would do now. */
export function filesPlan(c: Pick<Candidate, 'delete_data' | 'reasons' | 'unregistered'>): FilesPlan {
  const u = c.unregistered
  const chosen = u?.delete_data_chosen ?? null
  if (c.delete_data)
    return {
      deleted: true,
      label: 'Files deleted too',
      why: chosen ? 'You chose to delete the files too.' : 'Sonarr/Radarr imported these files and replaced all of them with newer ones.',
    }
  // The label already says that the files are kept.
  const reason = c.reasons.find((r) => r.code === 'unregistered_data_kept')?.message.replace(/^The data is kept: (.)/, (_m, x: string) => x.toUpperCase())
  return {
    deleted: false,
    label: 'Files kept',
    why: chosen === false ? 'You chose to keep the files.' : (reason ?? (u?.data_choice === 'keep_required' ? 'Something still uses these files.' : 'Nothing proves that these files are no longer wanted.')),
  }
}

type HoldSettings = Pick<Settings, 'outage_hold_expires' | 'outage_hold_days'>
const FINE_AGAIN = 'until the tracker is fine again or you release it'
/** How long a hold lasts. The server gives a date only while holds end by themselves (setting outage_hold_expires). */
export const holdEnd = (until: string | null | undefined): string => (until ? `until ${formatDate(until)}, or until you release it` : FINE_AGAIN)
export const HOLD_EXPIRES_LABEL = 'Let go of torrents after a suspected outage'
/** One sentence for each state of the setting. */
export const holdExpiresHelp = (on: boolean, days: number | null): string =>
  on
    ? `When a tracker seems to have an outage, torrents it reports as deleted are held for ${days === null ? 'some days' : plural(days, 'day')} at most, counted from the first report of each. Then they ask you as usual.`
    : 'When a tracker seems to have an outage, torrents it reports as deleted are held until the tracker is fine again or you release them.'
export const HOLD_FIRST_RUN = 'First run? Switch this on with 2 days, because torrents that were deleted long ago look like an outage then. Look through what turns up, and afterwards choose 14 days or switch it off.'
/** The hold that keeps this torrent back, if one does. */
export function holdOf(c: Pick<Candidate, 'reasons' | 'tracker_host'>, d: Pick<Dashboard, 'tracker_holds'> | null) {
  return c.reasons.some((r) => r.code === 'unregistered_tracker_hold') ? d?.tracker_holds.find((h) => h.tracker_host === c.tracker_host) : undefined
}

const CANNOT_TELL = 'ArrJanitor cannot tell a deleted torrent from a tracker problem'
/** Why torrents of a tracker are on hold and when that ends (SPEC 5.7 U5, U5b). */
export function trackerHoldText(h: TrackerHealth): string[] {
  const wait = `${count(h.held)} ${h.held === 1 ? 'waits' : 'wait'}`
  if (h.hold === 'unhealthy') {
    if (h.healthy === null) return [`Most torrents on ${h.tracker_host} have no answer yet, probably because the client has just started. Until they do, ${CANNOT_TELL}, so ${wait}.`]
    return [
      `${h.tracker_host} has problems: ${formatCount(h.problems)} of ${count(h.torrents)} report errors and ${formatCount(h.working)} work. ${CANNOT_TELL} now, so ${wait}.`,
      'When the tracker works again, the waiting time starts from the beginning. Approvals given before are withdrawn.',
    ]
  }
  const rest = h.unregistered - h.held
  const end = holdEnd(h.until)
  const why =
    h.hold === 'burst'
      ? `Many torrents on ${h.tracker_host} were reported as deleted within a short time. That often is a tracker problem.`
      : h.working === 0
        ? `No other torrent shows that ${h.tracker_host} works, so ${CANNOT_TELL}.`
        : `${formatCount(h.unregistered)} of your ${count(h.torrents)} on ${h.tracker_host} ${h.unregistered === 1 ? 'is' : 'are'} reported as deleted. ${h.torrents <= 10 ? `With so few torrents there, ${CANNOT_TELL}.` : 'That is a large part of them, which looks like a tracker problem.'}`
  return [
    `${why} ${wait[0].toUpperCase()}${wait.slice(1)} ${end}.`,
    rest > 0 ? `${formatCount(rest)} more ${rest === 1 ? 'is' : 'are'} reported as deleted but not on hold: reported longer ago, or released by you.` : '',
  ].filter(Boolean)
}

export const HOLD_LABEL: Record<string, string> = { unhealthy: 'Has problems', share: 'On hold', burst: 'On hold' }
/** State of a tracker in the last scan, in a word or two. */
export function trackerState(h: TrackerHealth): { label: string; tone: 'ok' | 'warn' | 'danger' | 'muted' } {
  if (h.healthy === false) return { label: 'Has problems', tone: 'danger' }
  if (h.healthy === null) return { label: 'No answer yet', tone: 'muted' }
  if (h.released) return { label: 'Released', tone: 'muted' }
  return h.hold ? { label: 'On hold', tone: 'warn' } : { label: 'Works', tone: 'ok' }
}
/** The numbers of a released hold stay as they were until the next scan. */
export const HOLD_RELEASED = 'Released, checked again at the next scan.'
export const trackersHelp = (s: HoldSettings | null): string =>
  `A tracker with problems can report good torrents as deleted. ArrJanitor compares all your torrents on it: if too many fail, or if you have too few there to compare, the reported ones wait. A deleted torrent on a tracker where 9 or fewer of your others work is always held${!s ? '' : s.outage_hold_expires ? `, for ${plural(s.outage_hold_days, 'day')} or until you release it` : ` ${FINE_AGAIN}. On such a small tracker that can take for ever`}.`

/** SPEC 5.8: videos in the torrent that no import accounts for. Null when there is nothing to say. */
export function unaccountedText(c: Pick<Candidate, 'unaccounted_files' | 'reasons'>): string | null {
  const n = c.unaccounted_files
  if (n > 0) return `This torrent holds ${plural(n, 'video file')} that ${n === 1 ? 'was' : 'were'} never imported.`
  return c.reasons.some((r) => r.code === 'unaccounted_files') ? 'It is not known whether every video file in this torrent was imported.' : null
}

/** What the release button does, next to the button. */
export const releaseHelp = (held: number) =>
  `Releasing removes nothing. ${held === 1 ? 'The torrent on hold goes back to the normal checks and still needs' : `The ${count(held)} on hold go back to the normal checks, and each one still needs`} your approval.`

export function listHoldTitle(name: string, h: Pick<ClientListHold, 'reason' | 'listed' | 'known'>): string {
  const known = count(h.known)
  if (h.reason === 'list_empty') return `${name} listed no torrents, but ArrJanitor knows ${known}.`
  if (h.reason === 'daemon_changed') return `${name} seems to be connected to a different server.`
  if (h.reason === 'list_unstable') return `The torrent list of ${name} keeps changing.`
  return `${name} listed only ${formatCount(h.listed)} of ${known}.`
}
export function listHoldCause(h: Pick<ClientListHold, 'reason'>): string {
  if (h.reason === 'daemon_changed') return 'Check which server it is connected to.'
  if (h.reason === 'list_unstable') return 'It is probably still starting. ArrJanitor checks again in the next scan.'
  return 'The client may still be starting, or a disk may be missing. If the list is complete in the next scan, this note goes away by itself.'
}
export const LIST_HOLD_PAUSED = 'Until this is cleared, ArrJanitor removes nothing from any client, and no torrent changes status.'
export const acceptLabel = (h: Pick<ClientListHold, 'listed'>) => (h.listed === 0 ? 'This is correct, accept an empty list' : `This is correct, accept ${count(h.listed)}`)

// ---------- tracker messages ----------
export const CLASS_LABEL: Record<TrackerClass, string> = {
  ok: 'Working',
  unregistered: 'Means removed',
  tracker_problem: 'Tracker problem',
  unknown_error: 'Not known yet',
  blank: 'Ignored',
  not_observed: 'Not checked',
}

/** One message as shown: the same text on several trackers is one entry. */
export interface MessageGroup {
  key: string
  message: string
  /** each torrent once, even when several of its trackers say this */
  torrents: number
  hosts: { host: string | null; torrents: number; tracker_class: TrackerClass; mark_id: number | null }[]
  builtin: TrackerClass
  canMarkRemoved: boolean
}
export function groupMessages(rows: TrackerMessage[]): MessageGroup[] {
  const m = new Map<string, MessageGroup>()
  for (const r of rows) {
    const g = m.get(r.message_key) ?? { key: r.message_key, message: r.message, torrents: r.torrents_all_trackers, hosts: [], builtin: r.builtin_class, canMarkRemoved: r.can_mark_removed }
    g.canMarkRemoved = g.canMarkRemoved && r.can_mark_removed
    g.hosts.push({ host: r.tracker_host, torrents: r.torrents, tracker_class: r.tracker_class, mark_id: r.mark_id })
    m.set(r.message_key, g)
  }
  return [...m.values()].sort((a, b) => b.torrents - a.torrents || a.message.localeCompare(b.message))
}
/** Hosts of a message that still need a decision: no mark, and ArrJanitor does not know the text itself. */
export const undecided = (g: MessageGroup) => g.hosts.filter((h) => h.mark_id === null && h.tracker_class === 'unknown_error')
export const affected = (g: MessageGroup, host: string | null | undefined): number => (host == null ? g.torrents : g.hosts.filter((h) => h.host === host).reduce((s, h) => s + h.torrents, 0))
