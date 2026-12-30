// SPEC 5.10 "Show only": what automatic removal would have done. The owner judges from this list, mostly on a phone.
import { useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, CandidateStatus, WouldRemove, WouldRemoveOutcome } from '../api/types'
import { Icon } from '../components/Icon'
import { ReleaseButton } from '../components/ReleaseHold'
import { Badge, Breakable, Callout, Empty, PageHead, Pager, QueryView } from '../components/ui'
import { copyText } from '../lib/copy'
import { useApp, useFeedback, useSearchParam } from '../lib/ctx'
import { evidence, OUTCOME_LABEL, OUTCOME_TONE, WRONG_TEXT, wrongTitle } from '../lib/evidence'
import { formatBytes, formatDate, formatRelative, plural } from '../lib/format'
import { REASON_LABEL } from '../lib/labels'
import { Link } from '../lib/router'
import { filesPlan, HOLD_RELEASED, holdEnd, holdOf } from '../lib/unregistered'
import { CANNOT_CHECK, CANNOT_CHECK_TEXT, testFailed, useUncheckable } from '../lib/uncheckable'
import { useApi } from '../lib/useApi'
import { CandidateDetail } from './CandidateDetail'

const OPEN: CandidateStatus[] = ['waiting', 'eligible', 'pending_approval', 'approved', 'failed']
const PAGE_SIZE = 25

type Tab = 'ready' | 'missing' | 'history'

export function AutomaticPage() {
  const { dashboard, mode, refreshDashboard } = useApp()
  const [tabParam, setTab] = useSearchParam('list')
  const [idParam, setIdParam] = useSearchParam('id')
  const tab: Tab = tabParam === 'missing' || tabParam === 'history' ? tabParam : 'ready'
  const settings = useApi(() => api.settings.get(), [])
  const on = settings.data?.unregistered_auto === 'show_only'
  const [version, setVersion] = useState(0)
  const wrong = dashboard?.would_remove_wrong ?? 0
  const tabs: [Tab, string, number | undefined][] = [
    ['ready', 'Would be removed', dashboard?.would_remove],
    ['missing', 'Not yet', dashboard?.would_remove_not_yet],
    ['history', 'History', undefined],
  ]
  const open = (id: number) => setIdParam(String(id))
  return (
    <>
      <PageHead title="Would have been removed" sub="What ArrJanitor would do with unregistered torrents if it removed them by itself. This is only a list: nothing here is removed without your approval." />
      {wrong > 0 && (
        <Callout tone="danger" title={wrongTitle(wrong)}>
          {WRONG_TEXT} {tab !== 'history' && <Link to="/automatic?list=history">See which</Link>}
        </Callout>
      )}
      <div className="tabs" role="tablist" aria-label="Lists">
        {tabs.map(([t, label, n]) => (
          <button key={t} type="button" role="tab" aria-selected={tab === t} onClick={() => setTab(t === 'ready' ? null : t)}>
            {label}
            {n !== undefined && <span className="tab-count">{n}</span>}
          </button>
        ))}
      </div>
      {tab === 'history' ? (
        <History key={version} onOpen={open} />
      ) : settings.data && !on ? (
        <Empty icon="eye" title="Switched off" action={<Link to="/rules">Go to Rules</Link>}>
          Set “Remove by itself” to “Show only” under Rules, Unregistered torrents. Then this list fills with the next scans.
        </Empty>
      ) : (
        on && <OpenList key={`${tab}${version}`} ready={tab === 'ready'} onOpen={open} />
      )}
      {idParam && (
        <CandidateDetail
          id={Number(idParam)}
          mode={mode ?? 'report'}
          onClose={() => setIdParam(null)}
          onChanged={() => {
            setVersion((v) => v + 1)
            refreshDashboard()
          }}
        />
      )}
    </>
  )
}

