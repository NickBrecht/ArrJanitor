import { describe, expect, it } from 'vitest'
import type { Candidate, DailyCheck, ForceItem, ForcePreview, UnmetRule } from '../api/types'
import { approvedText, dailyCheckOff, dueLines, offers, offersVerb, otherZone, readyText, waitsFor, withoutBlocked, worseThan } from './advance'
import { pendingRevocation, revocationText } from './approvalScope'
import { formatDayTime } from './format'
import { EVENT_LABEL, REASON_LABEL, runSummary, TRIGGER_LABEL } from './labels'

const now = Date.UTC(2026, 11, 28, 12)
const at = (h: number) => new Date(now + h * 3_600_000).toISOString()
const info = (over = {}) => ({ can_approve_now: false, can_approve_in_advance: true, ready_at: at(40), message: 'Not ready yet.', can_force: true, ...over })
const adv = (over = {}) => ({ approved_by: 'user:admin', approved_at: at(-1), action: 'remove_with_data' as const, delete_data: true, unaccounted_files: 0, rare: false, ready_at: at(40), ready_at_when_approved: at(40), expected_removal_at: at(48), waits_for: [], ...over })
const rule = (code: UnmetRule['code'], message: string, over = {}): UnmetRule => ({ code, unit: 'seconds', have: 1, need: 7, until: null, message, ...over })
const c = (over: Partial<Candidate> = {}) => ({ status: 'waiting', requires_approval: false, approval: info(), advance_approval: null, unmet: [], reasons: [], eligible_at: at(40), ...over }) as Candidate

describe('what the owner can do', () => {
  it('a waiting torrent is never left with skip and exclude only', () => {
    expect(offers(c(), 'manual')).toEqual({ now: false, later: true, cancel: false, other: ['skip', 'exclude'] })
    expect(offersVerb(c(), 'manual', 'approve')).toBe(true)
  })
  it('follows the server, not the status', () => {
    expect(offers(c({ approval: info({ can_approve_in_advance: false }) }), 'manual').later).toBe(false)
    expect(offers(c({ status: 'pending_approval', approval: info({ can_approve_now: true }) }), 'manual')).toMatchObject({ now: true, later: false })
    expect(offers(c({ status: 'pending_approval', approval: info({ can_approve_now: false, can_approve_in_advance: false }) }), 'manual').now).toBe(false)
  })
  it('an approval that has not run can be cancelled, in advance or not', () => {
    expect(offers(c({ advance_approval: adv() }), 'manual')).toMatchObject({ later: false, cancel: true })
    expect(offers(c({ status: 'approved', approval: info({ can_approve_now: true }), advance_approval: adv() }), 'manual')).toMatchObject({ now: true, cancel: true })
    expect(offers(c({ status: 'approved', approval: info({ can_approve_in_advance: false }) }), 'manual').cancel).toBe(true)
  })
  it('works with a server that does not send the details yet', () => {
    expect(offers(c({ status: 'pending_approval', approval: null }), 'manual').now).toBe(true)
    expect(offers(c({ approval: null }), 'manual')).toMatchObject({ now: false, later: false })
  })
})

