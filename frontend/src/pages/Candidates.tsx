import { useEffect, useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, CandidateKind, Dashboard, CandidateSort, CandidateStatus, CandidateVerb, Mode, SortOrder } from '../api/types'
import { useFeedback } from '../lib/ctx'
import { Icon } from '../components/Icon'
import { RunProgress } from '../components/RunProgress'
import { Badge, Callout, CrossSeedBadge, UnregisteredBadge, Empty, PageHead, Pager, Panel, PlexHelpLinks, QueryView, Spinner } from '../components/ui'
import { useApp } from '../lib/ctx'
import { formatBytes, formatDate, formatRelative, plural } from '../lib/format'
import { ACTION_LABEL, ACTION_TONE, ALL_STATUSES, MODE_LABEL, statusHelp, statusLabel, STATUS_TONE, VERB_LABEL, candidateHeadline, runSummary, staleNote, MAY_NOT_FREE_HELP, fileSizesUnknownText } from '../lib/labels'
import { pendingRevocation, revocationShort, revocationText } from '../lib/approvalScope'
import { showMayNotFree } from '../lib/dataNotes'
import { useSearchParam } from '../lib/ctx'
import { Link } from '../lib/router'
import { CANNOT_CHECK, testFailed, useUncheckable } from '../lib/uncheckable'
import { useApi } from '../lib/useApi'
import { runVerb } from './candidateActions'
import { CandidateDetail } from './CandidateDetail'
import { filesPlan, NO_SEEDING_RULES, persistence, unaccountedText } from '../lib/unregistered'
import { APPROVE_LATER, CANCEL_APPROVAL, offers, offersVerb } from '../lib/advance'
import { evidence, rareText, seedersText } from '../lib/evidence'
import { MoreMenu } from '../components/MoreMenu'
import { WaitInfo } from '../components/WaitInfo'
import { DailyCheckStatus } from './DailyCheck'
import { ForceDialog } from './ForceDialog'
import { TrackersView } from './TrackerMessages'
import { TrackerHolds } from './Unregistered'

const ACTIVE: CandidateStatus[] = ['pending_approval', 'failed', 'approved', 'eligible', 'waiting']
/** 100 rows on desktop; phones show tall cards, so 25 per page keeps the list scrollable. */
const PHONE = typeof window !== 'undefined' && !!window.matchMedia?.('(max-width: 760px)').matches
const PAGE_SIZE = PHONE ? 25 : 100
type SortKey = 'superseded' | 'size' | 'reclaimable' | 'name' | 'eligible'
const SORTS: { value: SortKey; label: string; sort: CandidateSort; order: SortOrder }[] = [
  { value: 'superseded', label: 'Superseded (oldest first)', sort: 'superseded_at', order: 'asc' },
  { value: 'size', label: 'Size (largest first)', sort: 'size_bytes', order: 'desc' },
  { value: 'reclaimable', label: 'Reclaimable (largest first)', sort: 'reclaimable_bytes', order: 'desc' },
  { value: 'eligible', label: 'Eligible at (soonest first)', sort: 'eligible_at', order: 'asc' },
  { value: 'name', label: 'Name (A–Z)', sort: 'name', order: 'asc' },
]

/** `candidate_counts` holds both kinds; `unregistered_counts` is the part of it that is unregistered. */
function kindCounts(d: Pick<Dashboard, 'candidate_counts' | 'unregistered_counts'> | null, kind: CandidateKind | undefined): Record<string, number> {
  if (!d) return {}
  if (kind === 'unregistered') return Object.fromEntries(ALL_STATUSES.map((s) => [s, d.unregistered_counts[s] ?? 0]))
  if (!kind) return d.candidate_counts
  return Object.fromEntries(Object.entries(d.candidate_counts).map(([s, n]) => [s, n - (d.unregistered_counts[s] ?? 0)]))
}

const noTracker = (c: Candidate) => c.reasons.some((r) => r.code === 'no_tracker_host')

