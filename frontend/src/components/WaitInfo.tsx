// What a waiting torrent waits for, when it can be removed, and an approval given in advance (SPEC 6.7).
import type { Candidate } from '../api/types'
import { approvedText, readyText, waitsFor } from '../lib/advance'
import { MAKING_SURE, MAKING_SURE_SHORT } from '../lib/labels'
import { Icon } from './Icon'

type C = Pick<Candidate, 'status' | 'unmet' | 'approval' | 'eligible_at' | 'reasons' | 'advance_approval'> & { kind?: Candidate['kind'] }

export function WaitInfo({ c, now, full }: { c: C; now: number; full?: boolean }) {
  const a = c.advance_approval ? approvedText(c.advance_approval) : null
  if (c.status !== 'waiting' && !a) return null
  const rules = waitsFor(c)
  return (
    <div className="wait-info">
      {a && (
        <div className="text-ok approved-line">
          <Icon name="check" size={14} /> <strong>{a.main}</strong>
        </div>
      )}
      {a?.notes.map((n) => (
        <div key={n} className="text-warn">
          {n}
        </div>
      ))}
      {c.status === 'waiting' && (
        <>
          {c.kind === 'unregistered' && <div className="no-duty">{full ? MAKING_SURE : MAKING_SURE_SHORT}</div>}
          {rules.length > 0 && (
            <ul aria-label="Waits for">
              {rules.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          )}
          {!a && <div className="ready-line">{readyText(c, now)}</div>}
          {!a && c.approval?.message && (full || !c.approval.can_approve_in_advance) && <div className="muted">{c.approval.message}</div>}
        </>
      )}
    </div>
  )
}
