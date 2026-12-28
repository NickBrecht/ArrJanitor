// "When will this candidate become eligible?" for the candidate detail.
// The server's eligible_at is authoritative when present; it is null when a ratio is still missing (a ratio
// cannot be predicted). Then we explain what is missing instead of saying "Unknown".
import type { Rule } from '../api/types'
import { formatDate, formatRatio, formatRelative } from './format'

const H = 3_600_000

export interface EligibilityInput {
  decision: string
  eligibleAt: string | null
  supersededAt: string
  rule: Pick<Rule, 'grace_hours' | 'min_seed_time_hours' | 'min_ratio' | 'seed_requirement'> | null
  /** hours seeded so far, null when unknown */
  seedH: number | null
  ratio: number | null
  now: number
  /** SPEC 5.6 X9: meets its own rule but waits for torrents with the same data (GROUP_WAITING) */
  groupWaiting?: boolean
  /** SPEC 6.1: the client reported no tracker, so no rule can be chosen */
  noTracker?: boolean
}

export interface Eligibility {
  value: string
  sub: string
}

export function eligibility(i: EligibilityInput): Eligibility {
  if (i.decision === 'eligible') return { value: 'Now', sub: 'passes every safety rule' }
  if (i.decision === 'keep') return { value: 'Not while kept', sub: 'kept by policy or a media server' }
  if (i.noTracker) return { value: 'Not automatically', sub: 'no tracker is known, so no rule can be chosen' }
  if (i.groupWaiting) return { value: 'With its group', sub: 'its own rule is met; waits for torrents with the same data' }
  if (i.eligibleAt) return { value: formatRelative(i.eligibleAt, i.now), sub: formatDate(i.eligibleAt) }
  const r = i.rule
  if (!r) return { value: 'Unknown', sub: 'rule not loaded' }

  const graceEnd = new Date(i.supersededAt).getTime() + r.grace_hours * H
  const notBefore = (t: number) => (t > i.now ? `not before ${formatDate(new Date(t).toISOString())}` : '')

  const needSeed = r.min_seed_time_hours != null
  const needRatio = r.min_ratio != null
  const seedMet = needSeed && i.seedH !== null && i.seedH >= r.min_seed_time_hours!
  const ratioMet = needRatio && i.ratio !== null && i.ratio >= r.min_ratio!
  // seed time grows with wall time while the torrent seeds, so it can be predicted; a ratio cannot
  const seedAt = !needSeed ? null : seedMet ? i.now : i.seedH === null ? null : i.now + (r.min_seed_time_hours! - i.seedH) * H
  const ratioText = needRatio ? `When ratio reaches ${formatRatio(r.min_ratio)}` : ''
  const both = needSeed && needRatio
  const mode = both ? r.seed_requirement : 'all'

  const join = (...parts: string[]) => parts.filter(Boolean).join('; ')
  const at = (t: number) => (t <= i.now ? { value: 'At the next scan', sub: 'every requirement is met' } : { value: formatRelative(new Date(t).toISOString(), i.now), sub: formatDate(new Date(t).toISOString()) })

  if (needSeed && i.seedH === null && !(both && mode === 'any' && ratioMet)) return { value: 'Unknown', sub: join('seed time is not known (torrent not in the latest snapshot)', notBefore(graceEnd)) }

  if (!needSeed && !needRatio) return at(graceEnd)

  if (both && mode === 'any') {
    if (seedMet || ratioMet) return at(graceEnd)
    if (seedAt !== null) {
      const t = Math.max(seedAt, graceEnd)
      return { value: `By ${formatDate(new Date(t).toISOString())}`, sub: `when seed time is reached, sooner if ratio reaches ${formatRatio(r.min_ratio)}` }
    }
    return { value: ratioText, sub: join('cannot be predicted', notBefore(graceEnd)) }
  }

  // every set requirement must be met
  if (needRatio && !ratioMet) {
    const known = Math.max(graceEnd, seedAt ?? 0)
    return { value: ratioText, sub: join('cannot be predicted', notBefore(known)) }
  }
  return at(Math.max(graceEnd, seedAt ?? i.now))
}
