import { describe, expect, it } from 'vitest'
import type { Candidate } from '../api/types'
import { verbConfirm } from './candidateActions'

const GB = 1024 ** 3
function cand(id: number, over: Partial<Candidate>): Candidate {
  return {
    id, hash: `h${id}`, name: `T${id}`, client_id: 1, client_name: 'Deluge', instance_ids: [1], status: 'pending_approval', decision: 'eligible',
    rule_id: 1, rule_name: 'Default', planned_action: 'remove_with_data', action_tag: null, delete_data: true, size_bytes: GB, reclaimable_bytes: GB,
    superseded_at: '2026-12-01T00:00:00Z', eligible_at: null, tracker_host: null, shares_data_with: [], shares_data_with_other_clients: [], media: [],
    media_server_checks: [], reasons: [], decided_at: null, decided_by: null, executed_at: null, result_message: null, created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z', ...over,
  } as Candidate
}

describe('approve confirmation', () => {
  it('requires an acknowledgement naming only the bytes that will be deleted', () => {
    const items = [
      cand(1, { size_bytes: 10 * GB, reclaimable_bytes: 10 * GB }),
      cand(2, { size_bytes: 5 * GB, reclaimable_bytes: 5 * GB }),
      cand(3, { planned_action: 'remove_keep_data', delete_data: false, size_bytes: 50 * GB, reclaimable_bytes: 0 }),
    ]
    const c = verbConfirm('approve', items)!
    expect(c.danger).toBe(true)
    expect(c.acknowledge).toContain('15 GiB')
    expect(c.confirmLabel).toBe('Approve and delete 15 GiB')
    expect(c.title).toBe('Approve 3 candidates?')
  })
  it('is a plain confirmation when nothing deletes data', () => {
    const c = verbConfirm('approve', [cand(1, { planned_action: 'pause', delete_data: false, reclaimable_bytes: 0 })])!
    expect(c.danger).toBe(false)
    expect(c.acknowledge).toBeUndefined()
    expect(c.confirmLabel).toBe('Approve')
  })
})

describe('other verbs', () => {
  it('confirms exclude and bulk skip, but not a single skip', () => {
    expect(verbConfirm('exclude', [cand(1, {})])).not.toBeNull()
    expect(verbConfirm('skip', [cand(1, {}), cand(2, {})])).not.toBeNull()
    expect(verbConfirm('skip', [cand(1, {})])).toBeNull()
  })
  it('warns that resetting an excluded candidate removes its exclusion', () => {
    const c = verbConfirm('reset', [cand(1, { status: 'excluded' })])!
    expect(c).not.toBeNull()
  })
})
