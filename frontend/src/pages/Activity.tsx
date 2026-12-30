import { Fragment, useEffect, useState } from 'react'
import { api } from '../api/endpoints'
import type { Audit, AuditEvent, Run } from '../api/types'
import { Icon } from '../components/Icon'
import { RunStatusBadge } from '../components/RunProgress'
import { Badge, Empty, PageHead, Pager, Panel, QueryView } from '../components/ui'
import { formatBytes, formatDate, formatRelative, shortHash } from '../lib/format'
import { ACTION_LABEL, ALL_EVENTS, EVENT_LABEL, MODE_LABEL, TRIGGER_LABEL, REASON_LABEL, reasonTone, humanizeMessage, PARTIAL_RUN_HELP, failureHint, resultLabel, resultTone, runSummary, shortGroup } from '../lib/labels'
import { RUN_KIND } from '../lib/schedules'
import { GroupAbortedDetail, RunGroups } from '../components/groups'
import { useRouter, useSearchParam } from '../lib/ctx'
import { useApi } from '../lib/useApi'

/** Smaller pages on phones keep the Activity log short (one screen of compact rows per page). */
const PAGE_SIZE = typeof window !== 'undefined' && window.matchMedia?.('(max-width: 760px)').matches ? 25 : 50

export function ActivityPage() {
  const [tab, setTab] = useSearchParam('tab')
  const current = tab === 'runs' ? 'runs' : 'audit'
  return (
    <>
      <PageHead title="Activity" sub="Every decision and action ArrJanitor takes is recorded here." />
      <div className="tabs" role="tablist" aria-label="Activity views">
        <button type="button" role="tab" id="tab-audit" aria-selected={current === 'audit'} aria-controls="panel-activity" onClick={() => setTab(null)}>
          Audit log
        </button>
        <button type="button" role="tab" id="tab-runs" aria-selected={current === 'runs'} aria-controls="panel-activity" onClick={() => setTab('runs')}>
          Runs
        </button>
      </div>
      <div id="panel-activity" role="tabpanel" aria-labelledby={`tab-${current}`}>
        {current === 'audit' ? <AuditView /> : <RunsView />}
      </div>
    </>
  )
}

function toIso(local: string): string | undefined {
  if (!local) return undefined
  const d = new Date(local)
  return Number.isNaN(d.getTime()) ? undefined : d.toISOString()
}

