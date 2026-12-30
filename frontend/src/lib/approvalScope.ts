import type { components } from '../api/schema'
import type { RuleAction } from '../api/types'
import { ACTION_LABEL } from './labels'

/** SPEC 6.6: an approval covers only the action shown when approved. When a run makes the action more destructive the
 * server returns the candidate to pending approval and sets `CandidateOut.approval_revoked` (cleared by the next owner
 * verb). */
export type Revocation = components['schemas']['ApprovalRevokedOut']

const REVOKED_BY: Record<string, string> = {
  tracker_hold: 'Your approval was withdrawn: the tracker has problems, or reported many torrents as deleted at once.',
  became_rare: 'Your approval was withdrawn: the torrent has few seeders now, and it had more when you approved it.',
  still_listed: "Your approval was withdrawn: the tracker's own site still lists this torrent.",
  other_kind: 'Your approval was withdrawn: the reason for removing this torrent changed.',
}
const VANISHED_REVOKED = 'Your approval was withdrawn: a torrent with the same files disappeared from its client.'
const phrase = (a: RuleAction) => `“${ACTION_LABEL[a]}”`
const SHORT: Record<RuleAction, string> = { remove_with_data: 'delete data', remove_keep_data: 'keep data', pause: 'pause', tag: 'tag only' }

/** Detail: "Needs approval again: the action changed from “Remove torrent, keep data” to “Remove torrent and data”." */
export function revocationText(r: Revocation): string {
  if (r.message) return r.message // the server's sentence, since rc.6
  if (r.cause === 'vanished_sharer') return VANISHED_REVOKED
  if (REVOKED_BY[r.cause]) return REVOKED_BY[r.cause]
  if (r.from_action && r.to_action && r.from_action !== r.to_action) return `Needs approval again: the action changed from ${phrase(r.from_action)} to ${phrase(r.to_action)}.`
  if (r.to_action) return `Needs approval again: the action is now ${phrase(r.to_action)}, more destructive than what was approved.`
  return 'Needs approval again: the action became more destructive than what was approved.'
}

/** Queue row: "Needs approval again: the action changed from keep data to delete data." */
export function revocationShort(r: Revocation): string {
  if (r.message) return r.message
  if (r.cause === 'vanished_sharer') return VANISHED_REVOKED
  if (REVOKED_BY[r.cause]) return REVOKED_BY[r.cause]
  if (r.from_action && r.to_action && r.from_action !== r.to_action) return `Needs approval again: the action changed from ${SHORT[r.from_action]} to ${SHORT[r.to_action]}.`
  if (r.to_action) return `Needs approval again: the action is now ${SHORT[r.to_action]}.`
  return 'Needs approval again: the action became more destructive.'
}

/** Shown while the candidate waits for approval, or waits again because its approval was withdrawn; the field
 * stays until the next owner verb. */
export const pendingRevocation = (c: { status: string; approval_revoked?: Revocation | null }): Revocation | null =>
  c.status === 'pending_approval' || (c.status === 'waiting' && c.approval_revoked != null && (c.approval_revoked.in_advance || c.approval_revoked.cause !== 'more_destructive')) || (c.approval_revoked?.in_advance && ['eligible', 'kept', 'not_superseded'].includes(c.status)) ? (c.approval_revoked ?? null) : null
