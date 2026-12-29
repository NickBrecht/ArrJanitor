import { describe, expect, it } from 'vitest'
import { pendingRevocation, revocationShort, revocationText } from './approvalScope'

const at = '2026-12-27T10:00:00Z'

describe('approval scope (SPEC 6.6, CandidateOut.approval_revoked)', () => {
  it('words the change in the detail and the queue', () => {
    const r = { cause: 'more_destructive', in_advance: false, message: '', at, from_action: 'remove_keep_data' as const, to_action: 'remove_with_data' as const }
    expect(revocationText(r)).toBe('Needs approval again: the action changed from “Remove torrent, keep data” to “Remove torrent and data”.')
    expect(revocationShort(r)).toBe('Needs approval again: the action changed from keep data to delete data.')
  })
  it('copes with unknown actions', () => {
    expect(revocationText({ cause: 'more_destructive', in_advance: false, message: '', at, from_action: null, to_action: 'remove_with_data' })).toBe('Needs approval again: the action is now “Remove torrent and data”, more destructive than what was approved.')
    expect(revocationShort({ cause: 'more_destructive', in_advance: false, message: '', at, from_action: null, to_action: null })).toBe('Needs approval again: the action became more destructive.')
  })
  it('shows only while pending approval; null means nothing to show', () => {
    const r = { cause: 'more_destructive', in_advance: false, message: '', at, from_action: 'pause' as const, to_action: 'remove_keep_data' as const }
    expect(pendingRevocation({ status: 'pending_approval', approval_revoked: r })).toBe(r)
    expect(pendingRevocation({ status: 'waiting', approval_revoked: r })).toBeNull()
    expect(pendingRevocation({ status: 'pending_approval', approval_revoked: null })).toBeNull()
  })
})