function AuditView() {
  const [eventParam, setEventParam] = useSearchParam('event')
  const [runParam, setRunParam] = useSearchParam('run')
  const [hashParam, setHashParam] = useSearchParam('hash')
  const [since, setSince] = useSearchParam('since')
  const [until, setUntil] = useSearchParam('until')
  const [dryParam, setDryParam] = useSearchParam('dry')
  const [groupParam, setGroupParam] = useSearchParam('group')
  const { navigate } = useRouter()
  const filterKey = `${eventParam}|${runParam}|${hashParam}|${since}|${until}|${dryParam}|${groupParam}`
  const [pageState, setPageState] = useState({ key: filterKey, page: 1 })
  const page = pageState.key === filterKey ? pageState.page : 1
  const setPage = (p: number) => setPageState({ key: filterKey, page: p })
  const [hashDraft, setHashDraft] = useState(hashParam ?? '')
  const [open, setOpen] = useState<number | null>(null)
  const events = (eventParam?.split(',').filter((e) => (ALL_EVENTS as string[]).includes(e)) ?? []) as AuditEvent[]
  const includeDry = dryParam !== '0'

  useEffect(() => {
    const t = window.setTimeout(() => {
      const v = hashDraft.trim().toLowerCase()
      if ((hashParam ?? '') !== v) setHashParam(v || null)
    }, 400)
    return () => window.clearTimeout(t)
  }, [hashDraft, hashParam, setHashParam])

  const q = useApi(
    () =>
      api.audit.list({
        page,
        page_size: PAGE_SIZE,
        event: events.length ? events : undefined,
        run_id: runParam ? Number(runParam) : undefined,
        hash: hashParam ?? undefined,
        since: since ? toIso(since) : undefined,
        until: until ? toIso(until) : undefined,
        include_dry_run: includeDry,
        group: groupParam ?? undefined,
      }),
    [page, eventParam, runParam, hashParam, since, until, dryParam, groupParam],
  )

  const toggleEvent = (e: AuditEvent) => {
    const s = new Set(events)
    if (s.has(e)) s.delete(e)
    else s.add(e)
    const arr = ALL_EVENTS.filter((x) => s.has(x))
    setEventParam(arr.length ? arr.join(',') : null)
  }
  const anyFilter = !!(eventParam || runParam || hashParam || since || until || dryParam || groupParam)

  return (
    <>
      <div className="chip-group" role="group" aria-label="Filter by event">
        <button type="button" className="chip" aria-pressed={events.length === 0} onClick={() => setEventParam(null)}>
          All events
        </button>
        {ALL_EVENTS.map((e) => (
          <button key={e} type="button" className="chip" aria-pressed={events.includes(e)} onClick={() => toggleEvent(e)}>
            {EVENT_LABEL[e]}
          </button>
        ))}
      </div>
      <div className="filters">
        <div className="field">
          <label htmlFor="a-since">From</label>
          <input id="a-since" type="datetime-local" value={since ?? ''} onChange={(e) => setSince(e.target.value || null)} />
        </div>
        <div className="field">
          <label htmlFor="a-until">To</label>
          <input id="a-until" type="datetime-local" value={until ?? ''} onChange={(e) => setUntil(e.target.value || null)} />
        </div>
        <div className="field grow">
          <label htmlFor="a-hash">Torrent hash</label>
          <input id="a-hash" type="search" value={hashDraft} onChange={(e) => setHashDraft(e.target.value)} placeholder="Full info-hash" spellCheck={false} />
        </div>
        <div className="field" style={{ minWidth: 110 }}>
          <label htmlFor="a-run">Run #</label>
          <input id="a-run" type="number" min={1} value={runParam ?? ''} onChange={(e) => setRunParam(e.target.value || null)} />
        </div>
        <label className="check-field" style={{ paddingBottom: 9 }}>
          <input type="checkbox" checked={includeDry} onChange={(e) => setDryParam(e.target.checked ? null : '0')} />
          <span>Include dry runs</span>
        </label>
        {groupParam && (
          <span className="chip" aria-pressed="true">
            Group {shortGroup(groupParam)}{' '}
            <button type="button" className="linklike" onClick={() => setGroupParam(null)} aria-label="Remove group filter">
              ×
            </button>
          </span>
        )}
        {anyFilter && (
          <button
            type="button"
            className="btn ghost"
            onClick={() => {
              setHashDraft('')
              navigate('/activity', { replace: true })
            }}
          >
            Clear filters
          </button>
        )}
      </div>
      <QueryView q={q} loadingLabel="Loading audit log…">
        {(pg) => (
          <Panel bodyless>
            {pg.items.length === 0 ? (
              <Empty icon="activity" title={anyFilter ? 'No entries match' : 'No activity yet'}>
                {anyFilter ? 'Try a wider date range or fewer filters.' : 'Entries appear after the first scan.'}
              </Empty>
            ) : (
              <>
                <div className="table-wrap">
                  <table className="table cards compact">
                    <thead>
                      <tr>
                        <th scope="col">When</th>
                        <th scope="col">Event</th>
                        <th scope="col">Details</th>
                        <th scope="col">Result</th>
                        <th scope="col" className="num">Size</th>
                        <th scope="col">Actor</th>
                        <th scope="col" className="actions">
                          <span className="sr-only">Expand</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {pg.items.map((a) => (
                        <Fragment key={a.id}>
                          <tr>
                            <td data-label="When" className="nowrap" title={formatDate(a.ts)}>
                              {formatDate(a.ts)}
                            </td>
                            <td data-label="Event">
                              <span className="row" style={{ gap: 4 }}>
                                <Badge tone={a.event === 'action' ? 'accent' : a.event === 'group_aborted' ? 'danger' : 'muted'}>{EVENT_LABEL[a.event]}</Badge>
                                {a.dry_run && <Badge tone="info">dry run</Badge>}
                              </span>
                            </td>
                            <td className="primary-cell">
                              <span style={{ overflowWrap: 'anywhere' }}>{a.message ? humanizeMessage(a.message) : '-'}</span>
                              {(a.torrent_name || a.action) && (
                                <span className="secondary small muted" style={{ display: 'block', overflowWrap: 'anywhere' }}>
                                  {a.action ? `${ACTION_LABEL[a.action]} · ` : ''}
                                  {a.torrent_name}
                                  {a.client_name ? ` · ${a.client_name}` : ''}
                                </span>
                              )}
                              {a.group && (
                                <span className="secondary small" style={{ display: 'block' }}>
                                  <button type="button" className="linklike" onClick={() => setGroupParam(a.group!)}>
                                    Group {shortGroup(a.group)}
                                  </button>
                                  <span className="muted"> · removed together with torrents that share its data</span>
                                </span>
                              )}
                            </td>
                            <td data-label="Result" className={a.result ? undefined : 'empty-sm'}>{a.result ? <Badge tone={resultTone(a.result)}>{resultLabel(a.result)}</Badge> : '-'}</td>
                            <td data-label="Size" className={`num${a.bytes_freed || a.size_bytes ? '' : ' empty-sm'}`}>
                              {a.bytes_freed ? `${formatBytes(a.bytes_freed)} freed` : formatBytes(a.size_bytes)}
                            </td>
                            <td data-label="Actor" className="small">
                              {a.actor}
                            </td>
                            <td className="actions">
                              <button type="button" className="btn sm icon" aria-expanded={open === a.id} aria-label={open === a.id ? 'Hide details' : 'Show details'} onClick={() => setOpen(open === a.id ? null : a.id)}>
                                <Icon name={open === a.id ? 'chevronUp' : 'chevronDown'} size={14} />
                              </button>
                            </td>
                          </tr>
                          {open === a.id && (
                            <tr className="detail-row">
                              <td colSpan={7} style={{ background: '#262626' }}>
                                <AuditDetail a={a} onRun={(id) => setRunParam(String(id))} />
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>
                <Pager page={pg.page} pageSize={pg.page_size} total={pg.total} onPage={setPage} />
              </>
            )}
          </Panel>
        )}
      </QueryView>
    </>
  )
}

function AuditDetail({ a, onRun }: { a: Audit; onRun: (id: number) => void }) {
  const details = a.event !== 'group_aborted' && Object.keys(a.details ?? {}).length ? JSON.stringify(a.details, null, 2) : null
  return (
    <dl className="kv small" style={{ padding: '6px 0' }}>
      {a.event === 'group_aborted' && (
        <>
          <dt>Group</dt>
          <dd>
            <GroupAbortedDetail details={a.details} />
          </dd>
        </>
      )}
      {a.run_id !== null && (
        <>
          <dt>Run</dt>
          <dd>
            <button type="button" className="btn sm" onClick={() => onRun(a.run_id!)}>
              Show run #{a.run_id} only
            </button>
          </dd>
        </>
      )}
      {a.hash && (
        <>
          <dt>Hash</dt>
          <dd className="mono">{a.hash}</dd>
        </>
      )}
      {a.rule_name && (
        <>
          <dt>Rule</dt>
          <dd>{a.rule_name}</dd>
        </>
      )}
      {a.reasons.length > 0 && (
        <>
          <dt>Reasons</dt>
          <dd>
            <ul className="reason-list">
              {a.reasons.map((r, i) => (
                <li key={i}>
                  <Badge tone={reasonTone(r.code)}>{REASON_LABEL[r.code] ?? r.code}</Badge> {humanizeMessage(r.message)}
                </li>
              ))}
            </ul>
          </dd>
        </>
      )}
      {details && (
        <>
          <dt>Data</dt>
          <dd>
            <pre className="mono" style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
              {details}
            </pre>
          </dd>
        </>
      )}
      <dt>Entry</dt>
      <dd className="muted">
        #{a.id} · {shortHash(a.hash)}
      </dd>
    </dl>
  )
}

function duration(r: Run): string {
  if (!r.finished_at) return '-'
  const s = Math.round((new Date(r.finished_at).getTime() - new Date(r.started_at).getTime()) / 1000)
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`
}

function RunsView() {
  const [page, setPage] = useState(1)
  const { navigate } = useRouter()
  const q = useApi(() => api.runs.list({ page, page_size: PAGE_SIZE }), [page], { pollMs: 15_000 })
  const showAudit = (id: number) => navigate(`/activity?run=${id}`)
  return (
    <QueryView q={q} loadingLabel="Loading runs…">
      {(pg) => (
        <Panel bodyless>
          {pg.items.length === 0 ? (
            <Empty icon="refresh" title="No runs yet">Use "Scan now" on the dashboard or wait for the scheduler.</Empty>
          ) : (
            <>
              <div className="table-wrap">
                <table className="table cards">
                  <thead>
                    <tr>
                      <th scope="col">Run</th>
                      <th scope="col">Status</th>
                      <th scope="col">Started</th>
                      <th scope="col">Duration</th>
                      <th scope="col">Result</th>
                      <th scope="col" className="actions">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {pg.items.map((r) => (
                      <tr key={r.id}>
                        <td className="primary-cell name">
                          #{r.id}
                          <span className="secondary">
                            <strong>{RUN_KIND[r.trigger]}</strong>, {TRIGGER_LABEL[r.trigger]} · {MODE_LABEL[r.mode]}
                            {r.dry_run ? ' · dry run' : ''}
                          </span>
                        </td>
                        <td data-label="Status">
                          <RunStatusBadge run={r} />
                        </td>
                        <td data-label="Started" className="nowrap" title={formatDate(r.started_at)}>
                          {formatRelative(r.started_at)}
                        </td>
                        <td data-label="Duration" className="nowrap">
                          {duration(r)}
                        </td>
                        <td data-label="Result" className="small stacked">
                          <div className="run-result">
                            <div>{r.status === 'running' ? 'In progress…' : runSummary(r)}</div>
                            <RunGroups groups={r.stats.groups} aborted={r.stats.groups_aborted} onGroup={(g) => navigate(`/activity?group=${encodeURIComponent(g)}`)} />
                            {r.error && <div className="text-danger">{r.error}</div>}
                            {r.status === 'partial' && <div className="muted">{PARTIAL_RUN_HELP}</div>}
                            {r.failures.map((f) => (
                              <div key={`${f.source_kind}${f.source_id}`} className="failure">
                                <span className="text-warn">{f.name}</span>: {failureHint(f)} <span className="muted">({f.error})</span>
                              </div>
                            ))}
                          </div>
                        </td>
                        <td className="actions">
                          <button type="button" className="btn sm" onClick={() => showAudit(r.id)}>
                            Audit entries
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Pager page={pg.page} pageSize={pg.page_size} total={pg.total} onPage={setPage} />
            </>
          )}
        </Panel>
      )}
    </QueryView>
  )
}
