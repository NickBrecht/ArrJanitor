// SPEC 5.6 X10/X11: actions planned together because the torrents share data, in run results and the audit log.
import type { components } from '../api/schema'
import { ACTION_LABEL, resultLabel, resultTone, shortGroup } from '../lib/labels'
import { plural } from '../lib/format'
import { Badge } from './ui'

export type RunGroup = components['schemas']['RunGroupOut']
type GroupMember = Pick<components['schemas']['RunGroupMemberOut'], 'name' | 'result' | 'error'> & Partial<components['schemas']['RunGroupMemberOut']>

function MemberList({ members }: { members: GroupMember[] }) {
  return (
    <ol className="group-members">
      {members.map((m, i) => (
        <li key={`${m.hash ?? m.name}-${i}`}>
          <span className="name">{m.name}</span>
          {m.action && <span className="muted"> · {ACTION_LABEL[m.action]}</span>} <Badge tone={resultTone(m.result)}>{resultLabel(m.result)}</Badge>
          {m.error && <span className="text-danger"> {m.error}</span>}
        </li>
      ))}
    </ol>
  )
}

/** Run results: "2 groups (1 stopped)" with each group's members in execution order. */
export function RunGroups({ groups, aborted, onGroup }: { groups: RunGroup[]; aborted: number; onGroup?: (g: string) => void }) {
  if (!groups.length) return null
  return (
    <details className="run-groups">
      <summary>
        {plural(groups.length, 'group')} of torrents with the same data{aborted ? ` (${aborted} stopped)` : ''}
      </summary>
      {groups.map((g) => (
        <div key={g.group} className="run-group">
          <div>
            <Badge tone={resultTone(g.result)}>{resultLabel(g.result)}</Badge>{' '}
            {onGroup ? (
              <button type="button" className="linklike" onClick={() => onGroup(g.group)}>
                group {shortGroup(g.group)}
              </button>
            ) : (
              <span className="mono">group {shortGroup(g.group)}</span>
            )}
            {g.cause && <span className="text-danger"> · {g.cause}</span>}
          </div>
          <MemberList members={g.members} />
        </div>
      ))}
    </details>
  )
}

interface AbortDetails {
  group?: string
  cause?: { name?: string; result?: string; error?: string | null }
  members?: GroupMember[]
}

/** Audit entry `group_aborted`: which member failed first and what happened to each member. */
export function GroupAbortedDetail({ details }: { details: Record<string, unknown> | null | undefined }) {
  const d = (details ?? {}) as AbortDetails
  const cause = d.cause
  return (
    <div className="small">
      <p className="m0">
        The torrents in this group share data, so they run together. {cause?.name ? <strong>{cause.name}</strong> : 'One member'}{' '}
        {cause?.result ? resultLabel(cause.result).toLowerCase() : 'did not complete'}
        {cause?.error ? `: ${cause.error}` : ''}, so the rest were not attempted. The next run looks at them again.
      </p>
      {Array.isArray(d.members) && d.members.length > 0 && <MemberList members={d.members} />}
    </div>
  )
}
