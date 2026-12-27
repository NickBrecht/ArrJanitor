import { describe, expect, it } from 'vitest'
import { groupGate, memberWhen, waitSentence, type GroupMember } from './dataGroup'

const now = Date.parse('2026-12-28T12:00:00Z')
const m = (id: number, status: GroupMember['status'], eligible_at: string | null = null, waits_for = false): GroupMember => ({
  candidate_id: id,
  client_id: 1,
  client_name: 'Deluge',
  hash: String(id).padStart(40, '0'),
  name: `T${id}`,
  status,
  eligible_at,
  waits_for,
  present: true,
})

describe('data group (SPEC 5.6 X9/X10, CandidateOut.data_group)', () => {
  it('says when each torrent can go', () => {
    expect(memberWhen({ status: 'waiting', eligible_at: null, reasons: [{ code: 'group_waiting', message: '' }] }, now)).toBe('Ready; waits for the group')
    expect(memberWhen(m(2, 'eligible'), now)).toBe('Now')
    expect(memberWhen(m(3, 'waiting'), now)).toBe('No date yet')
    expect(memberWhen({ status: 'waiting', eligible_at: null, reasons: [] }, now)).toBe('No date yet: seed time or ratio not met')
    expect(memberWhen(m(4, 'waiting', '2026-12-31T12:00:00Z'), now)).toMatch(/^in 3 d \(/)
    expect(memberWhen(m(5, null), now)).toBe('-')
  })
  it('uses waits_for: no date first, else the latest date', () => {
    expect(groupGate([m(1, 'waiting', '2026-12-30T00:00:00Z', true), m(2, 'waiting', '2027-01-05T00:00:00Z', true), m(3, 'waiting', '2027-02-01T00:00:00Z')])?.name).toBe('T2')
    expect(groupGate([m(1, 'waiting', '2026-12-30T00:00:00Z', true), m(2, 'waiting', null, true)])?.name).toBe('T2')
    expect(groupGate([m(1, 'waiting'), m(2, 'eligible')])).toBeNull()
  })
  it('words the wait', () => {
    expect(waitSentence([m(1, 'waiting', '2026-12-31T12:00:00Z', true)], now)).toMatch(/^This torrent is ready, but waits for T1, eligible in 3 d \(Dec 31, 2026/)
    expect(waitSentence([m(1, 'waiting', null, true), m(2, 'waiting', '2026-12-30T00:00:00Z', true)], now)).toBe(
      'This torrent is ready, but waits for T1 and 1 more; T1 has no date yet (seed time or ratio not met).',
    )
    expect(waitSentence([m(1, 'eligible')], now)).toBe('This torrent is ready, but waits for the others to meet their own rules.')
  })
})
