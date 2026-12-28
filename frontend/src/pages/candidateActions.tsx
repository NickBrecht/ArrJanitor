// Confirmation wording for candidate verbs (single and bulk). Approve can delete data: always say how much.
import type { BulkApproveTotals, Candidate, CandidateVerb } from '../api/types'
import { api } from '../api/endpoints'
import type { ConfirmOptions, FeedbackCtx } from '../lib/ctx'
import { formatBytes, plural } from '../lib/format'
import { ACTION_LABEL, statusLabel, VERB_LABEL } from '../lib/labels'
import { filesPlan, unaccountedText } from '../lib/unregistered'

const sizeOf = (xs: Candidate[]) => xs.reduce((n, c) => n + c.size_bytes, 0)

/** What approving these candidates would do. For several at once the server says it (bulk `preview`). */
export function approveTotals(items: Candidate[]): BulkApproveTotals {
  const del = items.filter((c) => c.delete_data)
  const keep = items.filter((c) => !c.delete_data)
  return { torrent_only: { count: keep.length, bytes: sizeOf(keep) }, with_data: { count: del.length, bytes: del.reduce((n, c) => n + c.reclaimable_bytes, 0) } }
}

function approveConfirm(items: Candidate[], t: BulkApproveTotals, refused: number): ConfirmOptions {
  const n = items.length
  const what = n === 1 ? `"${items[0].name}"` : plural(n, 'candidate')
  const del = t.with_data
  const keep = t.torrent_only
  const other = items.filter((c) => c.planned_action === 'pause' || c.planned_action === 'tag').length
  const videos = items.filter((c) => unaccountedText(c) !== null && c.planned_action !== 'pause' && c.planned_action !== 'tag')
  const videosDeleted = videos.filter((c) => c.delete_data)
  return {
    title: `Approve ${what}?`,
    body: (
      <>
        <p>ArrJanitor checks the client once more, then does this right away.{refused > 0 && ` ${plural(refused, 'selected torrent')} cannot be approved now and ${refused === 1 ? 'is' : 'are'} left out.`}</p>
        <dl className="approve-totals">
          <div>
            <dt>
              {other === n ? 'Pause or label only' : 'Remove the torrent only, files stay'}
              {other > 0 && other < n && <span className="small muted"> ({other} only paused or labelled)</span>}
            </dt>
            <dd>
              {keep.count} <span className="muted">({formatBytes(keep.bytes)})</span>
            </dd>
          </div>
          <div className={del.count ? 'text-danger' : undefined}>
            <dt>Remove the torrent and delete its files</dt>
            <dd>
              {del.count} <span className="muted">({del.count > 0 && 'up to '}{formatBytes(del.bytes)})</span>
            </dd>
          </div>
        </dl>
        {videos.length > 0 && (
          <div className="callout tone-danger">
            <div>
              <strong>{n === 1 ? unaccountedText(videos[0]) : `${videos.length} of these torrents ${videos.length === 1 ? 'holds' : 'hold'} video files that were never imported.`}</strong> They may be your only copy.{' '}
              {videosDeleted.length > 0 ? 'Approving deletes them.' : 'These files stay on disk.'}
              {n > 1 && (
                <ul>
                  {videos.map((c) => (
                    <li key={c.id}>
                      {c.name}: {c.unaccounted_files > 0 ? plural(c.unaccounted_files, 'video file') : 'number not known'}
                      {!c.delete_data && ', files stay'}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
        {n > 1 && (
          <ul className="approve-items" aria-label="Selected torrents" tabIndex={0}>
            {items.map((c) => (
              <li key={c.id}>
                <span className="name">{c.name}</span>
                <span className={`small ${c.delete_data ? 'text-danger' : 'muted'}`}>
                  {c.planned_action ? ACTION_LABEL[c.planned_action] : 'No action'} · {formatBytes(c.size_bytes)}
                </span>
              </li>
            ))}
          </ul>
        )}
        {del.count > 0 ? (
          <div className="callout tone-danger">
            <div>
              <strong>Up to {formatBytes(del.bytes)} of files will be permanently deleted from disk.</strong> This cannot be undone.
            </div>
          </div>
        ) : (
          <p className="muted">No files will be deleted.{other < n && ' ArrJanitor cannot put a removed torrent back.'}</p>
        )}
      </>
    ),
    confirmLabel: del.count ? `Approve and delete ${formatBytes(del.bytes)}` : 'Approve',
    danger: del.count > 0,
    acknowledge: del.count ? `I understand that ${formatBytes(del.bytes)} of files will be deleted${videosDeleted.length ? ', including videos that were never imported' : ''}.` : undefined,
  }
}

/** The owner's own choice about the files of ONE unregistered torrent (SPEC 5.7 U7), with its own confirmation. */
export function filesChoiceConfirm(c: Candidate, deleteData: boolean): ConfirmOptions {
  const why = filesPlan({ ...c, delete_data: false }).why
  if (!deleteData)
    return {
      title: `Approve "${c.name}" and keep its files?`,
      body: <p>The torrent is removed from {c.client_name} right away. Its files ({formatBytes(c.size_bytes)}) stay on disk. ArrJanitor cannot put a removed torrent back.</p>,
      confirmLabel: 'Approve, keep files',
    }
  return {
    title: 'Delete the files too?',
    body: (
      <>
        <p>
          <strong>{c.name}</strong> is removed from {c.client_name} right away, and <strong>{formatBytes(c.size_bytes)} of files are permanently deleted from disk.</strong> This cannot be undone.
        </p>
        {unaccountedText(c) && (
          <div className="callout tone-danger">
            <div>
              <strong>{unaccountedText(c)}</strong> They may be your only copy.
            </div>
          </div>
        )}
        <p>ArrJanitor would keep these files: {why} Check that you do not need them.</p>
      </>
    ),
    confirmLabel: `Approve and delete ${formatBytes(c.size_bytes)}`,
    danger: true,
    acknowledge: `Delete the files of this torrent (${formatBytes(c.size_bytes)}).`,
  }
}

export function verbConfirm(verb: CandidateVerb, items: Candidate[], totals: BulkApproveTotals = approveTotals(items), refused = 0): ConfirmOptions | null {
  const n = items.length
  const what = n === 1 ? `"${items[0].name}"` : plural(n, 'candidate')
  const size = sizeOf(items)
  if (verb === 'approve') return approveConfirm(items, totals, refused)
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
  /** approve of one unregistered torrent only: the owner's choice about its files */
  deleteData?: boolean,
): Promise<number | null | undefined> {
  try {
    if (items.length === 1) {
      const c = verb === 'approve' && deleteData !== undefined ? filesChoiceConfirm(items[0], deleteData) : verbConfirm(verb, items)
      if (c && !(await deps.confirm(c))) return undefined
      const r = await api.candidates.act(items[0].id, verb, deleteData)
      deps.toast(`${VERB_LABEL[verb]}: ${items[0].name} → ${statusLabel(r.candidate.status, r.candidate.kind)}`)
      return r.apply_run_id
    }
    let c: ConfirmOptions | null
    if (verb === 'approve') {
      // Ask the server what these ids would do now, so the numbers shown are the numbers used.
      const p = await api.candidates.bulk(items.map((i) => i.id), verb, true)
      if (!p.updated.length) {
        deps.toast(`None of these can be approved now: ${p.errors[0]?.message ?? 'they changed'}`, 'warn')
        return undefined
      }
      items = items.filter((i) => p.updated.includes(i.id))
      c = verbConfirm(verb, items, p.approve_totals ?? undefined, p.errors.length)
    } else c = verbConfirm(verb, items)
    if (c && !(await deps.confirm(c))) return undefined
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