function OpenList({ ready, onOpen }: { ready: boolean; onOpen: (id: number) => void }) {
  const [page, setPage] = useState(1)
  const q = useApi(() => api.candidates.list({ kind: 'unregistered', would_remove: ready, status: OPEN, page, page_size: PAGE_SIZE, sort: 'superseded_at', order: 'asc' }), [ready, page])
  const blind = useUncheckable(!!q.data?.items.some(testFailed))
  return (
    <>
      {ready && (
        <Callout tone="info" title="How to use it.">
          Look on the tracker's site whether each torrent is really gone. If one is still there, the list was wrong, and ArrJanitor should not remove by itself. Judge after some weeks, not after a few torrents.
        </Callout>
      )}
      <QueryView q={q} loadingLabel="Loading…">
        {(pg) =>
          pg.items.length === 0 ? (
            <Empty icon="check_circle" title={ready ? 'None at the moment' : 'Nothing is missing anywhere'}>
              {ready ? 'A torrent appears here once its tracker has said for long enough that it is gone, and its site did not show it twice.' : 'No unregistered torrent is waiting for more evidence.'}
            </Empty>
          ) : (
            <>
              <ol className="auto-list" start={(pg.page - 1) * pg.page_size + 1}>
                {pg.items.map((c) => (
                  <AutoCard key={c.id} c={c} blind={testFailed(c) && blind.has(c.tracker_host ?? '')} onOpen={() => onOpen(c.id)} />
                ))}
              </ol>
              <Pager page={pg.page} pageSize={pg.page_size} total={pg.total} onPage={setPage} />
            </>
          )
        }
      </QueryView>
    </>
  )
}

/** Every torrent that was ever on the list, with what became of it. The server puts the wrong ones first. */
function History({ onOpen }: { onOpen: (id: number) => void }) {
  const [page, setPage] = useState(1)
  const q = useApi(() => api.unregistered.history(page, PAGE_SIZE), [page])
  return (
    <QueryView q={q} loadingLabel="Loading…">
      {(pg) =>
        pg.items.length === 0 ? (
          <Empty icon="eye" title="Nothing recorded yet">
            Every torrent that would have been removed is kept here with what became of it, also after it has left your client.
          </Empty>
        ) : (
          <>
            <p className="small muted">
              {pg.since && `Since ${formatDate(pg.since)}. `}Kept for 180 days, also after a torrent has left your client.
            </p>
            <ul className="outcomes" aria-label="What became of them">
              {(Object.keys(OUTCOME_LABEL) as WouldRemoveOutcome[]).map((o) => (
                <li key={o} className={o === 'working_again' && pg.totals[o] ? 'text-danger' : undefined}>
                  <strong>{pg.totals[o] ?? 0}</strong> {OUTCOME_LABEL[o].toLowerCase()}
                </li>
              ))}
            </ul>
            <ol className="auto-list" start={(pg.page - 1) * pg.page_size + 1}>
              {pg.items.map((r) => (
                <HistoryCard key={r.id} r={r} onOpen={r.candidate_id === null ? null : () => onOpen(r.candidate_id!)} />
              ))}
            </ol>
            <Pager page={pg.page} pageSize={pg.page_size} total={pg.total} onPage={setPage} />
          </>
        )
      }
    </QueryView>
  )
}

function HistoryCard({ r, onOpen }: { r: WouldRemove; onOpen: (() => void) | null }) {
  return (
    <li className={`auto-card${r.outcome === 'working_again' ? ' wrong' : ''}`}>
      <div className="name">
        <Breakable text={r.name} />
      </div>
      <div className="small muted">
        {r.tracker_host ?? 'tracker not known'} · {formatBytes(r.size_bytes)} · {r.client_name}
      </div>
      <div>
        <Badge tone={OUTCOME_TONE[r.outcome]}>{OUTCOME_LABEL[r.outcome]}</Badge> <span className="small muted">{formatRelative(r.outcome_at)}</span>
      </div>
      <div className="small">{r.message}</div>
      <div className="small muted">
        Would have been removed on {formatDate(r.first_at)}. The tracker said “{r.tracker_message}”
        {r.evidence.length > 0 && `; not found on ${r.evidence[0].indexer} ${r.evidence.length > 1 ? `${r.evidence.length} times` : 'once'}`}.
      </div>
      <div className="card-actions">
        <CopyName name={r.name} />
        {onOpen && (
          <button type="button" className="btn sm" onClick={onOpen}>
            Details
          </button>
        )}
      </div>
    </li>
  )
}