export function CandidatesPage() {
  const { mode, dashboard, refreshDashboard } = useApp()
  const fb = useFeedback()
  const [statusParam, setStatusParam] = useSearchParam('status')
  const [qParam, setQParam] = useSearchParam('q')
  const [clientParam, setClientParam] = useSearchParam('client')
  const [ruleParam, setRuleParam] = useSearchParam('rule')
  const [sortParam, setSortParam] = useSearchParam('sort')
  const [idParam, setIdParam] = useSearchParam('id')
  const [viewParam, setViewParam] = useSearchParam('view')
  const [kindParam, setKindParam] = useSearchParam('kind')
  const [crossParam, setCrossParam] = useSearchParam('cross_seed')
  const [advanceParam, setAdvanceParam] = useSearchParam('advance')
  const [rareParam, setRareParam] = useSearchParam('rare')
  const rareOnly = rareParam === '1'
  const crossSeed = crossParam === 'true' ? true : crossParam === 'false' ? false : undefined
  const settings = useApi(() => api.settings.get(), [])
  const hardlinks = settings.data?.cross_seeds_use_hardlinks ?? null
  const trackersView = viewParam === 'trackers'
  // Two separate lists while the check for unregistered torrents is on; one list without it, as before.
  const split = !!settings.data?.clean_unregistered || kindParam === 'unregistered' || trackersView
  const unreg = kindParam === 'unregistered' && !trackersView
  const listKind: CandidateKind | undefined = unreg ? 'unregistered' : split ? 'superseded' : undefined
  // Approved in advance: both kinds together, whatever the status.
  const advance = advanceParam === '1' && !trackersView
  const mediaKept = viewParam === 'media_kept' && !unreg && !advance
  const kind = advance ? undefined : listKind
  const listing = !mediaKept && !trackersView
  const [now] = useState(() => Date.now())
  const filterKey = `${kind}|${advanceParam}|${statusParam}|${qParam}|${clientParam}|${ruleParam}|${sortParam}|${crossParam}|${rareParam}`
  const [pageState, setPageState] = useState({ key: filterKey, page: 1, selected: new Set<number>() })
  const page = pageState.key === filterKey ? pageState.page : 1
  const selected = pageState.key === filterKey ? pageState.selected : new Set<number>()
  const setPage = (p: number) => setPageState({ key: filterKey, page: p, selected: new Set() })
  const setSelected = (u: Set<number> | ((s: Set<number>) => Set<number>)) =>
    setPageState((ps) => ({ key: filterKey, page: ps.key === filterKey ? ps.page : 1, selected: typeof u === 'function' ? u(ps.key === filterKey ? ps.selected : new Set()) : u }))
  const [search, setSearch] = useState(qParam ?? '')
  const [applyRun, setApplyRun] = useState<number | null>(null)
  const [busyVerb, setBusyVerb] = useState<CandidateVerb | null>(null)

  const statuses: CandidateStatus[] = statusParam === 'all' ? [] : statusParam ? (statusParam.split(',').filter((s) => (ALL_STATUSES as string[]).includes(s)) as CandidateStatus[]) : ACTIVE
  const sort = SORTS.find((s) => s.value === sortParam) ?? SORTS[0]
  const clientId = clientParam ? Number(clientParam) : undefined
  const ruleId = ruleParam ? Number(ruleParam) : undefined

  // Debounce the search box into the URL.
  useEffect(() => {
    const t = window.setTimeout(() => {
      if ((qParam ?? '') !== search) setQParam(search || null)
    }, 300)
    return () => window.clearTimeout(t)
  }, [search, qParam, setQParam])

  const clients = useApi(() => api.clients.list(), [])
  const rules = useApi(() => api.rules.list(), [])
  const q = useApi(
    () => api.candidates.list({ page, page_size: PAGE_SIZE, status: statuses.length && !advance ? statuses : undefined, advance: advance || undefined, client_id: clientId, rule_id: ruleId, q: qParam ?? undefined, sort: sort.sort, order: sort.order, cross_seed: crossSeed, rare: rareOnly || undefined, kind }),
    [kind, advance, page, statusParam, qParam, clientParam, ruleParam, sortParam, crossParam, rareParam],
    { enabled: listing && (settings.data !== undefined || settings.error !== null) },
  )
  // A search that finds nothing in the queue may match a torrent kept by a media server (no candidate row, SPEC 5.5).
  const keptMatches = useApi(() => api.torrents.list({ reason: 'still_in_media_server', q: qParam ?? undefined, client_id: clientId, page_size: 1 }), [qParam, clientParam], { enabled: !!qParam && listing && !unreg })
  const trackers = useApi(() => api.unregistered.trackers(), [unreg], { enabled: unreg })
  const items: Candidate[] = q.data?.items ?? []
  const blind = useUncheckable(unreg && items.some(testFailed))
  const selItems = items.filter((c) => selected.has(c.id))
  const counts = kindCounts(dashboard, listKind)
  const daily = dashboard?.daily_check ?? null
  const inAdvance = daily ? daily.approved_ready + daily.approved_waiting : 0
  const [forcing, setForcing] = useState<{ id: number; name: string }[] | null>(null)

  const toggleStatus = (s: CandidateStatus) => {
    const set = new Set(statuses)
    if (set.has(s)) set.delete(s)
    else set.add(s)
    const arr = ALL_STATUSES.filter((x) => set.has(x))
    setStatusParam(arr.length === 0 ? 'all' : arr.join(','))
  }

  const act = async (verb: CandidateVerb, list: Candidate[]) => {
    setBusyVerb(verb)
    const runId = await runVerb(verb, list, fb)
    setBusyVerb(null)
    if (runId === undefined) return
    if (runId) setApplyRun(runId)
    setSelected(new Set())
    q.reload()
    refreshDashboard()
  }

  const effMode: Mode = mode ?? 'report'
  const bulkVerbs: CandidateVerb[] = (['approve', 'cancel', 'skip', 'exclude', 'reset'] as CandidateVerb[]).filter((v) => selItems.some((c) => offersVerb(c, effMode, v)))
  const bulkOf = (v: CandidateVerb) => selItems.filter((c) => offersVerb(c, effMode, v))
  const later = selItems.filter((c) => offers(c, effMode).later).length
  const approveLabel = (n: number) => (later === 0 ? `Approve (${n})` : later === n ? `${APPROVE_LATER} (${n})` : `Approve (${n - later} now, ${later} later)`)
  // The rest have a reason; say it instead of leaving the owner with Skip and Exclude only.
  const noApprove = selItems.filter((c) => !offersVerb(c, effMode, 'approve') && !offersVerb(c, effMode, 'cancel'))
  const allOnPage = items.length > 0 && items.every((c) => selected.has(c.id))

  const statusChips = (
    <>
        {ALL_STATUSES.map((s) => (
          <button key={s} type="button" className={`chip${counts[s] === 0 ? ' zero' : ''}`} aria-pressed={!mediaKept && !advance && statusParam !== 'all' && statuses.includes(s)} onClick={() => { setAdvanceParam(null); setViewParam(null); toggleStatus(s) }} title={statusHelp(s, effMode, kind)}>
            {statusLabel(s, kind)}
            {counts[s] !== undefined && <span className="n">{counts[s]}</span>}
          </button>
        ))}
        {!unreg && (
          <button type="button" className={`chip${dashboard?.rare === 0 ? ' zero' : ''}`} aria-pressed={rareOnly} onClick={() => setRareParam(rareOnly ? null : '1')} title="Few seeders, or their number is not known. Shown while a limit is set under Rules.">
            Rare
            {dashboard && <span className="n">{dashboard.rare}</span>}
          </button>
        )}
        {!unreg && <button type="button" className="chip" aria-pressed={mediaKept} onClick={() => { setAdvanceParam(null); setViewParam(mediaKept ? null : 'media_kept') }} title={`Replaced in Sonarr/Radarr, but a media server still lists their files, so they are kept.${staleNote(dashboard) ? ` Count ${staleNote(dashboard)}.` : ''}`}>
          Kept by media server
          {dashboard && <span className="n">{dashboard.kept_by_media_server}</span>}
        </button>}
    </>
  )
  const filterFields = (
      <div className="filters">
        <div className="field grow">
          <label htmlFor="cand-q">Search</label>
          <input id="cand-q" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Torrent name, title or hash" />
        </div>
        <div className="field">
          <label htmlFor="cand-client">Download client</label>
          <select id="cand-client" value={clientParam ?? ''} onChange={(e) => setClientParam(e.target.value || null)}>
            <option value="">All clients</option>
            {clients.data?.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>
        {!unreg && <div className="field">
          <label htmlFor="cand-rule">Rule</label>
          <select id="cand-rule" value={ruleParam ?? ''} onChange={(e) => setRuleParam(e.target.value || null)}>
            <option value="">All rules</option>
            {rules.data?.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        </div>}
        <div className="field">
          <label htmlFor="cand-kind">Grabbed by</label>
          <select id="cand-kind" value={crossParam ?? ''} onChange={(e) => setCrossParam(e.target.value || null)}>
            <option value="">All torrents</option>
            <option value="false">Sonarr/Radarr</option>
            <option value="true">Cross-seeds only</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="cand-sort">Sort</label>
          <select id="cand-sort" value={sort.value} onChange={(e) => setSortParam(e.target.value === 'superseded' ? null : e.target.value)}>
            {SORTS.map((s) => (
              <option key={s.value} value={s.value}>
                {unreg && s.value === 'superseded' ? 'Reported since (oldest first)' : s.label}
              </option>
            ))}
          </select>
        </div>
      </div>
  )
  const activeFilters = [statusParam !== null && statusParam !== 'all', mediaKept, qParam, clientParam, ruleParam, crossParam, rareParam].filter(Boolean).length

  return (
    <>
      <PageHead title="Candidates" sub={unreg ? 'Torrents that their tracker has deleted. Nothing here is removed without your approval.' : trackersView ? 'How your trackers answered in the last scan, and what their messages mean.' : 'Torrents that Sonarr/Radarr have fully replaced. Each one is checked against its tracker rule before anything happens to it.'}>
        <button type="button" className="btn" onClick={() => { q.reload(); refreshDashboard(); if (unreg) trackers.reload() }} disabled={q.loading || !listing}>
          <Icon name="refresh" size={16} /> Refresh
        </button>
      </PageHead>

      {split && (
        <div className="tabs" role="tablist" aria-label="Kinds of candidates">
          <button type="button" role="tab" aria-selected={!unreg && !trackersView && !advance} onClick={() => { setAdvanceParam(null); setViewParam(null); setStatusParam(null); setKindParam(null) }}>
            Superseded
          </button>
          <button type="button" role="tab" aria-selected={unreg && !advance} onClick={() => { setAdvanceParam(null); setViewParam(null); setStatusParam(null); setKindParam('unregistered') }}>
            Unregistered{(dashboard?.unregistered_pending ?? 0) > 0 && <span className="tab-count" aria-label={`${dashboard!.unregistered_pending} waiting for approval`}>{dashboard!.unregistered_pending}</span>}
          </button>
          <button type="button" role="tab" aria-selected={trackersView} onClick={() => { setAdvanceParam(null); setStatusParam(null); setKindParam(null); setViewParam('trackers') }}>
            Trackers
          </button>
        </div>
      )}

      {mode === 'report' && !trackersView && (
        <Callout tone="info" title="Report-only mode.">
          Nothing is removed and approval is not available. Switch to {MODE_LABEL.manual} in <Link to="/settings">Settings</Link> to review and approve candidates.
        </Callout>
      )}
      {mode === 'auto' && !unreg && !trackersView && (
        <Callout tone="warn" title="Automatic mode.">
          Eligible candidates are acted on in every run without approval. Only torrents with video files that were never imported wait for you. Skip or exclude anything you want to keep.
        </Callout>
      )}
      {applyRun !== null && (
        <Panel>
          <RunProgress
            runId={applyRun}
            onDone={(r) => {
              setApplyRun(null)
              fb.toast(`Apply run #${r.id} ${r.status}: ${runSummary(r)}`, r.status === 'succeeded' ? 'ok' : 'warn')
              q.reload()
              refreshDashboard()
            }}
          />
        </Panel>
      )}

      {trackersView && <TrackersView />}
      {unreg && (
        <>
          <TrackerHolds trackers={trackers.data ?? []} onChanged={() => { trackers.reload(); refreshDashboard(); q.reload() }} />
          <p className="small muted">{NO_SEEDING_RULES}</p>
          {settings.data?.unregistered_auto === 'show_only' && (
            <Link to="/automatic" className="auto-link">
              <span>
                <strong>{plural(dashboard?.would_remove ?? 0, 'torrent')} would have been removed</strong>
                <span className="small muted"> Show only: go through the list</span>
              </span>
              <Icon name="chevronRight" size={18} />
            </Link>
          )}
        </>
      )}

      {!trackersView && <>
      <div className="chip-group" role="group" aria-label="Filter by status">
        <button type="button" className="chip" aria-pressed={!mediaKept && !advance && statusParam === null} onClick={() => { setAdvanceParam(null); setViewParam(null); setStatusParam(null) }}>
          Active
        </button>
        <button type="button" className="chip" aria-pressed={!mediaKept && !advance && statusParam === 'all'} onClick={() => { setAdvanceParam(null); setViewParam(null); setStatusParam('all') }}>
          All
        </button>
        {daily && (
          <button type="button" className={`chip${inAdvance === 0 ? ' zero' : ''}`} aria-pressed={advance} onClick={() => { setViewParam(null); setAdvanceParam(advance ? null : '1') }} title="Approved before they were ready. The daily check removes them once they are.">
            Approved for later
            <span className="n">{inAdvance}</span>
          </button>
        )}
        {!PHONE && statusChips}
      </div>
      {PHONE ? (
        <details className="phone-filters">
          <summary className="btn">
            <Icon name="search" size={16} /> Search and filters
            {activeFilters > 0 && <span className="tab-count">{activeFilters}</span>}
          </summary>
          <div className="chip-group" role="group" aria-label="More status filters">
            {statusChips}
          </div>
          {filterFields}
        </details>
      ) : (
        filterFields
      )}
      </>}
      {advance && daily && (
        <Panel title="Approved in advance">
          <DailyCheckStatus d={daily} link={false} />
        </Panel>
      )}
      {listing && !advance && items.some((c) => c.status === 'waiting' && offers(c, effMode).later) && (
        <p className="later-hint">
          <strong>{APPROVE_LATER}</strong> removes nothing now. The daily check{daily ? ` (${daily.time})` : ''} removes the torrent once all its rules are met. You can cancel until then.
        </p>
      )}
      {listing && !unreg && qParam && (keptMatches.data?.total ?? 0) > 0 && (
        <Callout tone="info" title={`${plural(keptMatches.data!.total, 'torrent')} matching "${qParam}" ${keptMatches.data!.total === 1 ? 'is' : 'are'} kept by a media server.`}>
          Sonarr/Radarr replaced {keptMatches.data!.total === 1 ? 'it' : 'them'}, but a media server still lists the files, so {keptMatches.data!.total === 1 ? 'it is' : 'they are'} not in the queue.{' '}
          <button type="button" className="linklike" onClick={() => setViewParam('media_kept')}>
            Show {keptMatches.data!.total === 1 ? 'it' : 'them'}
          </button>
        </Callout>
      )}

      {mediaKept && staleNote(dashboard) && (
        <Callout tone="warn" title="The latest run was partial.">
          This list is {staleNote(dashboard)}: a source could not be read, so the last run did not re-check these torrents. Nothing is removed while runs are partial.
        </Callout>
      )}
      {mediaKept ? <MediaKeptList key={`${qParam}|${clientParam}|${crossParam}`} q={qParam} clientId={clientId} crossSeed={crossSeed} /> : null}
      {listing && <QueryView q={q} loadingLabel="Loading candidates…">
        {(pg) => (
          <Panel bodyless>
            {selItems.length > 0 && (
              <div className="bulkbar" role="region" aria-label="Bulk actions">
                <span className="sel">
                  {plural(selItems.length, 'selected', 'selected')} · {formatBytes(selItems.reduce((s, c) => s + c.size_bytes, 0))}
                </span>
                {bulkVerbs.map((v) => (
                  <button key={v} type="button" className={`btn sm${v !== 'approve' ? '' : later === bulkOf(v).length ? ' primary' : ' danger'}`} disabled={busyVerb !== null} onClick={() => void act(v, bulkOf(v))}>
                    {busyVerb === v && <Spinner small />} {v === 'approve' ? approveLabel(bulkOf(v).length) : `${VERB_LABEL[v]} (${bulkOf(v).length})`}
                  </button>
                ))}
                {effMode !== 'report' && selItems.some((c) => c.approval && (c.status === 'waiting' || c.approval.can_force)) && (
                  <MoreMenu>
                    <button type="button" className="btn danger-outline" onClick={() => setForcing(selItems.map((c) => ({ id: c.id, name: c.name })))}>
                      Remove now… ({selItems.length})
                    </button>
                    <p className="small muted m0">Skips rules that are not met yet, such as seed time. You see what is skipped before anything is removed.</p>
                  </MoreMenu>
                )}
                <button type="button" className="btn sm ghost" onClick={() => setSelected(new Set())}>
                  Clear
                </button>
                {noApprove.length > 0 && <NotApprovable items={noApprove} all={noApprove.length === selItems.length} mode={effMode} />}
              </div>
            )}
            {pg.items.length === 0 ? (
              <Empty icon="queue" title={statusParam === null && !qParam && !clientParam && !ruleParam ? 'Nothing to review' : 'No candidates match'}>
                {statusParam === null && !qParam && !clientParam && !ruleParam ? unreg ? 'No tracker has deleted any of your torrents. They appear here after a scan finds one.' : 'No superseded torrents are waiting. Candidates appear here after a scan finds torrents that the library no longer uses.' : 'Try other filters or choose "All".'}
              </Empty>
            ) : (
              <>
                <div className="table-wrap">
                  <table className="table cards">
                    <thead>
                      <tr>
                        <th scope="col" className="check">
                          {unreg ? <span className="sr-only">Select</span> : <input type="checkbox" checked={allOnPage} onChange={() => setSelected(allOnPage ? new Set() : new Set(items.map((c) => c.id)))} aria-label="Select all on this page" />}
                        </th>
                        <th scope="col">Torrent</th>
                        <th scope="col">Status</th>
                        <th scope="col">{unreg ? 'Reported since' : 'Superseded'}</th>
                        <th scope="col">{unreg ? 'If you approve' : 'Rule / action'}</th>
                        <th scope="col" className="num">Size</th>
                        <th scope="col" className="actions">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {items.map((c) => {
                        const o = offers(c, effMode)
                        const sel = selected.has(c.id)
                        // A superseded candidate can carry this, too; then it only adds a line.
                        const u = c.kind === 'unregistered' ? c.unregistered : null
                        return (
                          <tr key={c.id} className={sel ? 'selected' : undefined}>
                            <td className="check">
                              <input
                                type="checkbox"
                                checked={sel}
                                aria-label={`Select ${c.name}`}
                                onChange={() =>
                                  setSelected((s) => {
                                    const n = new Set(s)
                                    if (n.has(c.id)) n.delete(c.id)
                                    else n.add(c.id)
                                    return n
                                  })
                                }
                              />
                            </td>
                            <td className="primary-cell name">
                              <button type="button" className="link" onClick={() => setIdParam(String(c.id))}>
                                {c.name}
                              </button>
                              {c.kind === 'unregistered' && <UnregisteredBadge />}
                              {c.is_cross_seed && <CrossSeedBadge />}
                              {unaccountedText(c) && c.status !== 'done' && c.status !== 'gone' && (
                                <span className="secondary text-danger">
                                  <Icon name="alert" size={12} /> {c.unaccounted_files ? `${plural(c.unaccounted_files, 'video file')} never imported` : 'Not known whether every video was imported'}
                                </span>
                              )}
                              {c.rare && (
                                <>
                                  {' '}
                                  <Badge tone="warn" title={rareText(c) ?? undefined}>
                                    Rare
                                  </Badge>
                                </>
                              )}
                              {u && c.listing && evidence(c) && (
                                <span className={`secondary ${c.listing.contradicts ? 'text-danger' : ''}`}>
                                  {c.listing.contradicts && <Icon name="alert" size={12} />} {evidence(c)!.tone === 'muted' && testFailed(c) && blind.has(c.tracker_host ?? '') ? `${CANNOT_CHECK} on its site.` : evidence(c)!.title}
                                </span>
                              )}
                              {u && (
                                <span className="secondary tracker-line">
                                  {u.tracker_host ?? 'A tracker'}: “{u.message}”
                                </span>
                              )}
                              <span className="secondary">
                                {c.media.length > 0 && `${c.media.length === 1 ? c.media[0].title : `${c.media.length} items · ${c.media[0].title.split(' - ')[0]}`} · `}
                                {c.client_name}
                                {!u && (c.rare || c.seeders != null) && ` · ${seedersText(c.seeders)}`}
                              </span>
                              {pendingRevocation(c) && (
                                <span className="secondary text-warn" title={revocationText(pendingRevocation(c)!)}>
                                  <Icon name="alert" size={12} /> {revocationShort(pendingRevocation(c)!)}
                                </span>
                              )}
                            </td>
                            <td data-label="Status" className="status-col">
                              <Badge tone={STATUS_TONE[c.status]} title={statusHelp(c.status, effMode, c.kind, c.requires_approval)}>
                                {statusLabel(c.status, c.kind)}
                              </Badge>
                              {c.advance_approval && c.status === 'waiting' && <Badge tone="ok">Approved</Badge>}
                              {candidateHeadline(c) && <div className="small text-warn">{candidateHeadline(c)}</div>}
                              {c.approval ? (
                                <WaitInfo c={c} now={now} />
                              ) : (
                                <>
                                  {c.status === 'waiting' && u && !c.reasons.some((x) => x.code === 'unregistered_tracker_unhealthy') && !persistence(u, now).done && <div className="small muted">{persistence(u, now).text}</div>}
                                  {c.status === 'waiting' && c.eligible_at && !u && <div className="small muted">eligible {formatRelative(c.eligible_at)}</div>}
                                </>
                              )}
                            </td>
                            <td data-label={u ? 'Reported since' : 'Superseded'} className="nowrap" title={formatDate(u?.since ?? c.superseded_at)}>
                              {formatRelative(u?.since ?? c.superseded_at)}
                              {u && <div className="small muted">{plural(u.scans, 'scan')}</div>}
                            </td>
                            {u ? (
                              <td data-label="If you approve" className="files-cell">
                                <Badge tone={filesPlan(c).deleted ? 'danger' : 'muted'}>{filesPlan(c).label}</Badge>
                                <div className="small muted">{filesPlan(c).why}</div>
                              </td>
                            ) : (
                              <td data-label="Rule / action">
                                <div className="small">{noTracker(c) ? 'No rule' : (c.rule_name ?? '-')}</div>
                                {c.planned_action && !noTracker(c) && <Badge tone={ACTION_TONE[c.planned_action]}>{ACTION_LABEL[c.planned_action]}</Badge>}
                              </td>
                            )}
                            <td data-label="Size" className="num">
                              {formatBytes(c.size_bytes)}
                              {!u && c.size_bytes !== c.reclaimable_bytes && <div className="small muted">{formatBytes(c.reclaimable_bytes)} freed</div>}
                              {showMayNotFree(c, hardlinks) && (
                                <div>
                                  <Badge tone="warn" title={MAY_NOT_FREE_HELP}>May not free space</Badge>
                                </div>
                              )}
                            </td>
                            <td className="actions">
                              <div className="btn-row">
                                {(o.now || o.later) && (
                                  <button type="button" className={`btn sm${o.later ? ' primary' : ''}`} disabled={busyVerb !== null} onClick={() => void act('approve', [c])}>
                                    <Icon name="check" size={14} /> {o.later ? APPROVE_LATER : c.advance_approval ? 'Remove now' : 'Approve'}
                                  </button>
                                )}
                                {o.cancel && (
                                  <button type="button" className="btn sm" disabled={busyVerb !== null} onClick={() => void act('cancel', [c])}>
                                    {CANCEL_APPROVAL}
                                  </button>
                                )}
                                {o.other.includes('skip') && !o.cancel && (
                                  <button type="button" className="btn sm" disabled={busyVerb !== null} onClick={() => void act('skip', [c])}>
                                    Skip
                                  </button>
                                )}
                                <button type="button" className="btn sm" onClick={() => setIdParam(String(c.id))}>
                                  Details
                                </button>
                              </div>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                <Pager page={pg.page} pageSize={pg.page_size} total={pg.total} onPage={setPage} />
              </>
            )}
          </Panel>
        )}
      </QueryView>}

      {forcing && (
        <ForceDialog
          targets={forcing}
          onClose={() => {
            setForcing(null)
            q.reload()
          }}
          onDone={() => {
            setSelected(new Set())
            q.reload()
            refreshDashboard()
          }}
        />
      )}
      {idParam && (
        <CandidateDetail
          id={Number(idParam)}
          mode={effMode}
          onClose={() => setIdParam(null)}
          onChanged={(runId) => {
            if (runId) setApplyRun(runId)
            q.reload()
            refreshDashboard()
          }}
        />
      )}
    </>
  )
}

/** Ticked torrents without an approve action, and why. */
function NotApprovable({ items, all, mode }: { items: Candidate[]; all: boolean; mode: Mode }) {
  const why = (c: Candidate) => c.approval?.message || (mode === 'report' ? 'Report-only mode never removes anything.' : statusHelp(c.status, mode, c.kind, c.requires_approval))
  const reasons = [...new Set(items.map(why))]
  return (
    <div className="not-approvable small">
      {all ? (items.length === 1 ? 'It cannot be approved:' : 'None of them can be approved:') : `${items.length} of them cannot be approved:`} {reasons.slice(0, 2).join(' ')}
      {reasons.length > 2 && ' Open the others to see why.'}
    </div>
  )
}

/** Torrents kept because a media server still lists their files (headline still_in_media_server, no candidate row). */
function MediaKeptList({ q, clientId, crossSeed }: { q: string | null; clientId: number | undefined; crossSeed: boolean | undefined }) {
  const [page, setPage] = useState(1)
  const r = useApi(() => api.torrents.list({ reason: 'still_in_media_server', q: q ?? undefined, client_id: clientId, cross_seed: crossSeed, page, page_size: PAGE_SIZE }), [q, clientId, crossSeed, page])
  return (
    <QueryView q={r} loadingLabel="Loading kept torrents…">
      {(pg) => (
        <Panel bodyless>
          <p className="small muted" style={{ padding: '10px 14px 0' }}>
            Sonarr/Radarr replaced these, but a media server still lists their files. Empty the media server's trash or rescan the library; ArrJanitor keeps torrents the server still lists. They become candidates once the server no longer shows the files. <PlexHelpLinks />
          </p>
          {pg.items.length === 0 ? (
            <Empty icon="tv" title={q || crossSeed !== undefined ? 'No kept torrents match' : 'Nothing is kept by a media server'}>
              {q || crossSeed !== undefined ? 'Try another search or filter.' : 'Every replaced torrent is either a candidate or not superseded.'}
            </Empty>
          ) : (
            <>
              <div className="table-wrap">
                <table className="table cards">
                  <thead>
                    <tr>
                      <th scope="col">Torrent</th>
                      <th scope="col">Why kept</th>
                      <th scope="col" className="num">Size</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pg.items.map((t) => (
                      <tr key={`${t.client_id}-${t.hash}`}>
                        <td className="primary-cell name">
                          {t.name}
                          {t.is_cross_seed && <CrossSeedBadge />}
                          <span className="secondary">
                            {t.client_name}
                            {t.is_cross_seed && ` · cross-seed of ${t.cross_seed_parents.map((p) => p.name).join(', ')}`}
                          </span>
                          {fileSizesUnknownText(t.file_sizes_unknown) && <span className="secondary text-warn">{fileSizesUnknownText(t.file_sizes_unknown)}</span>}
                          {t.file_list_problem && (
                            <span className="secondary text-warn" title={t.file_list_problem}>
                              File list unusable ({t.file_list_problem}); its data is never deleted
                            </span>
                          )}
                        </td>
                        <td data-label="Why kept" className="small">
                          <span className="text-warn">{t.reasons.find((x) => x.code === 'still_in_media_server')?.message ?? 'Still listed in a media server'}</span>
                        </td>
                        <td data-label="Size" className="num">
                          {formatBytes(t.size_bytes)}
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
