import type { Candidate, CandidateStatus } from '../api/types'
import type { components } from '../api/schema'
import { formatDate, formatRelative } from './format'

/** SPEC 5.6 X9/X10: a data group is removed together; a member that is ready waits (GROUP_WAITING) for the rest. */
export type GroupMember = components['schemas']['DataGroupMemberOut']
export type GroupSelf = Pick<Candidate, 'status' | 'eligible_at' | 'reasons'>
type When = { status: CandidateStatus | null; eligible_at: string | null }

const READY: (CandidateStatus | null)[] = ['eligible', 'pending_approval', 'approved']

/** When one torrent can go: "Now", "Ready; waits for the group", "in 3 d (Dec 30, ...)" or "No date yet" (with the
 * reason only for this torrent itself: a member entry has no reasons, it may be waiting for the group too). */
export function memberWhen(c: When & { reasons?: GroupSelf['reasons'] }, now = Date.now()): string {
  if (c.reasons?.some((r) => r.code === 'group_waiting')) return 'Ready; waits for the group'
  if (READY.includes(c.status)) return 'Now'
  if (c.status === 'waiting') return c.eligible_at ? `${formatRelative(c.eligible_at, now)} (${formatDate(c.eligible_at)})` : c.reasons ? 'No date yet: seed time or ratio not met' : 'No date yet'
  return '-'
}

/** The member the group waits for last: among `waits_for` members, one without a date first, else the latest date. */
export function groupGate(members: GroupMember[]): GroupMember | null {
  const slow = members.filter((m) => m.waits_for)
  if (!slow.length) return null
  return slow.find((m) => !m.eligible_at) ?? slow.reduce((a, b) => (b.eligible_at! > a.eligible_at! ? b : a))
}

/** "This torrent is ready, but waits for X, eligible in 3 d (Dec 31, 2026, 12:00 PM)." */
export function waitSentence(members: GroupMember[], now = Date.now()): string {
  const slow = members.filter((m) => m.waits_for)
  const gate = groupGate(members)
  if (!gate) return 'This torrent is ready, but waits for the others to meet their own rules.'
  const more = slow.length > 1 ? ` and ${slow.length - 1} more` : ''
  if (!gate.eligible_at) return `This torrent is ready, but waits for ${gate.name}${more}; ${gate.name} has no date yet (seed time or ratio not met).`
  return `This torrent is ready, but waits for ${gate.name}${more}, eligible ${formatRelative(gate.eligible_at, now)} (${formatDate(gate.eligible_at)}).`
}
