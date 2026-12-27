// Confirmation wording for candidate verbs (single and bulk). Approve can delete data: always say how much.
import type { ReactNode } from 'react'
import type { Candidate, CandidateVerb } from '../api/types'
import { api } from '../api/endpoints'
import type { ConfirmOptions, FeedbackCtx } from '../lib/ctx'
import { formatBytes, plural } from '../lib/format'
import { ACTION_LABEL, STATUS_LABEL, VERB_LABEL } from '../lib/labels'

export function verbConfirm(verb: CandidateVerb, items: Candidate[]): ConfirmOptions | null {
  const n = items.length
  const what = n === 1 ? `"${items[0].name}"` : plural(n, 'candidate')
  const size = items.reduce((s, c) => s + c.size_bytes, 0)
  if (verb === 'approve') {
    const del = items.filter((c) => c.delete_data)
    const delBytes = del.reduce((s, c) => s + c.reclaimable_bytes, 0)
    const byAction = new Map<string, number>()
    for (const c of items) {
      const k = c.planned_action ? ACTION_LABEL[c.planned_action] : 'No action'
      byAction.set(k, (byAction.get(k) ?? 0) + 1)
    }
    const body: ReactNode = (
      <>
        <p>
          Approving starts an apply run now. {n === 1 ? 'This torrent' : `These ${n} torrents`} ({formatBytes(size)} in total) will be acted on:
        </p>
        <ul>
          {[...byAction.entries()].map(([k, v]) => (
            <li key={k}>
              {k}: {v}
            </li>
          ))}
        </ul>
        {del.length > 0 ? (
          <div className="callout tone-danger">
            <div>
              <strong>{formatBytes(delBytes)} of data will be permanently deleted from disk</strong> ({plural(del.length, 'torrent')}). This cannot be undone.
            </div>
          </div>
        ) : (
          <p className="muted">No data will be deleted.</p>
        )}
      </>
    )
    return {
      title: `Approve ${what}?`,
      body,
      confirmLabel: del.length ? `Approve and delete ${formatBytes(delBytes)}` : 'Approve',
      danger: del.length > 0,
      acknowledge: del.length ? `I understand that ${formatBytes(delBytes)} of torrent data will be deleted.` : undefined,
    }
  }
  if (verb === 'exclude')
    return {
      title: `Exclude ${what}?`,
      body: (
        <p>
          Adds a permanent hash exclusion: {n === 1 ? 'this torrent is' : 'these torrents are'} never acted on again ({formatBytes(size)} stays on disk). You can remove hash exclusions on the Rules screen.
        </p>
      ),
      confirmLabel: 'Exclude',
    }
  if (verb === 'reset' && items.some((c) => c.status === 'excluded'))
    return {
      title: `Reset ${what}?`,
      body: <p>The hash exclusion is removed and the candidate goes back to "waiting". The next run decides its status again, and it may then be acted on.</p>,
      confirmLabel: 'Reset',
    }
  if (n > 1)
    return {
      title: `${verb === 'skip' ? 'Skip' : 'Reset'} ${what}?`,
      body:
        verb === 'skip' ? (
          <p>Skipped candidates are not acted on until you reset them. Nothing is deleted.</p>
        ) : (
          <p>Reset candidates go back to "waiting" and the next run decides their status again.</p>
        ),
      confirmLabel: verb === 'skip' ? 'Skip' : 'Reset',
    }
  return null
}

export async function runVerb(
  verb: CandidateVerb,
  items: Candidate[],
  deps: FeedbackCtx,
): Promise<number | null | undefined> {
  const c = verbConfirm(verb, items)
  if (c && !(await deps.confirm(c))) return undefined
  try {
    if (items.length === 1) {
      const r = await api.candidates.act(items[0].id, verb)
      deps.toast(`${VERB_LABEL[verb]}: ${items[0].name} → ${STATUS_LABEL[r.candidate.status]}`)
      return r.apply_run_id
    }
    const r = await api.candidates.bulk(
      items.map((i) => i.id),
      verb,
    )
    if (r.errors.length) {
      const first = r.errors[0]
      deps.toast(`${VERB_LABEL[verb]}: ${r.updated.length} updated, ${r.errors.length} not changed (${first.message}${r.errors.length > 1 ? ', …' : ''})`, 'warn')
    } else deps.toast(`${VERB_LABEL[verb]}: ${plural(r.updated.length, 'candidate')} updated`)
    return r.apply_run_id
  } catch (e) {
    deps.toast(`${VERB_LABEL[verb]} failed: ${(e as Error).message}`, 'danger')
    return undefined
  }
}

