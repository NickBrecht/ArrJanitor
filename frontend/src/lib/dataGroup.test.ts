import { describe, expect, it } from 'vitest'
import { groupGate, memberWhen, waitSentence, type GroupCandidate } from './dataGroup'

const now = Date.parse('2026-12-28T12:00:00Z')
const m = (id: number, status: GroupCandidate['status'], eligible_at: string | null = null, group = false): GroupCandidate => ({
  id,
  name: `T${id}`,
  status,
  eligible_at,
  reasons: group ? [{ code: 'group_waiting', message: 'waiting for 1 torrent(s) with the same data' }] : [],
})

describe('data group (SPEC 5.6 X9/X10)', () => {
  it('says when each member can go', () => {
    expect(memberWhen(m(1, 'waiting', null, true), now)).toBe('Ready; waits for the group')
    expect(memberWhen(m(2, 'eligible'), now)).toBe('Now')
    expect(memberWhen(m(3, 'waiting'), now)).toBe('No date yet: seed time or ratio not met')
    expect(memberWhen(m(4, 'waiting', '2026-12-31T12:00:00Z'), now)).toMatch(/^in 3 d \(/)
  })
  it('names the member everyone waits for: no date first, else the latest date', () => {
    expect(groupGate([m(1, 'waiting', '2026-12-30T00:00:00Z'), m(2, 'waiting', '2027-01-05T00:00:00Z'), null])?.id).toBe(2)
    expect(groupGate([m(1, 'waiting', '2026-12-30T00:00:00Z'), m(2, 'waiting')])?.id).toBe(2)
    expect(groupGate([m(1, 'waiting', null, true), m(2, 'eligible')])).toBeNull()
    expect(waitSentence(m(1, 'waiting', '2026-12-31T12:00:00Z'), now)).toMatch(/^This torrent is ready, but waits for T1, eligible in 3 d \(Dec 31, 2026/)
    expect(waitSentence(m(1, 'waiting'), now)).toBe('This torrent is ready, but waits for T1, which has no date yet (seed time or ratio not met).')
    expect(waitSentence(null, now)).toBe('This torrent is ready, but waits for the others to meet their own rules.')
  })
})
