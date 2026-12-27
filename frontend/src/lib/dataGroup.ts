import type { Candidate } from '../api/types'
import { formatDate, formatRelative } from './format'

/** SPEC 5.6 X9/X10: a data group is removed together; a member that is ready waits (GROUP_WAITING) for the rest. */
export type GroupCandidate = Pick<Candidate, 'id' | 'name' | 'status' | 'eligible_at' | 'reasons'>

const READY = ['eligible', 'pending_approval', 'approved']
const waitsForGroup = (c: GroupCandidate) => c.reasons.some((r) => r.code === 'group_waiting')

/** When one member can go: "Now", "Ready; waits for the group", "in 3 d (Dec 30, ...)" or why there is no date. */
export function memberWhen(c: GroupCandidate, now = Date.now()): string {
  if (waitsForGroup(c)) return 'Ready; waits for the group'
  if (READY.includes(c.status)) return 'Now'
  if (c.status === 'waiting') return c.eligible_at ? `${formatRelative(c.eligible_at, now)} (${formatDate(c.eligible_at)})` : 'No date yet: seed time or ratio not met'
  return '-'
}

/** The member everyone waits for: a member still waiting on its own rule, the one without a date first, else the
 * latest date. */
export function groupGate(members: (GroupCandidate | null)[]): GroupCandidate | null {
  const slow = members.filter((m): m is GroupCandidate => !!m && m.status === 'waiting' && !waitsForGroup(m))
  if (!slow.length) return null
  return slow.find((m) => !m.eligible_at) ?? slow.reduce((a, b) => (b.eligible_at! > a.eligible_at! ? b : a))
}

/** "This torrent is ready, but waits for X, eligible in 3 d (Dec 31, 2026, 12:00 PM)." */
export function waitSentence(gate: GroupCandidate | null, now = Date.now()): string {
  if (!gate) return 'This torrent is ready, but waits for the others to meet their own rules.'
  if (!gate.eligible_at) return `This torrent is ready, but waits for ${gate.name}, which has no date yet (seed time or ratio not met).`
  return `This torrent is ready, but waits for ${gate.name}, eligible ${formatRelative(gate.eligible_at, now)} (${formatDate(gate.eligible_at)}).`
}
