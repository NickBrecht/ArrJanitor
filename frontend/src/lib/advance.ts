// Approving in advance, the daily check and forced removal (SPEC 6.7, 6.8): what the owner can do with a candidate
// now, and the words for what happens later. The server decides (`approval`); the UI never derives it from the status.
import type { Candidate, CandidateVerb, DailyCheck, ForceItem, ForceItemIn, ForcePreview, Mode } from '../api/types'
import { formatBytes, formatDayTime, plural } from './format'
import { allowedVerbs } from './labels'
import { seedersText } from './evidence'

export const APPROVE_LATER = 'Approve for later'
export const CANCEL_APPROVAL = 'Cancel approval'

export interface Offers {
  /** approving removes it right away */
  now: boolean
  /** approving removes nothing yet; the daily check does it once the torrent is ready */
  later: boolean
  /** an approval that has not run yet can be taken back */
  cancel: boolean
  other: CandidateVerb[]
}
type OfferInput = Pick<Candidate, 'status' | 'requires_approval' | 'approval' | 'advance_approval'>
export function offers(c: OfferInput, mode: Mode): Offers {
  const verbs = allowedVerbs(c.status, mode, c.requires_approval)
  const a = c.approval
  const now = a ? a.can_approve_now : verbs.includes('approve')
  return { now, later: !now && !!a?.can_approve_in_advance && !c.advance_approval, cancel: !!c.advance_approval || verbs.includes('cancel'), other: verbs.filter((v) => v !== 'approve' && v !== 'cancel') }
}
/** Which of the verbs in the selection bar apply to this candidate. */
export function offersVerb(c: OfferInput, mode: Mode, v: CandidateVerb): boolean {
  const o = offers(c, mode)
  return v === 'approve' ? o.now || o.later : v === 'cancel' ? o.cancel : o.other.includes(v)
}

const sentence = (s: string) => (s ? s[0].toUpperCase() + s.slice(1) : s)
/** What a waiting torrent waits for, in the server's words. */
export const waitsFor = (c: Pick<Candidate, 'unmet'>): string[] => c.unmet.map((u) => sentence(unmetText(u)))

/** The server has no number for a torrent whose site still lists it; its text must never read like a seeding duty. */
export const unmetText = (u: { code: string; message: string }) => (u.code === 'unregistered_still_listed' ? "the tracker's own site still lists it" : u.message)

/** When a waiting torrent can be removed, as far as that is known. */
export function readyText(c: Pick<Candidate, 'approval' | 'eligible_at' | 'unmet' | 'reasons'>, now: number): string {
  // The date would only be the day on which the last answer of the site runs out.
  if (c.unmet.some((u) => u.code === 'unregistered_still_listed')) return 'No date: until the tracker and its site agree'
  if (c.reasons.some((r) => r.code === 'awaits_full_scan')) return 'Ready at the next full scan'
  const held = c.unmet.find((u) => u.code === 'unregistered_tracker_hold')?.until
  if (held) return `Held until ${formatDayTime(held)}, or until you release it`
  if (c.reasons.some((r) => r.code === 'unregistered_tracker_hold')) return 'No date: until the tracker is fine again or you release it'
  const at = c.approval ? c.approval.ready_at : c.eligible_at
  if (at) return new Date(at).getTime() <= now ? 'Ready at the next scan' : `Ready about ${formatDayTime(at)}`
  if (c.reasons.some((r) => r.code === 'no_tracker_host')) return 'Never removed automatically'
  if (c.unmet.some((u) => u.code === 'ratio_not_met')) return 'No date: depends on how much others download from you'
  return 'No date known yet'
}

type Approved = NonNullable<Candidate['advance_approval']>
/** "Approved, will be removed when ready, about 30 Dec, 04:00" and what else matters about it. */
export function approvedText(a: Approved): { main: string; notes: string[] } {
  const verb = a.action === 'pause' ? 'will be paused' : a.action === 'tag' ? 'will be labelled' : 'will be removed'
  const notes: string[] = []
  if (a.waits_for.length) notes.push(`First approve ${a.waits_for.map((m) => m.name).join(', ')}, too: ${a.waits_for.length === 1 ? 'it uses' : 'they use'} the same files and they are removed together.`)
  if (a.ready_at !== a.ready_at_when_approved && a.ready_at_when_approved)
    notes.push(a.ready_at ? `The date moved: it was ${formatDayTime(a.ready_at_when_approved)} when you approved.` : `There is no date any more: it was ${formatDayTime(a.ready_at_when_approved)} when you approved.`)
  return { main: a.expected_removal_at ? `Approved, ${verb} when ready, about ${formatDayTime(a.expected_removal_at)}` : `Approved, ${verb} when ready; no date known yet`, notes }
}

