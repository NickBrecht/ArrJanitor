import { useState } from 'react'
import type { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Audit, Dashboard } from '../api/types'
import { useFeedback } from '../lib/ctx'
import { Icon } from '../components/Icon'
import { ReleaseButton } from '../components/ReleaseHold'
import { RunProgress, RunStatusBadge } from '../components/RunProgress'
import { Badge, Callout, Empty, PageHead, Panel, QueryView, StatusDot } from '../components/ui'
import { useApp } from '../lib/ctx'
import { WRONG_TEXT, wrongTitle } from '../lib/evidence'
import { endSentence, formatBytes, formatDate, formatRelative, plural } from '../lib/format'
import { ACTION_LABEL, TRIGGER_LABEL, ALL_STATUSES, MODE_HELP, MODE_LABEL, MODE_TONE, STATUS_LABEL, STATUS_TONE, PARTIAL_RUN_HELP, INDEXING_MULTI_CLIENT_NOTE, staleNote, upTo, failureHint, indexingText, resultTone, runSummary } from '../lib/labels'
import { Link } from '../lib/router'
import { RUN_KIND } from '../lib/schedules'
import { SchedulesOverview } from './Schedules'
import { affectedTrackers, CANNOT_CHECK } from '../lib/uncheckable'
import { holdEnd } from '../lib/unregistered'
import { useApi } from '../lib/useApi'

export function DashboardPage() {
  const q = useApi(() => api.dashboard(), [], { pollMs: 30_000 })
  const { refreshDashboard } = useApp()
  const { toast, confirm } = useFeedback()
  const [runId, setRunId] = useState<number | null>(null)
  const [starting, setStarting] = useState(false)
  const activeRun = runId ?? q.data?.running_run_id ?? null

  const scan = async (dry: boolean) => {
    if (!dry && q.data?.mode === 'auto') {
      const ok = await confirm({
        title: 'Scan now in automatic mode?',
        body: <p>Automatic mode acts on every eligible candidate during this run, including <strong>deleting torrent data</strong> where the rule says so (up to the per-run cap). Use "Dry run" to preview without changes.</p>,
        confirmLabel: 'Scan and act',
        danger: true,
      })
      if (!ok) return
    }
    setStarting(true)
    try {
      const r = await api.runs.start(dry)
      setRunId(r.id)
      toast(`${dry ? 'Dry run' : 'Scan'} #${r.id} started`, 'info')
    } catch (e) {
      const ae = e as ApiError
      toast(ae.code === 'conflict' ? 'A run is already in progress.' : `Could not start a run: ${ae.message}`, ae.code === 'conflict' ? 'warn' : 'danger')
      q.reload()
    } finally {
      setStarting(false)
    }
  }

  const busy = starting || activeRun !== null
  return (
    <>
      <PageHead title="Dashboard">
        <button type="button" className="btn" onClick={() => void scan(true)} disabled={busy} title="Plan everything as if in automatic mode, but change nothing">
          <Icon name="eye" size={16} /> Dry run
        </button>
        <button type="button" className="btn primary" onClick={() => void scan(false)} disabled={busy}>
          <Icon name="refresh" size={16} /> Scan now
        </button>
      </PageHead>
      {activeRun !== null && (
        <Panel>
          <RunProgress
            runId={activeRun}
            onDone={(r) => {
              setRunId(null)
              toast(r.status === 'partial' ? `Run #${r.id} partial: ${r.failures.map((f) => f.name).join(', ') || 'a source'} could not be read, so nothing was changed. Details under Last run.` : `Run #${r.id} ${r.status}: ${runSummary(r)}`, r.status === 'succeeded' ? 'ok' : r.status === 'partial' ? 'warn' : 'danger')
              q.reload()
              refreshDashboard()
            }}
          />
        </Panel>
      )}
      <QueryView q={q} loadingLabel="Loading dashboard…">
        {(d) => <DashboardBody d={d} onChanged={() => { q.reload(); refreshDashboard() }} />}
      </QueryView>
    </>
  )
}

const MAX_HOLDS = 3

