// Wording for what Prowlarr shows about a torrent (SPEC 5.9), for rare torrents (6.9) and for "Show only" (5.10).
// "Not found" supports the tracker's message; it is never called proof: about 1 in 24 healthy torrents looks the same.
import type { Candidate, ListingVerdict, Logging, LogProtocol, PairState, WouldRemoveOutcome } from '../api/types'
import { formatCount, plural } from './format'
import type { Tone } from './labels'

export const VERDICT_LABEL: Record<ListingVerdict, string> = { listed: 'Still listed', maybe_listed: 'Perhaps listed', absent: 'Not found', no_answer: 'No answer' }
export const VERDICT_TONE: Record<ListingVerdict, Tone> = { listed: 'danger', maybe_listed: 'warn', absent: 'info', no_answer: 'muted' }
export const ABSENT_MEANS = "This supports what the tracker says. It is no proof: now and then a site does not show a torrent that is fine."

type Ev = Pick<Candidate, 'listing' | 'reasons'>
export interface Evidence {
  tone: Tone
  title: string
  text: string
}
/** The evidence as a whole, in one title and one explanation; null when nothing was looked up. */
export function evidence(c: Ev): Evidence | null {
  const l = c.listing
  if (!l || l.checks.length === 0) return null
  if (l.contradicts)
    return {
      tone: 'danger',
      title: "Still listed on the tracker's site.",
      text: 'The tracker says that the torrent is gone, but its own site still shows it. One of them is wrong. ' + (c.reasons.some((r) => r.code === 'unregistered_still_listed') ? 'ArrJanitor holds the torrent back until they agree. ' : 'From the next scan on, ArrJanitor holds the torrent back until they agree. ') + 'Look at the site yourself if you want to be sure.',
    }
  // The latest real answer counts; "no answer" in between says nothing (SPEC 5.9 P5).
  const real = l.checks.find((x) => x.verdict !== 'no_answer')
  if (!real) return { tone: 'muted', title: 'The site could not tell.', text: 'ArrJanitor asked, but got no usable answer. That says nothing about the torrent, and everything goes on as without Prowlarr.' }
  if (real.verdict === 'maybe_listed') return { tone: 'warn', title: 'Perhaps still on the site.', text: 'The site shows something very similar. Look there before you approve.' }
  if (real.verdict === 'listed') return { tone: 'warn', title: 'It was still listed when last checked.', text: 'That answer is too old to hold the torrent back. Look at the site before you approve.' }
  const n = l.checks.filter((x) => x.verdict === 'absent').length
  return { tone: 'info', title: n > 1 ? `Not found on the site, ${n} times.` : 'Not found on the site.', text: ABSENT_MEANS }
}

export const seedersText = (n: number | null | undefined): string => (n == null ? 'number of seeders not known' : `${plural(n, 'seeder')} including you`)
export function rareText(c: Pick<Candidate, 'rare' | 'seeders'>): string | null {
  if (!c.rare) return null
  return c.seeders == null
    ? 'The client does not know how many others seed this torrent, so it may be rare. ArrJanitor asks before it removes it.'
    : `Only ${seedersText(c.seeders)}. If you remove it, one of the few copies is gone for others. ArrJanitor asks before it removes it.`
}

export const PAIR_LABEL: Record<PairState, string> = { none: 'Not paired', suggested: 'Suggestion', confirmed: 'Confirmed by you', proven: 'Proven' }
export const PAIR_TONE: Record<PairState, Tone> = { none: 'muted', suggested: 'warn', confirmed: 'info', proven: 'ok' }
export const PAIR_HELP: Record<PairState, string> = {
  none: 'Nothing is looked up for this tracker.',
  suggested: 'Same web address. Not used until you confirm it.',
  confirmed: 'Used. A test can prove it.',
  proven: 'Used. One of your torrents was found there by its exact identity.',
}

// ---------- logging ----------
export const PROTOCOLS: { value: LogProtocol; label: string; port: number }[] = [
  { value: 'gelf_udp', label: 'GELF over UDP', port: 12201 },
  { value: 'gelf_tcp', label: 'GELF over TCP', port: 12201 },
  { value: 'syslog_udp', label: 'Syslog over UDP', port: 514 },
  { value: 'syslog_tcp', label: 'Syslog over TCP', port: 601 },
]
export const isTcp = (p: LogProtocol) => p.endsWith('_tcp')
/** Exactly what leaves the machine (SPEC 11.1, contracts/events.py). */
export function whatIsSent(names: boolean): string {
  const base = 'what happened and when, numbers and sizes, and the names of your trackers, download clients, instances, indexers and rules'
  return names
    ? `Sent: ${base}, and also torrent names and hashes, titles, search texts and tracker messages. Never sent: passwords, keys, and announce addresses.`
    : `Sent: ${base}. Not sent: torrent names and hashes, titles, search texts and tracker messages. Never sent: passwords, keys, and announce addresses.`
}
export function logStatusText(s: NonNullable<Logging['status']>): string {
  return `${formatCount(s.sent)} sent since the start, ${formatCount(s.queued)} waiting, ${formatCount(s.dropped)} lost`
}

// ---------- "Show only" ----------
/** What became of a torrent that would have been removed. Only "working again" proves that it would have been wrong. */
export const OUTCOME_LABEL: Record<WouldRemoveOutcome, string> = { working_again: 'Works again', listed_again: 'On the site again', still_deleted: 'Still gone', removed: 'Removed', left_client: 'No longer in the client' }
export const OUTCOME_TONE: Record<WouldRemoveOutcome, Tone> = { working_again: 'danger', listed_again: 'warn', still_deleted: 'ok', removed: 'muted', left_client: 'muted' }

/** The sentence the owner judges by. */
export const wrongTitle = (n: number) => `${plural(n, 'torrent')} would have been removed wrongly.`
export const WRONG_TEXT = 'The tracker accepted it again later. Do not let ArrJanitor remove by itself as long as this happens.'

export const AUTO_LABEL = { off: 'Off', show_only: 'Show only' } as const
export const AUTO_HELP = {
  off: 'ArrJanitor removes an unregistered torrent only after you approve it.',
  show_only: 'The same, and a list shows which ones it would have removed by itself. Nothing is removed by this. Compare the list with your trackers for some weeks before you decide whether you want it.',
} as const