// ---------- daily check ----------
/** How many the next check removes, and how many follow later because of the limit per run (the server's numbers). */
export function dueLines(d: DailyCheck): string[] {
  const later = d.due_next - d.runs_next
  const open = d.approved_ready + d.approved_waiting - d.due_next
  const out = [d.runs_next ? `${plural(d.runs_next, 'torrent')} will be removed then, if everything is still fine.` : 'Nothing is ready to be removed then.']
  if (later > 0) out.push(`${later} more ${later === 1 ? 'is' : 'are'} ready and ${later === 1 ? 'follows' : 'follow'} on the next days${d.last_removal_at ? `, the last about ${formatDayTime(d.last_removal_at)}` : ''}: one check removes at most ${d.limit_per_run}.`)
  if (open > 0) out.push(`${open} approved in advance ${open === 1 ? 'is' : 'are'} not ready yet.`)
  return out
}
/** True when the browser shows another clock time than the server means by the time in the settings. */
export function otherZone(at: string, zone: string, own?: string): boolean {
  const clock = (timeZone?: string) => new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', timeZone }).format(new Date(at))
  try {
    return clock(zone) !== clock(own)
  } catch {
    return false // a zone the browser does not know
  }
}

export function dailyCheckOff(d: DailyCheck): string | null {
  if (!d.enabled) return 'The daily check is off, so nothing can be approved in advance and nothing approved before is removed.'
  return null
}

// ---------- forced removal ----------
/** The request without what blocks it. A blocked torrent the owner did not pick came with its group, so that group is
 * no longer asked for as a whole (its files then stay). */
export function withoutBlocked(items: ForceItemIn[], pv: ForcePreview): ForceItemIn[] {
  const blocked = pv.items.filter((x) => x.blockers.length > 0)
  const groups = new Set(blocked.filter((x) => !x.requested && x.group).map((x) => x.group))
  return items
    .filter((i) => !blocked.some((b) => b.candidate_id === i.id))
    .map((i) => (groups.has(pv.items.find((x) => x.candidate_id === i.id)?.group ?? null) ? { ...i, whole_group: false } : i))
}

export const whatIsKept = (x: Pick<ForceItem, 'delete_data' | 'bytes_freed'>) => (x.delete_data ? `Files deleted, up to ${formatBytes(x.bytes_freed)}` : 'Files stay')

/** What is worse in a new preview than in the one the owner confirmed; one line each, torrent first. */
export function worseThan(before: ForcePreview, after: ForcePreview): string[] {
  const out: string[] = []
  const old = new Map(before.items.map((x) => [x.candidate_id, x]))
  for (const x of after.items) {
    const o = old.get(x.candidate_id)
    const say = (t: string) => out.push(`${x.name}: ${t}`)
    if (!o) {
      say('new in this list, it shares files with one of the others')
      continue
    }
    for (const b of x.blockers) if (!o.blockers.some((y) => y.code === b.code)) say(`cannot be removed now: ${b.message}`)
    if (x.delete_data && !o.delete_data) say('its files would be deleted now, before they were kept')
    else if (x.bytes_freed > o.bytes_freed) say(`more files would be deleted: ${formatBytes(x.bytes_freed)} instead of ${formatBytes(o.bytes_freed)}`)
    for (const r of x.overrides) {
      const p = o.overrides.find((y) => y.code === r.code)
      if (!p) say(`one more rule would be skipped: ${unmetText(r)}`)
      else if (r.need !== null && (r.have === null ? p.have !== null : r.need - r.have > (p.need ?? 0) - (p.have ?? 0))) say(`more is missing: ${r.message} (before: ${p.message})`)
    }
    if (x.hit_and_run && !o.hit_and_run) say('the tracker may count this against you now')
    if (x.unaccounted_files > o.unaccounted_files) say(`${plural(x.unaccounted_files, 'video file')} in it ${x.unaccounted_files === 1 ? 'was' : 'were'} never imported (before: ${o.unaccounted_files})`)
    if (x.rare && !o.rare) say(`it is rare now: ${seedersText(x.seeders)}`)
    if (x.kind !== o.kind) say('the reason for removing it changed')
    if (x.tracker_host !== o.tracker_host || x.rule_name !== o.rule_name) say(`another rule applies: ${x.rule_name ?? 'none'} (${x.tracker_host ?? 'no tracker'})`)
    if (x.not_included.length > o.not_included.length) say('another torrent uses the same files')
  }
  for (const o of before.items) if (!after.items.some((x) => x.candidate_id === o.candidate_id)) out.push(`${o.name}: is no longer a candidate`)
  return out
}
