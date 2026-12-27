import { describe, expect, it } from 'vitest'
import { eligibility, type EligibilityInput } from './eligibility'
import { formatDate } from './format'

const now = Date.UTC(2026, 11, 27, 12, 0, 0)
const H = 3_600_000
const iso = (t: number) => new Date(t).toISOString()
const base: EligibilityInput = {
  decision: 'waiting',
  eligibleAt: null,
  supersededAt: iso(now - 5 * 24 * H),
  rule: { grace_hours: 168, min_seed_time_hours: 720, min_ratio: 2, seed_requirement: 'all' },
  seedH: 59 * 24,
  ratio: 0.75,
  now,
}

describe('eligibility', () => {
  it('seed time met, ratio 0.75 < 2.00, grace still running -> ratio + not before grace end', () => {
    const e = eligibility(base)
    expect(e.value).toBe('When ratio reaches 2.00')
    expect(e.sub).toBe(`cannot be predicted; not before ${formatDate(iso(now + 2 * 24 * H))}`)
  })
  it('uses the server eligible_at when present', () => {
    expect(eligibility({ ...base, eligibleAt: iso(now + 30 * H) }).value).toBe('in 30 h')
  })
  it('predicts seed time when only seed time is missing', () => {
    const e = eligibility({ ...base, rule: { ...base.rule!, min_ratio: null }, seedH: 700 })
    expect(e.sub).toBe(formatDate(iso(now + 2 * 24 * H)))
  })
  it('"any": by the seed-time date, sooner if the ratio gets there', () => {
    const e = eligibility({ ...base, rule: { ...base.rule!, seed_requirement: 'any', grace_hours: 0 }, seedH: 700 })
    expect(e.value).toBe(`By ${formatDate(iso(now + 20 * H))}`)
    expect(e.sub).toMatch(/sooner if ratio reaches 2.00/)
  })
  it('"any" with the ratio met waits only for grace', () => {
    const e = eligibility({ ...base, rule: { ...base.rule!, seed_requirement: 'any' }, seedH: 10, ratio: 2.5 })
    expect(e.sub).toBe(formatDate(iso(now + 2 * 24 * H)))
  })
  it('says why when seed time is unknown', () => {
    expect(eligibility({ ...base, seedH: null }).value).toBe('Unknown')
  })
  it('never says Unknown for eligible or kept', () => {
    expect(eligibility({ ...base, decision: 'eligible' }).value).toBe('Now')
    expect(eligibility({ ...base, decision: 'keep' }).value).toBe('Not while kept')
  })
  it('a member waiting for its data group says so', () => {
    expect(eligibility({ decision: 'waiting', eligibleAt: null, supersededAt: '2026-12-01T00:00:00Z', rule: null, seedH: 1000, ratio: 2, now: Date.parse('2026-12-28T00:00:00Z'), groupWaiting: true })).toEqual({
      value: 'With its group',
      sub: 'its own rule is met; waits for torrents with the same data',
    })
  })
})