function CopyName({ name }: { name: string }) {
  const { toast } = useFeedback()
  return (
    <button type="button" className="btn sm" onClick={() => void copyText(name).then((ok) => (ok ? toast('Name copied') : toast('Could not copy the name', 'warn')))}>
      <Icon name="copy" size={14} /> Copy name
    </button>
  )
}

/** One torrent: why it would go, or what is missing, short enough to judge with a thumb. */
export function AutoCard({ c, blind, onOpen }: { c: Candidate; blind?: boolean; onOpen: () => void }) {
  const u = c.unregistered
  const a = c.auto_removal
  const e = evidence(c)
  const { dashboard, refreshDashboard } = useApp()
  const hold = holdOf(c, dashboard)
  const absent = c.listing?.checks.filter((x) => x.verdict === 'absent') ?? []
  return (
    <li className="auto-card">
      <div className="name">
        <Breakable text={c.name} />
      </div>
      <div className="small muted">
        {c.tracker_host ?? 'tracker not known'} · {formatBytes(c.size_bytes)} · {c.client_name}
      </div>
      {a?.ready ? (
        <>
          <div className="small muted">Would have been removed{a.since && ` since ${formatDate(a.since)}`}, because:</div>
          <ul className="because">
            {u && (
              <li>
                The tracker says “{u.message}” since {formatRelative(u.since).replace(/ ago$/, '')}, in {plural(u.scans, 'scan')}.
              </li>
            )}
            {absent.length > 0 && (
              <li>
                Not found on its site {absent.length > 1 ? `${absent.length} times` : 'once'}, last {formatRelative(absent[0].checked_at)}. That supports it, but is no proof.
              </li>
            )}
            <li>Other torrents of this tracker work, so it has no outage.</li>
            <li>Its files stay on disk. {c.delete_data ? '' : filesPlan(c).why}</li>
          </ul>
        </>
      ) : (
        <>
          {c.listing?.contradicts && (
            <div className="contradiction">
              <Icon name="alert" size={14} /> {e!.title} The tracker or its site is wrong.
            </div>
          )}
          <div className="small muted">Not removed by itself. Still missing:</div>
          <ul className="missing">
            {(a?.reasons ?? []).map((r) => (
              <li key={r.code}>
                <strong>{REASON_LABEL[r.code] ?? r.code}.</strong> {r.message}
              </li>
            ))}
            {blind && !c.listing?.contradicts && (
              <li>
                <strong>{CANNOT_CHECK}.</strong> {CANNOT_CHECK_TEXT}
              </li>
            )}
            {!a?.reasons.length && <li>{a?.message ?? 'Not checked yet; the next scan does it.'}</li>}
          </ul>
        </>
      )}
      {hold && <div className="small text-warn">{hold.released ? HOLD_RELEASED : `Held ${hold.can_release ? holdEnd(hold.until) : 'until the tracker works again'}.`}</div>}
      <div className="card-actions">
        <CopyName name={c.name} />
        {hold?.can_release && !hold.released && <ReleaseButton host={hold.tracker_host} held={hold.held} onDone={refreshDashboard} />}
        <button type="button" className="btn sm" onClick={onOpen}>
          Details
        </button>
        {c.status === 'approved' && <Badge tone="warn">Approved</Badge>}
      </div>
    </li>
  )
}
