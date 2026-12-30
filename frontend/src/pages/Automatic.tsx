// SPEC 5.10 "Show only": what automatic removal would have done. The owner judges from this list, mostly on a phone.
import { useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, CandidateStatus } from '../api/types'
import { Icon } from '../components/Icon'
import { Badge, Breakable, Callout, Empty, PageHead, Pager, QueryView } from '../components/ui'
import { useApp, useFeedback, useSearchParam } from '../lib/ctx'
import { evidence } from '../lib/evidence'
import { formatBytes, formatDate, formatRelative, plural } from '../lib/format'
import { REASON_LABEL } from '../lib/labels'
import { Link } from '../lib/router'
import { filesPlan } from '../lib/unregistered'
import { useApi } from '../lib/useApi'
import { CandidateDetail } from './CandidateDetail'

const OPEN: CandidateStatus[] = ['waiting', 'eligible', 'pending_approval', 'approved', 'failed']
const PAGE_SIZE = 25

export function AutomaticPage() {
  const { dashboard, mode, refreshDashboard } = useApp()
  const [tab, setTab] = useSearchParam('list')
  const [idParam, setIdParam] = useSearchParam('id')
  const ready = tab !== 'missing'
  const settings = useApi(() => api.settings.get(), [])
  const on = settings.data?.unregistered_auto === 'show_only'
  const [page, setPage] = useState(1)
  const q = useApi(() => api.candidates.list({ kind: 'unregistered', would_remove: ready, status: OPEN, page, page_size: PAGE_SIZE, sort: 'superseded_at', order: 'asc' }), [ready, page], { enabled: on })
  return (
    <>
      <PageHead title="Would have been removed" sub="What ArrJanitor would do with unregistered torrents if it removed them by itself. This is only a list: nothing here is removed without your approval." />
      {settings.data && !on ? (
        <Empty icon="eye" title="Switched off" action={<Link to="/rules">Go to Rules</Link>}>
          Set “Remove by itself” to “Show only” under Rules, Unregistered torrents. Then this list fills with the next scans.
        </Empty>
      ) : (
        <>
          <Callout tone="info" title="How to use it.">
            Look on the tracker's site whether each torrent is really gone. If one is still there, the list was wrong, and ArrJanitor should not remove by itself. Judge after some weeks, not after a few torrents.
          </Callout>
          <div className="tabs" role="tablist" aria-label="Lists">
            <button type="button" role="tab" aria-selected={ready} onClick={() => { setPage(1); setTab(null) }}>
              Would be removed{dashboard && <span className="tab-count">{dashboard.would_remove}</span>}
            </button>
            <button type="button" role="tab" aria-selected={!ready} onClick={() => { setPage(1); setTab('missing') }}>
              Not yet
            </button>
          </div>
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
                      <AutoCard key={c.id} c={c} onOpen={() => setIdParam(String(c.id))} />
                    ))}
                  </ol>
                  <Pager page={pg.page} pageSize={pg.page_size} total={pg.total} onPage={setPage} />
                </>
              )
            }
          </QueryView>
          <p className="small">
            <Link to="/activity?event=would_remove">Earlier ones are in Activity</Link>
          </p>
        </>
      )}
      {idParam && (
        <CandidateDetail
          id={Number(idParam)}
          mode={mode ?? 'report'}
          onClose={() => setIdParam(null)}
          onChanged={() => {
            q.reload()
            refreshDashboard()
          }}
        />
      )}
    </>
  )
}

/** One torrent: why it would go, or what is missing, short enough to judge with a thumb. */
export function AutoCard({ c, onOpen }: { c: Candidate; onOpen: () => void }) {
  const { toast } = useFeedback()
  const u = c.unregistered
  const a = c.auto_removal
  const e = evidence(c)
  const absent = c.listing?.checks.filter((x) => x.verdict === 'absent') ?? []
  const copy = () => {
    void navigator.clipboard?.writeText(c.name).then(() => toast('Name copied'), () => toast('Could not copy the name', 'warn'))
  }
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
            {!a?.reasons.length && <li>{a?.message ?? 'Not checked yet; the next scan does it.'}</li>}
          </ul>
        </>
      )}
      <div className="card-actions">
        <button type="button" className="btn sm" onClick={copy}>
          <Icon name="copy" size={14} /> Copy name
        </button>
        <button type="button" className="btn sm" onClick={onOpen}>
          Details
        </button>
        {c.status === 'approved' && <Badge tone="warn">Approved</Badge>}
      </div>
    </li>
  )
}
