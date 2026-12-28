// Wording and small calculations for unregistered torrents (SPEC 5.7) and client list holds (SPEC 4.6).
import type { Candidate, ClientListHold, TrackerClass, TrackerHold, TrackerMessage } from '../api/types'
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
  const reason = c.reasons.find((r) => r.code === 'unregistered_data_kept')?.message
  return {
    deleted: false,
    label: 'Files kept',
    why: chosen === false ? 'You chose to keep the files.' : (reason ?? (u?.data_choice === 'keep_required' ? 'Something still uses these files.' : 'Nothing proves that these files are no longer wanted.')),
  }
}

type HoldFacts = Pick<TrackerHold, 'tracker_host' | 'kind' | 'unregistered' | 'total' | 'held' | 'until'>
/** Why a tracker is on hold and when that ends (SPEC 5.7 U5). `held` leaves out torrents the owner released before; a
 * "burst" hold also leaves out torrents that were reported earlier, so it can be smaller than `unregistered`. */
export function trackerHoldText(h: HoldFacts): string {
  const burst = h.kind === 'burst'
  const rest = h.unregistered - h.held
  return [
    burst ? `${count(h.held)} on ${h.tracker_host} were reported as deleted within one day.` : `${formatCount(h.unregistered)} of your ${count(h.total)} on ${h.tracker_host} are reported as deleted.`,
    'So many at once usually means that the tracker has a problem, so they wait.',
    rest > 0 ? (burst ? `${formatCount(rest)} more on this tracker ${rest === 1 ? 'is' : 'are'} not on hold: reported earlier, or released by you.` : `${formatCount(rest)} of them ${rest === 1 ? 'is' : 'are'} not on hold, because you released ${rest === 1 ? 'it' : 'them'} before.`) : '',
    h.until ? `The hold ends on ${formatDate(h.until)} if nothing new turns up.` : 'The hold ends by itself when fewer than half are reported as deleted.',
  ]
    .filter(Boolean)
    .join(' ')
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
  torrents: number
  hosts: { host: string | null; torrents: number; tracker_class: TrackerClass; mark_id: number | null }[]
  builtin: TrackerClass
  canMarkRemoved: boolean
}
export function groupMessages(rows: TrackerMessage[]): MessageGroup[] {
  const m = new Map<string, MessageGroup>()
  for (const r of rows) {
    const g = m.get(r.message_key) ?? { key: r.message_key, message: r.message, torrents: 0, hosts: [], builtin: r.builtin_class, canMarkRemoved: r.can_mark_removed }
    g.torrents += r.torrents
    g.canMarkRemoved = g.canMarkRemoved && r.can_mark_removed
    g.hosts.push({ host: r.tracker_host, torrents: r.torrents, tracker_class: r.tracker_class, mark_id: r.mark_id })
    m.set(r.message_key, g)
  }
  return [...m.values()].sort((a, b) => b.torrents - a.torrents || a.message.localeCompare(b.message))
}
/** Hosts of a message that still need a decision: no mark, and ArrJanitor does not know the text itself. */
export const undecided = (g: MessageGroup) => g.hosts.filter((h) => h.mark_id === null && h.tracker_class === 'unknown_error')
export const affected = (g: MessageGroup, host: string | null | undefined): number => (host == null ? g.torrents : g.hosts.filter((h) => h.host === host).reduce((s, h) => s + h.torrents, 0))