function DashboardBody({ d, onChanged }: { d: Dashboard; onChanged: () => void }) {
  const holds = d.tracker_holds.filter((h) => !h.released)
  const counts = d.candidate_counts
  const total = Object.values(counts).reduce((a, b) => a + b, 0)
  const s = d.sources
  const settings = useApi(() => api.settings.get(), [])
  const undecided = (['waiting', 'eligible', 'pending_approval'] as const).reduce((n, x) => n + (d.unregistered_counts[x] ?? 0), 0)
  const blind = useApi(affectedTrackers, [undecided, d.last_run?.id], { enabled: undecided > 0 })
  const noSources = s.instances_total === 0 || s.clients_total === 0
  return (
    <>
      {noSources && (
        <Callout tone="info" title="Finish setting up.">
          ArrJanitor needs at least one <Link to="/instances">Sonarr/Radarr instance</Link> and one <Link to="/clients">download client</Link> before a scan can find anything.
        </Callout>
      )}
      {(s.instances_failing > 0 || s.clients_failing > 0 || s.media_servers_failing > 0) && (
        <Callout tone="warn" title="Some sources are failing.">
          Runs with a failing source execute no actions. Check <Link to="/instances">Instances</Link>, <Link to="/clients">Download clients</Link> and <Link to="/media-servers">Media servers</Link>.
        </Callout>
      )}
      {holds.length > 0 && (
        <Callout tone="warn" title={`On hold: ${holds.map((h) => h.tracker_host).join(', ')}.`}>
          {holds.length === 1 ? 'This tracker' : 'These trackers'} may have a problem, so torrents {holds.length === 1 ? 'it reports' : 'they report'} as deleted wait. <Link to="/candidates?kind=unregistered">See unregistered torrents</Link>
          <ul className="hold-list">
            {holds.slice(0, MAX_HOLDS).map((h) => (
              <li key={h.tracker_host}>
                <span>
                  <strong>{h.tracker_host}</strong>: {plural(h.held, 'torrent')}, {h.can_release ? holdEnd(h.until) : 'until the tracker works again'}.
                </span>
                {h.can_release && <ReleaseButton host={h.tracker_host} held={h.held} onDone={onChanged} />}
              </li>
            ))}
          </ul>
          {holds.length > MAX_HOLDS && (
            <Link to="/candidates?view=trackers">
              {holds.length - MAX_HOLDS} more
            </Link>
          )}
        </Callout>
      )}
      {d.unregistered_pending > 0 && (
        <Callout tone="info" title={`${plural(d.unregistered_pending, 'unregistered torrent')} ${d.unregistered_pending === 1 ? 'waits' : 'wait'} for your decision.`}>
          Their trackers no longer have them. <Link to="/candidates?kind=unregistered&status=pending_approval">Review</Link>
        </Callout>
      )}
      {d.would_remove_wrong > 0 && (
        <Callout tone="danger" title={wrongTitle(d.would_remove_wrong)}>
          Nothing was removed. {WRONG_TEXT} <Link to="/automatic?list=history">See which</Link>
        </Callout>
      )}
      {d.would_remove > 0 && (
        <Callout tone="info" title={`${plural(d.would_remove, 'torrent')} would have been removed automatically.`}>
          Nothing was removed. <Link to="/automatic">Go through the list</Link>
        </Callout>
      )}
      {d.rare_pending > 0 && (
        <Callout tone="info" title={`${plural(d.rare_pending, 'rare torrent')} ${d.rare_pending === 1 ? 'waits' : 'wait'} for your decision.`}>
          Hardly anyone else seeds {d.rare_pending === 1 ? 'it' : 'them'}. <Link to="/candidates?rare=1">Review</Link>
        </Callout>
      )}
      {blind.data?.map((x) => (
        <Callout key={x.host} tone="warn" title={`${CANNOT_CHECK}: ${x.host}.`}>
          There is no second opinion on {plural(x.torrents, 'unregistered torrent')} of this tracker. {x.torrents === 1 ? 'It asks' : 'They ask'} you as before. <Link to="/settings?tab=prowlarr">Settings</Link>
        </Callout>
      ))}
      {d.prowlarr_error && (
        <Callout tone="warn" title="Prowlarr could not be asked.">
          {endSentence(d.prowlarr_error)} Scans go on without it. <Link to="/settings?tab=prowlarr">Settings</Link>
        </Callout>
      )}
      {d.log_error && (
        <Callout tone="warn" title="Log events are not getting through.">
          {endSentence(d.log_error)} Activity has all of them. <Link to="/settings?tab=logging">Settings</Link>
        </Callout>
      )}
      {d.file_indexing.length > 0 && (
        <Callout tone="info" title="Indexing file lists.">
          {d.file_indexing.map((f) => (
            <div key={f.client_id}>{indexingText(f.client_name, f.indexed, f.total)}</div>
          ))}
          {s.clients_enabled > 1 && <div className="small muted mt">{INDEXING_MULTI_CLIENT_NOTE}</div>}
        </Callout>
      )}
      <div className="stats">
        <div className="stat tone-border-accent">
          <div className="label">Reclaimable</div>
          <div className="value">{upTo(d.reclaimable_bytes, d.reclaimable_uncertain_bytes)}</div>
          <div className="hint">
            Torrents whose data would be deleted
            {d.reclaimable_uncertain_bytes > 0 && <>; {formatBytes(d.reclaimable_uncertain_bytes)} of it may not be freed (hardlinked cross-seeds)</>}
          </div>
        </div>
        <div className="stat tone-border-warn">
          <div className="label">Ready now</div>
          <div className="value">{upTo(d.ready_bytes, d.ready_uncertain_bytes)}</div>
          <div className="hint">
            {d.ready_after_indexing_bytes > 0 ? (
              <>
                Passes every safety rule today. {formatBytes(d.ready_after_indexing_bytes)} more once file-list indexing completes.
              </>
            ) : (
              'Passes every safety rule today'
            )}
            {d.ready_uncertain_bytes > 0 && <> {formatBytes(d.ready_uncertain_bytes)} of it may not be freed.</>}
          </div>
        </div>
        <div className="stat tone-border-ok">
          <div className="label">Freed (30 days)</div>
          <div className="value">{formatBytes(d.freed_bytes_30d)}</div>
          <div className="hint">{formatBytes(d.freed_bytes_total)} all time</div>
        </div>
        <div className="stat tone-border-info">
          <div className="label">Mode</div>
          <div className="value" style={{ fontSize: '1.2rem', paddingTop: 4 }}>
            <Badge tone={MODE_TONE[d.mode]}>{MODE_LABEL[d.mode]}</Badge>
          </div>
          <div className="hint">
            {MODE_HELP[d.mode]} <Link to="/settings">Change</Link>
          </div>
        </div>
      </div>

      <div className="grid-2">
        <Panel title="Runs">
          <dl className="kv">
            <dt>Last run</dt>
            <dd>
              {d.last_run ? (
                <span className="row">
                  <RunStatusBadge run={d.last_run} />
                  <span title={formatDate(d.last_run.started_at)}>{formatRelative(d.last_run.started_at)}</span>
                  <span className="muted small">
                    #{d.last_run.id} · {RUN_KIND[d.last_run.trigger]}, {TRIGGER_LABEL[d.last_run.trigger]}
                    {d.last_run.dry_run ? ' · dry run' : ''}
                  </span>
                </span>
              ) : (
                <span className="muted">Never</span>
              )}
            </dd>
            {d.last_run && (
              <>
                <dt>Result</dt>
                <dd className="small">{runSummary(d.last_run)}</dd>
              </>
            )}
            {d.last_run?.error && (
              <>
                <dt>Error</dt>
                <dd className="text-danger">{d.last_run.error}</dd>
              </>
            )}
            {d.last_run && d.last_run.failures.length > 0 && (
              <>
                <dt>Failures</dt>
                <dd>
                  {d.last_run.status === 'partial' && <div className="small muted">{PARTIAL_RUN_HELP}</div>}
                  {d.last_run.failures.map((f) => (
                    <div key={`${f.source_kind}-${f.source_id}`} className="small failure">
                      <span className="text-warn">{f.name}</span>: {failureHint(f)} <span className="muted">({f.error})</span>
                    </div>
                  ))}
                </dd>
              </>
            )}
          </dl>
          {noSources ? <p className="muted">No scheduled scans until an instance and a download client are added.</p> : <SchedulesOverview d={d} s={settings.data ?? null} />}
          <p className="mt small">
            <Link to="/activity?tab=runs">All runs</Link>
          </p>
        </Panel>

        <Panel title="Sources">
          <ul className="reason-list">
            <li>
              <StatusDot tone={s.instances_total === 0 ? 'muted' : s.instances_failing ? 'warn' : 'ok'} label="" />
              <Link to="/instances">Instances</Link>
              <span className="muted">
                {s.instances_enabled} of {s.instances_total} enabled
                {s.instances_failing ? `, ${s.instances_failing} failing` : ''}
              </span>
            </li>
            <li>
              <StatusDot tone={s.clients_total === 0 ? 'muted' : s.clients_failing ? 'warn' : 'ok'} label="" />
              <Link to="/clients">Download clients</Link>
              <span className="muted">
                {s.clients_enabled} of {s.clients_total} enabled
                {s.clients_failing ? `, ${s.clients_failing} failing` : ''}
              </span>
            </li>
            <li>
              <StatusDot tone={s.media_servers_total === 0 ? 'muted' : s.media_servers_failing ? 'warn' : 'ok'} label="" />
              <Link to="/media-servers">Media servers</Link>
              <span className="muted">
                {s.media_servers_total === 0
                  ? 'none (optional: keeps anything Plex still lists)'
                  : `${s.media_servers_enabled} of ${s.media_servers_total} enabled${s.media_servers_failing ? `, ${s.media_servers_failing} failing` : ''}`}
              </span>
            </li>
          </ul>
          <h3 className="section-title" style={{ marginTop: 16 }}>
            Candidates ({total})
          </h3>
          {total === 0 ? (
            <p className="muted small">No superseded torrents found yet.</p>
          ) : (
            <div className="chip-group" style={{ marginBottom: 0 }}>
              {ALL_STATUSES.filter((st) => counts[st]).map((st) => (
                <Link key={st} to={`/candidates?status=${st}`} className={`badge tone-${STATUS_TONE[st]}`} style={{ textDecoration: 'none' }}>
                  {STATUS_LABEL[st]} {counts[st]}
                </Link>
              ))}
            </div>
          )}
          {d.kept_by_media_server > 0 && (
            <p className="small mt">
              <Link to="/candidates?view=media_kept">{plural(d.kept_by_media_server, 'torrent')} kept by a media server</Link>
              {staleNote(d) && <span className="text-warn"> ({staleNote(d)})</span>}
              <span className="muted"> · Sonarr/Radarr replaced them, but a media server still lists their files.</span>
            </p>
          )}
        </Panel>
      </div>

      <RecentActionsPanel d={d} />
    </>
  )
}