describe('what it waits for and when', () => {
  it('uses the words of the server and a date', () => {
    expect(waitsFor(c({ unmet: [rule('seed_time_not_met', 'seeded 5.7 of 7 days')] }))).toEqual(['Seeded 5.7 of 7 days'])
    expect(readyText(c(), now)).toBe(`Ready about ${formatDayTime(at(40))}`)
    expect(readyText(c({ approval: info({ ready_at: at(-1) }) }), now)).toBe('Ready at the next scan')
  })
  it('says why there is no date', () => {
    const none = info({ ready_at: null })
    expect(readyText(c({ approval: none, unmet: [rule('ratio_not_met', 'ratio 0.3 of 1')] }), now)).toMatch(/^No date: depends on how much others download/)
    expect(readyText(c({ approval: none, reasons: [{ code: 'no_tracker_host', message: '' }] }), now)).toBe('Never removed automatically')
    expect(readyText(c({ approval: none }), now)).toBe('No date known yet')
  })
  it('says when an approved one is removed', () => {
    expect(approvedText(adv())).toEqual({ main: `Approved, will be removed when ready, about ${formatDayTime(at(48))}`, notes: [] })
    expect(approvedText(adv({ expected_removal_at: null })).main).toBe('Approved, will be removed when ready; no date known yet')
    expect(approvedText(adv({ action: 'pause' })).main).toMatch(/will be paused when ready/)
  })
  it('says that the date moved, and which torrent must be approved, too', () => {
    expect(approvedText(adv({ ready_at: at(90) })).notes).toEqual([`The date moved: it was ${formatDayTime(at(40))} when you approved.`])
    expect(approvedText(adv({ ready_at: null })).notes[0]).toMatch(/^There is no date any more/)
    const m = { candidate_id: 9, client_id: 1, client_name: 'Deluge', hash: 'h', name: 'Other-GRP', status: 'waiting' as const }
    expect(approvedText(adv({ waits_for: [m] })).notes[0]).toBe('First approve Other-GRP, too: it uses the same files and they are removed together.')
  })
})

describe('daily check', () => {
  const d = (over = {}): DailyCheck => ({ enabled: true, time: '04:00', timezone: 'UTC', next_at: at(16), approved_waiting: 2, approved_ready: 4, limit_per_run: 3, due_next: 4, runs_next: 3, last_removal_at: at(40), last_at: null, last_run_id: null, last_result: null, message: '', ...over })
  it('says what the next check removes, what is over the limit, and what still waits', () => {
    expect(dueLines(d())).toEqual(['3 torrents will be removed then, if everything is still fine.', `1 more is ready and follows on the next days, the last about ${formatDayTime(at(40))}: one check removes at most 3.`, '2 approved in advance are not ready yet.'])
    expect(dueLines(d({ approved_ready: 0, due_next: 0, runs_next: 0 }))).toEqual(['Nothing is ready to be removed then.', '2 approved in advance are not ready yet.'])
  })
  it('notices when browser and server have different clocks', () => {
    expect(otherZone('2026-12-29T04:30:00Z', 'Europe/Berlin', 'America/Los_Angeles')).toBe(true)
    expect(otherZone('2026-12-29T04:30:00Z', 'Europe/Berlin', 'Europe/Paris')).toBe(false)
    expect(otherZone('2026-12-29T04:30:00Z', 'Not/AZone', 'UTC')).toBe(false)
  })
  it('warns when it is off', () => {
    expect(dailyCheckOff(d({ enabled: false }))).toMatch(/nothing approved before is removed/)
    expect(dailyCheckOff(d())).toBeNull()
  })
})

describe('withdrawn approvals in advance', () => {
  const r = { at: at(-1), cause: 'kept', from_action: 'remove_with_data' as const, to_action: null, in_advance: true, message: 'Your approval was withdrawn: it has the label keep now.' }
  it('stay visible whatever the status is now, with the sentence of the server', () => {
    for (const status of ['waiting', 'kept', 'not_superseded', 'pending_approval']) expect(pendingRevocation({ status, approval_revoked: r })).toBe(r)
    for (const status of ['done', 'skipped', 'gone']) expect(pendingRevocation({ status, approval_revoked: r })).toBeNull()
    expect(revocationText(r)).toBe(r.message)
  })
})

describe('what became worse since the owner confirmed', () => {
  const item = (over: Partial<ForceItem> = {}): ForceItem => ({ candidate_id: 1, client_id: 1, client_name: 'Deluge', hash: 'h', name: 'T1', kind: 'superseded', tracker_host: 'a.example', rule_name: 'Default', requested: true, group: null, action: 'remove_keep_data', delete_data: false, size_bytes: 1024, bytes_freed: 0, data_message: '', overrides: [rule('seed_time_not_met', 'seeded 5 of 7 days', { have: 5, need: 7 })], blockers: [], hit_and_run: false, unaccounted_files: 0, rare: false, not_included: [], ...over })
  const pv = (...items: ForceItem[]): ForcePreview => ({ max_items: 50, token: 't', expires_at: null, evaluated_at: null, items, torrent_only: { count: 1, bytes: 0 }, with_data: { count: 0, bytes: 0 }, warnings: [] })
  const diff = (over: Partial<ForceItem>) => worseThan(pv(item()), pv(item(over)))
  it('names each point', () => {
    expect(diff({ blockers: [{ code: 'no_tracker_host', message: 'no tracker' }] })).toEqual(['T1: cannot be removed now: no tracker'])
    expect(diff({ delete_data: true, bytes_freed: 1024 })).toEqual(['T1: its files would be deleted now, before they were kept'])
    expect(diff({ overrides: [rule('seed_time_not_met', 'seeded 3 of 7 days', { have: 3, need: 7 })] })).toEqual(['T1: more is missing: seeded 3 of 7 days (before: seeded 5 of 7 days)'])
    expect(diff({ overrides: [...item().overrides, rule('ratio_not_met', 'ratio 0.4 of 1')] })).toEqual(['T1: one more rule would be skipped: ratio 0.4 of 1'])
    expect(diff({ hit_and_run: true, unaccounted_files: 2 })).toEqual(['T1: the tracker may count this against you now', 'T1: 2 video files in it were never imported (before: 0)'])
    expect(diff({ rule_name: 'Strict' })).toEqual(['T1: another rule applies: Strict (a.example)'])
    expect(worseThan(pv(item()), pv(item(), item({ candidate_id: 2, name: 'T2' })))).toEqual(['T2: new in this list, it shares files with one of the others'])
    expect(worseThan(pv(item()), pv())).toEqual(['T1: is no longer a candidate'])
  })
  it('keeps quiet about what got better', () => {
    expect(diff({ overrides: [rule('seed_time_not_met', 'seeded 6 of 7 days', { have: 6, need: 7 })] })).toEqual([])
    expect(diff({ overrides: [] })).toEqual([])
  })
})

describe('going on without the blocked ones', () => {
  const x = (id: number, over: Partial<ForceItem> = {}) => ({ candidate_id: id, requested: true, group: null, blockers: [], ...over }) as unknown as ForceItem
  const b = [{ code: 'no_tracker_host' as const, message: '' }]
  const pv = (...items: ForceItem[]) => ({ items }) as unknown as ForcePreview
  it('drops the picked ones that are blocked', () => {
    expect(withoutBlocked([{ id: 1, whole_group: false }, { id: 2, whole_group: false }], pv(x(1, { blockers: b }), x(2)))).toEqual([{ id: 2, whole_group: false }])
  })
  it('asks for one torrent only when a member of its group is blocked', () => {
    expect(withoutBlocked([{ id: 1, whole_group: true }, { id: 3, whole_group: true }], pv(x(1, { group: 'g' }), x(9, { group: 'g', requested: false, blockers: b }), x(3, { group: 'h' })))).toEqual([{ id: 1, whole_group: false }, { id: 3, whole_group: true }])
  })
})

describe('labels', () => {
  it('has words for the new events, reason and triggers', () => {
    expect([EVENT_LABEL.approval_withdrawn, EVENT_LABEL.daily_check, EVENT_LABEL.force]).toEqual(['Approval withdrawn', 'Daily check', 'Removed ahead of time'])
    expect(REASON_LABEL.awaits_daily_check).toMatch(/next daily check/)
    expect(TRIGGER_LABEL.daily_check).toBe('daily check')
  })
  it('counts them in a run', () => {
    const run = { failures: [], stats: { evaluated: true, torrents_seen: 9, arr_grabbed: 8, superseded: 1, eligible: 0, waiting: 0, removed_in_advance: 3, forced: 2, approvals_withdrawn: 1 } } as never
    expect(runSummary(run)).toMatch(/3 approved in advance removed · 2 removed ahead of time · 1 approval withdrawn/)
  })
})