/** Real actions by default; dry-run rows (which can push real removals out of view) only on request. */
function RecentActionsPanel({ d }: { d: Dashboard }) {
  const [showDry, setShowDry] = useState(false)
  const dryCount = d.recent_actions.filter((a) => a.dry_run).length
  const real = useApi(() => api.audit.list({ event: ['action'], include_dry_run: false, page_size: 10 }), [d.last_run?.id, d.recent_actions[0]?.id], { enabled: !showDry })
  const items = showDry ? d.recent_actions : (real.data?.items ?? d.recent_actions.filter((a) => !a.dry_run))
  return (
    <Panel
      title="Recent actions"
      actions={
        <span className="row small" style={{ gap: 12 }}>
          {(dryCount > 0 || showDry) && (
            <label className="check-field">
              <input type="checkbox" checked={showDry} onChange={(e) => setShowDry(e.target.checked)} />
              <span>Show dry runs</span>
            </label>
          )}
          <Link to={showDry ? '/activity?event=action' : '/activity?event=action&dry=0'}>View all</Link>
        </span>
      }
      bodyless
    >
      <RecentActions items={items} hiddenDry={showDry ? 0 : dryCount} />
    </Panel>
  )
}

function RecentActions({ items, hiddenDry }: { items: Audit[]; hiddenDry: number }) {
  if (!items.length)
    return (
      <Empty icon="activity" title="No actions yet">
        Removals, pauses and tags appear here. In report-only mode nothing is acted on.
        {hiddenDry > 0 && ` Dry-run results are hidden; tick "Show dry runs" to see them.`}
      </Empty>
    )
  return (
    <div className="table-wrap">
      <table className="table cards">
        <thead>
          <tr>
            <th scope="col">Torrent</th>
            <th scope="col">Action</th>
            <th scope="col">Result</th>
            <th scope="col" className="num">Freed</th>
            <th scope="col">When</th>
          </tr>
        </thead>
        <tbody>
          {items.map((a) => (
            <tr key={a.id}>
              <td className="primary-cell name">
                {a.torrent_name ?? a.hash ?? '-'}
                <span className="secondary">
                  {a.client_name}
                  {a.rule_name ? ` · ${a.rule_name}` : ''}
                </span>
              </td>
              <td data-label="Action">{a.action ? ACTION_LABEL[a.action] : '-'}</td>
              <td data-label="Result">
                <Badge tone={resultTone(a.result)}>{a.dry_run ? 'dry run' : (a.result ?? '-')}</Badge>
              </td>
              <td data-label="Freed" className="num">
                {formatBytes(a.bytes_freed)}
              </td>
              <td data-label="When" className="nowrap" title={formatDate(a.ts)}>
                {formatRelative(a.ts)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

