import { useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, CandidateVerb, MediaServer, Mode, Rule } from '../api/types'
import { useApp, useFeedback } from '../lib/ctx'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { Badge, Breakable, Callout, CrossSeedBadge, UnregisteredBadge, ErrorState, Loading, PlexHelpLinks, Spinner } from '../components/ui'
import { copyText } from '../lib/copy'
import { formatBytes, formatDate, formatHours, formatRatio, formatRelative, formatSeconds, plural, shortHash } from '../lib/format'
import { ACTION_LABEL, ACTION_TONE, MEDIA_STATUS_LABEL, MEDIA_STATUS_TONE, REASON_LABEL, statusHelp, statusLabel, STATUS_LABEL, STATUS_TONE, VERB_LABEL, INDEXING_MULTI_CLIENT_NOTE, MAY_NOT_FREE_HELP, fileSizesUnknownText, humanizeMessage, mediaServerHeadline, reasonTone } from '../lib/labels'
import { pendingRevocation, revocationText } from '../lib/approvalScope'
import { Link } from '../lib/router'
import { testFailed, useUncheckable } from '../lib/uncheckable'
import { useApi } from '../lib/useApi'
import { runVerb } from './candidateActions'
import { eligibility } from '../lib/eligibility'
import { groupGate, memberWhen, waitSentence } from '../lib/dataGroup'
import { fileListNote, linkedCopyNote, sharingNote, showMayNotFree, unreadNote, type NoteInput } from '../lib/dataNotes'
import { filesPlan, holdOf } from '../lib/unregistered'
import { APPROVE_LATER, CANCEL_APPROVAL, offers } from '../lib/advance'
import { evidence, rareText } from '../lib/evidence'
import { ListingInfo } from '../components/ListingInfo'
import { HoldNote } from '../components/ReleaseHold'
import { WaitInfo } from '../components/WaitInfo'
import { ForceDialog } from './ForceDialog'
import { NeverImported, UnregisteredDetail } from './Unregistered'

interface Extra {
  rule: Rule | null
  servers: MediaServer[] | null
}

/** Seed time and ratio come with the candidate; the rule's thresholds come from /rules. */
async function loadExtra(c: Candidate): Promise<Extra> {
  const [rules, servers] = await Promise.allSettled([api.rules.list(), c.media_server_checks.length ? api.mediaServers.list() : Promise.resolve([])])
  return {
    rule: rules.status === 'fulfilled' ? (rules.value.find((r) => r.id === c.rule_id) ?? null) : null,
    servers: servers.status === 'fulfilled' ? servers.value : null,
  }
}

export function CandidateDetail({ id, mode, onClose, onChanged }: { id: number; mode: Mode; onClose: () => void; onChanged: (applyRunId: number | null) => void }) {
  const q = useApi(() => api.candidates.get(id), [id])
  const extra = useApi(() => (q.data ? loadExtra(q.data) : Promise.resolve<Extra>({ rule: null, servers: null })), [q.data?.id], { enabled: !!q.data })
  const fb = useFeedback()
  const [busy, setBusy] = useState<CandidateVerb | null>(null)
  const c = q.data

  const act = async (verb: CandidateVerb, deleteData?: boolean) => {
    if (!c) return
    setBusy(verb)
    const runId = await runVerb(verb, [c], fb, deleteData)
    setBusy(null)
    if (runId === undefined) return
    q.reload()
    onChanged(runId)
  }

  const o = c ? offers(c, mode) : null
  const [forcing, setForcing] = useState(false)
  // The other choice about the files, only where the server allows one (SPEC 5.7 U7).
  const otherFiles = c?.kind === 'unregistered' && c.unregistered && c.unregistered.data_choice !== 'keep_required' && (o?.now || o?.later) ? !c.delete_data : null
  return (
    <>
    <Modal
      title={c ? <Breakable text={c.name} /> : 'Candidate'}
      onClose={onClose}
      wide
      busy={busy !== null}
      footer={
        c && (
          <>
            <div className="left">
              {c.kind === 'unregistered' && mode === 'report' && (c.status === 'eligible' || c.status === 'pending_approval') && <span className="small muted">Report-only mode: approval is not available.</span>}
              {otherFiles !== null && (
                <button type="button" className={`btn${otherFiles ? ' danger-outline' : ''}`} disabled={busy !== null} onClick={() => void act('approve', otherFiles)}>
                  {otherFiles ? 'Delete the files too…' : 'Approve, but keep the files…'}
                </button>
              )}
              {c.kind !== 'unregistered' && mode !== 'manual' && c.status === 'eligible' && <span className="small muted">Approval is only available in manual approval mode.</span>}
            </div>
            {o?.now && (
              <button type="button" className={`btn${c.delete_data || c.kind !== 'unregistered' ? ' danger' : ' primary'}`} disabled={busy !== null} onClick={() => void act('approve')}>
                {busy === 'approve' ? <Spinner small /> : <Icon name="check" size={16} />} {c.advance_approval ? "Don't wait, remove it now" : c.kind === 'unregistered' ? (c.delete_data ? 'Approve and delete files' : 'Approve, files stay') : VERB_LABEL.approve}
              </button>
            )}
            {o?.later && (
              <button type="button" className="btn primary" disabled={busy !== null} onClick={() => void act('approve')}>
                {busy === 'approve' ? <Spinner small /> : <Icon name="check" size={16} />} {APPROVE_LATER}
              </button>
            )}
            {o?.cancel && (
              <button type="button" className="btn" disabled={busy !== null} onClick={() => void act('cancel')}>
                {busy === 'cancel' ? <Spinner small /> : <Icon name="undo" size={16} />} {CANCEL_APPROVAL}
              </button>
            )}
            {o?.other.map((v) => (
              <button key={v} type="button" className="btn" disabled={busy !== null} onClick={() => void act(v)}>
                {busy === v ? <Spinner small /> : <Icon name={v === 'skip' ? 'skip' : v === 'exclude' ? 'ban' : 'undo'} size={16} />} {VERB_LABEL[v]}
              </button>
            ))}
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
          </>
        )
      }
    >
      {!c ? q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : <Loading /> : <Body c={c} mode={mode} extra={extra.data} extraLoading={extra.loading} onForce={() => setForcing(true)} />}
    </Modal>
    {forcing && c && (
      <ForceDialog
        targets={[{ id: c.id, name: c.name }]}
        onClose={() => {
          setForcing(false)
          q.reload()
        }}
        onDone={() => onChanged(null)}
      />
    )}
    </>
  )
}

function Body({ c, mode, extra, extraLoading, onForce }: { c: Candidate; mode: Mode; extra: Extra | undefined; extraLoading: boolean; onForce: () => void }) {
  const [copied, setCopied] = useState(false)
  const [now] = useState(() => Date.now())
  const unreg = c.kind === 'unregistered'
  const hold = holdOf(c, useApp().dashboard)
  const blind = useUncheckable(unreg && testFailed(c))
  const noTracker = c.reasons.some((r) => r.code === 'no_tracker_host')
  const revocation = pendingRevocation(c)
  // The hardlinks setting decides how linked copies are worded (SPEC 6.4); null while loading or unreadable.
  const settings = useApi(() => api.settings.get(), [])
  const hardlinks = settings.data?.cross_seeds_use_hardlinks ?? null
  // File sizes the client could not give are only on the torrent record.
  const torrent = useApi(() => api.torrents.list({ hash: c.hash, client_id: c.client_id, page_size: 1 }), [c.hash, c.client_id])
  const sizesUnknown = fileSizesUnknownText(torrent.data?.items[0]?.file_sizes_unknown)
  const replaced = c.media.filter((m) => m.status === 'replaced').length
  const copy = () => {
    void copyText(c.hash).then((ok) => {
      if (!ok) return
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    })
  }
  return (
    <div className="stack" style={{ gap: 4 }}>
      <div className="row">
        <Badge tone={STATUS_TONE[c.status]}>{statusLabel(c.status, c.kind)}</Badge>
        {c.kind === 'unregistered' && <UnregisteredBadge />}
        {c.is_cross_seed && <CrossSeedBadge />}
        <span className="small muted">{statusHelp(c.status, mode, c.kind, c.requires_approval)}</span>
      </div>
      <SummaryAndNotes c={c} />
      <NeverImported c={c} />
      {hold && <HoldNote hold={hold} />}
      {c.listing?.contradicts && <Callout tone="danger" title={evidence(c)!.title}>{evidence(c)!.text}</Callout>}
      {rareText(c) && <Callout tone="warn" title="Rare.">{rareText(c)}</Callout>}
      {revocation && (
        <Callout tone="warn">
          <strong>{revocationText(revocation)}</strong> {c.status === 'kept' || c.status === 'not_superseded' ? 'It is not removed' : revocation.cause !== 'more_destructive' ? 'Nothing runs until you approve again' : 'An approval covers only the action shown when you approved it. Nothing runs until you approve again'}
          {' '}(revoked {formatRelative(revocation.at)}).
        </Callout>
      )}
      <StateNotes c={c} />
      {(c.status === 'waiting' || c.advance_approval) && (
        <section className="when-box">
          <h3>{c.status !== 'waiting' ? 'Approved in advance' : unreg ? 'Making sure it is really gone' : 'What it waits for'}</h3>
          <WaitInfo c={c} now={now} full />
        </section>
      )}
      {mediaServerHeadline(c) && (
        <Callout tone="warn" title={`${mediaServerHeadline(c)}.`}>
          ArrJanitor keeps this torrent while a media server still shows a file that came from it. Details under Media servers below.
        </Callout>
      )}
      {c.reasons.some((r) => r.code === 'file_lists_incomplete') && (
        <Callout tone="info" title="Waiting for file-list indexing.">
          Data is deleted only after ArrJanitor knows every torrent's file list, so it can see torrents that share files. {INDEXING_MULTI_CLIENT_NOTE}
          <div className="small muted mt">Server: {humanizeMessage(c.reasons.find((r) => r.code === 'file_lists_incomplete')?.message ?? '')}</div>
        </Callout>
      )}
      {c.result_message && (
        <Callout tone={c.status === 'failed' ? 'danger' : c.status === 'done' ? 'ok' : 'info'} title="Result:">
          {c.result_message}
          {c.executed_at ? ` (${formatDate(c.executed_at)})` : ''}
        </Callout>
      )}

      <h3 className="section-title">Summary</h3>
      <dl className="kv">
        <dt>Client</dt>
        <dd>{c.client_name}</dd>
        <dt>Hash</dt>
        <dd className="row" style={{ gap: 6 }}>
          <code>{c.hash}</code>
          <button type="button" className="btn sm icon" onClick={copy} aria-label="Copy hash" title="Copy hash">
            <Icon name={copied ? 'check' : 'copy'} size={14} />
          </button>
        </dd>
        <dt>Tracker</dt>
        <dd className="mono">{c.tracker_host ?? <span className="muted">none reported</span>}</dd>
        {!unreg && (
          <>
            <dt>Seeders</dt>
            <dd>{c.seeders == null ? <span className="muted">not known</span> : `${c.seeders} including you`}</dd>
          </>
        )}
        <dt>Size</dt>
        <dd>
          {formatBytes(c.size_bytes)}
          {c.reclaimable_bytes !== c.size_bytes && <span className="muted"> · {formatBytes(c.reclaimable_bytes)} would be freed</span>}
          {showMayNotFree(c, hardlinks) && (
            <>
              {' '}
              <Badge tone="warn" title={MAY_NOT_FREE_HELP}>May not free space</Badge>
            </>
          )}
        </dd>
        <dt>Planned action</dt>
        <dd>
          {noTracker ? <span className="muted">None (no tracker, no rule)</span> : c.planned_action ? <Badge tone={ACTION_TONE[c.planned_action]}>{ACTION_LABEL[c.planned_action]}</Badge> : <span className="muted">None (kept)</span>}
          {c.planned_action === 'tag' && c.action_tag && <code> {c.action_tag}</code>}
          {c.delete_data && !noTracker && <span className="text-danger small"> · deletes data from disk</span>}
          {unreg && !c.delete_data && c.planned_action && <span className="small muted"> · {filesPlan(c).why}</span>}
        </dd>
        {c.decided_by && (
          <>
            <dt>Decision</dt>
            <dd>
              {c.decided_by} · {formatDate(c.decided_at)}
            </dd>
          </>
        )}
      </dl>

      {c.cross_seed_parents.length > 0 && <CrossSeedParents c={c} />}

      {!unreg && c.unregistered && (
        <p className="small muted">
          {c.unregistered.tracker_host ?? 'Its tracker'} also reports this torrent as deleted (“{c.unregistered.message}”).
        </p>
      )}
      {unreg && <UnregisteredDetail c={c} now={now} torrent={torrent.data?.items[0]} />}
      <ListingInfo c={c} blind={testFailed(c) ? blind.get(c.tracker_host ?? '') : undefined} />
      {c.auto_removal && (
        <>
          <h3 className="section-title">If ArrJanitor removed by itself</h3>
          <p className="small">
            <Badge tone={c.auto_removal.ready ? 'info' : 'muted'}>{c.auto_removal.ready ? 'Would be removed' : 'Not yet'}</Badge> {c.auto_removal.message}
          </p>
        </>
      )}

      <h3 className="section-title">{unreg ? 'In your library' : c.status === 'not_superseded' ? 'Sonarr/Radarr history' : 'Why it is superseded'}</h3>
      {unreg && c.media.length === 0 && <p className="small">Sonarr/Radarr never imported anything from this torrent.</p>}
      {!unreg && <p className="small">
        Superseded <strong title={formatDate(c.superseded_at)}>{formatRelative(c.superseded_at)}</strong> ({formatDate(c.superseded_at)}): {replaced} of {plural(c.media.length, 'library item')} now use a file from a later import.
      </p>}
      {c.media.length > 0 && <div className="table-wrap">
        <table className="table cards">
          <thead>
            <tr>
              <th scope="col">Item</th>
              <th scope="col">{c.is_cross_seed ? 'Imported from the original' : 'Imported from this torrent'}</th>
              <th scope="col">Status</th>
              <th scope="col">Replaced</th>
              <th scope="col">Replaced by</th>
            </tr>
          </thead>
          <tbody>
            {c.media.map((m) => (
              <tr key={`${m.instance_id}-${m.media_type}-${m.media_id}`}>
                <td className="primary-cell name">{m.title}</td>
                <td data-label="Imported" className="nowrap">
                  {formatDate(m.imported_at)}
                </td>
                <td data-label="Status">
                  <Badge tone={MEDIA_STATUS_TONE[m.status]}>{MEDIA_STATUS_LABEL[m.status]}</Badge>
                </td>
                <td data-label="Replaced" className="nowrap">
                  {formatDate(m.replaced_at)}
                </td>
                <td data-label="Replaced by">
                  {m.replaced_by_title ? (
                    <span className="release" title={m.replaced_by_download_id ? `Download id ${m.replaced_by_download_id}` : undefined}>
                      <Breakable text={m.replaced_by_title} />
                    </span>
                  ) : m.replaced_by_download_id ? (
                    <code title={m.replaced_by_download_id}>{shortHash(m.replaced_by_download_id)}</code>
                  ) : m.status === 'replaced' ? (
                    <span className="muted">Manual import (no download id)</span>
                  ) : (
                    '-'
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>}

      <MediaServerSection c={c} servers={extra?.servers ?? null} />

      <h3 className="section-title">
        {unreg ? 'Details' : 'Safety checks'}
        {!unreg && !noTracker && c.rule_name && (
          <>
            {' '}
            · rule <Link to="/rules">{c.rule_name}</Link>
          </>
        )}
      </h3>
      {unreg ? null : extraLoading && !extra ? <Loading label="Loading rule…" /> : <Requirements c={c} extra={extra} />}
      <ul className="reason-list mt">
        {c.reasons.map((r, i) => (
          <li key={i}>
            <Badge tone={reasonTone(r.code)}>{REASON_LABEL[r.code] ?? r.code}</Badge>
            <span className="small">{humanizeMessage(r.message)}</span>
          </li>
        ))}
      </ul>
      {sharingNote(c) && (
        <Callout tone="info" title="Shares data.">
          Uses the same files as{' '}
          {[
            c.shares_data_with.length ? `${plural(c.shares_data_with.length, 'torrent')} in ${c.client_name} (${c.shares_data_with.map(shortHash).join(', ')})` : '',
            ...c.shares_data_with_other_clients.map((s) => `${shortHash(s.hash)} in ${s.client_name}`),
          ]
            .filter(Boolean)
            .join('; ')}
          . {sharingNote(c)}
        </Callout>
      )}
      <LinkedCopies c={c} hardlinks={hardlinks} />
      <UnreadClients c={c} />
      {sizesUnknown && <p className="small text-warn">{sizesUnknown}</p>}
      {fileListNote(c) && <Callout tone="warn" title="No usable file list.">{fileListNote(c)}</Callout>}
      <DataGroup c={c} />
      <ForceSection c={c} mode={mode} onForce={onForce} />
    </div>
  )
}

/** Kept away from the approve button on purpose: this skips rules. */
export function ForceSection({ c, mode, onForce }: { c: Pick<Candidate, 'status' | 'approval'>; mode: Mode; onForce: () => void }) {
  // Only where rules are still open: a ready torrent is simply approved.
  if (!c.approval || c.status !== 'waiting') return null
  if (mode === 'report')
    return <p className="small muted mt">Remove now is not available: report-only mode never removes anything.</p>
  return (
    <section className="force-section">
      <h3>Remove it before it is ready</h3>
      <p className="small">
        {c.approval.can_force
          ? 'This skips rules it does not meet yet, such as seed time. The tracker may count that against you. You see everything first; nothing is removed until you confirm.'
          : 'This torrent cannot be removed ahead of time.'}
      </p>
      <button type="button" className={`btn${c.approval.can_force ? ' danger-outline' : ''}`} onClick={onForce}>
        {c.approval.can_force ? 'Remove now…' : 'Show why'}
      </button>
    </section>
  )
}

function MediaServerSection({ c, servers }: { c: Candidate; servers: MediaServer[] | null }) {
  const checks = c.media_server_checks
  const stamp = (id: number) => {
    const srv = servers?.find((x) => x.id === id)
    if (!srv) return null
    if (srv.last_error)
      return (
        <Callout tone="warn" title={`${srv.name} cannot be read right now.`}>
          This result is from the last successful check{srv.last_sync_at ? ` (${formatDate(srv.last_sync_at)})` : ''} and may be out of date. While {srv.name} is unavailable every run is partial: nothing is removed and the queue does not change. <span className="muted">({srv.last_error})</span>
        </Callout>
      )
    if (!srv.enabled) return <div className="small muted">{srv.name} is disabled; this is the result of its last check.</div>
    return srv.last_sync_at ? <div className="small muted" title={formatDate(srv.last_sync_at)}>As of the last check, {formatRelative(srv.last_sync_at)}.</div> : null
  }
  return (
    <>
      <h3 className="section-title">Media servers</h3>
      {checks.length === 0 ? (
        <p className="small muted">
          {c.reasons.some((r) => r.code === 'media_server_unavailable')
            ? 'A media server could not be read, so this torrent is kept until it can be checked.'
            : <>No media-server check for this torrent (none configured, or it was kept before the check). <Link to="/media-servers">Media servers</Link></>}
        </p>
      ) : (
        <ul className="reason-list">
          {checks.map((s) => (
            <li key={s.server_id} style={{ display: 'block' }}>
              {stamp(s.server_id)}
              {s.listed ? (
                <>
                  <span className="row">
                    <Badge tone="warn">Still listed</Badge>
                    <span>
                      Still listed in {s.server_name}: <strong>{s.matches[0]?.item_title ?? 'an item'}</strong>
                      {s.matches.length > 1 ? ` and ${s.matches.length - 1} more` : ''}. Kept until {s.server_name} no longer shows these files: empty its trash or rescan the library. <PlexHelpLinks />
                    </span>
                  </span>
                  <div className="table-wrap mt">
                    <table className="table cards">
                      <thead>
                        <tr>
                          <th scope="col">Item</th>
                          <th scope="col">Library</th>
                          <th scope="col">Path in {s.server_name}</th>
                          <th scope="col">Matched by</th>
                        </tr>
                      </thead>
                      <tbody>
                        {s.matches.map((m) => (
                          <tr key={`${m.item_key}-${m.server_path}`}>
                            <td className="primary-cell name">{m.item_title}</td>
                            <td data-label="Library">{m.library}</td>
                            <td data-label="Path" className="mono small" style={{ overflowWrap: 'anywhere' }}>
                              {m.server_path}
                            </td>
                            <td data-label="Matched by">{MATCH_LABEL[m.match] ?? m.match}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              ) : (
                <span className="row">
                  <Badge tone="ok">Not listed</Badge>
                  <span>{s.server_name} no longer lists any file from this torrent.</span>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

const MATCH_LABEL: Record<string, string> = { path: 'Library path', name_size: 'File name and size' }

function Requirements({ c, extra }: { c: Candidate; extra: Extra | undefined }) {
  const [now] = useState(() => Date.now())
  const rule = extra?.rule
  const known = c.seeding_time_s != null || c.ratio != null || c.completed_at != null
  const seedH = c.seeding_time_s != null ? c.seeding_time_s / 3600 : c.completed_at ? (now - new Date(c.completed_at).getTime()) / 3_600_000 : null
  // The grace starts again when a torrent came back (SPEC 6.2).
  const graceFrom = c.reappeared_at && c.reappeared_at > c.superseded_at ? c.reappeared_at : c.superseded_at
  const sinceH = (now - new Date(graceFrom).getTime()) / 3_600_000
  const noTracker = c.reasons.some((r) => r.code === 'no_tracker_host')
  const mark = (ok: boolean | null) => (ok === null ? <span className="text-muted">unknown</span> : ok ? <span className="text-ok">met</span> : <span className="text-warn">not met</span>)
  const seedOk = rule?.min_seed_time_hours == null ? null : seedH === null ? false : seedH >= rule.min_seed_time_hours
  const ratioOk = rule?.min_ratio == null ? null : c.ratio == null ? false : c.ratio >= rule.min_ratio
  const elig = eligibility({ decision: c.decision, eligibleAt: c.eligible_at, supersededAt: graceFrom, noTracker, rule: rule ?? null, seedH, ratio: c.ratio, now, groupWaiting: c.reasons.some((r) => r.code === 'group_waiting') })
  if (noTracker) return <p className="small muted">No rule can be chosen without a tracker, so seed time, ratio and grace are not checked.</p>
  return (
    <>
      <div className="req-grid">
        <div className="req">
          <div className="label">Seed time</div>
          <div className="value">{seedH === null ? '-' : formatSeconds(seedH * 3600)}</div>
          <div className="vs">
            {rule?.min_seed_time_hours != null ? (
              <>
                needs ≥ {formatHours(rule.min_seed_time_hours)} · {mark(seedH === null ? null : seedOk)}
              </>
            ) : (
              'no requirement'
            )}
          </div>
        </div>
        <div className="req">
          <div className="label">Ratio</div>
          <div className="value">{c.ratio == null ? '-' : formatRatio(c.ratio)}</div>
          <div className="vs">
            {rule?.min_ratio != null ? (
              <>
                needs ≥ {formatRatio(rule.min_ratio)} · {mark(c.ratio == null ? null : ratioOk)}
              </>
            ) : (
              'no requirement'
            )}
          </div>
        </div>
        <div className="req">
          <div className="label">{graceFrom === c.superseded_at ? 'Grace since superseded' : 'Grace since it came back'}</div>
          <div className="value">{formatHours(Math.max(0, sinceH))}</div>
          <div className="vs">{rule ? <>needs ≥ {formatHours(rule.grace_hours)} · {mark(sinceH >= rule.grace_hours)}</> : '-'}</div>
        </div>
        <div className="req">
          <div className="label">Eligible</div>
          <div className="value" style={{ fontSize: '0.95rem' }}>
            {elig.value}
          </div>
          <div className="vs">{elig.sub}</div>
        </div>
      </div>
      {!known && <p className="small muted mt">Seed time and ratio are unavailable: the torrent is not in the latest snapshot of {c.client_name}.</p>}
    </>
  )
}

/** The server's one-sentence summary, and display-only notes (SPEC 8.9). */
export function SummaryAndNotes({ c }: { c: Pick<Candidate, 'summary' | 'notes'> }) {
  return (
    <>
      {c.summary && <p className="summary">{c.summary}</p>}
      {c.notes.map((n) => (
        <p key={n.code} className="small muted note">
          <Icon name="info" size={14} />
          <span>
            <strong>{n.code === 'seeding_clock_reset' ? 'The seeding clock looks reset. ' : ''}</strong>
            {n.message}
          </span>
        </p>
      ))}
    </>
  )
}

/** States that need more than a badge: no tracker, a vanished torrent with the same files, a torrent that came back. */
export function StateNotes({ c }: { c: Pick<Candidate, 'reasons' | 'client_name' | 'status' | 'shares_data_with_vanished' | 'reappeared_at' | 'removal_confirmed'> }) {
  const vanished = c.shares_data_with_vanished
  const until = vanished.map((v) => v.hold_until).sort().at(-1)
  const active = !['done', 'gone', 'excluded', 'skipped'].includes(c.status)
  return (
    <>
      {c.reasons.some((r) => r.code === 'no_tracker_host') && (
        <Callout tone="warn" title="No tracker reported.">
          {c.client_name} names no tracker for this torrent, so ArrJanitor cannot tell which rule applies. It never removes this torrent by itself: remove it by hand in {c.client_name}, or exclude it here.
        </Callout>
      )}
      {until && (
        <Callout tone="warn" title={`Waits until ${formatDate(until)}.`}>
          {vanished.length === 1 ? 'A torrent' : `${vanished.length} torrents`} with the same files disappeared from {vanished.length === 1 ? 'its' : 'their'} client. If {vanished.length === 1 ? 'it is' : 'they are'} only missing for a moment, deleting the files now would break {vanished.length === 1 ? 'it' : 'them'}.
          <ul className="parent-list mt">
            {vanished.map((v) => (
              <li key={`${v.client_id}-${v.hash}`}>
                <span className="name">{v.name}</span>
                <span className="small muted">
                  {' '}
                  · {v.client_name}, last seen {formatDate(v.last_seen_at)}
                </span>
              </li>
            ))}
          </ul>
        </Callout>
      )}
      {c.reappeared_at && active && (
        <Callout tone="info" title="This torrent came back.">
          It was gone from {c.client_name} and was listed again on {formatDate(c.reappeared_at)}. ArrJanitor treats it as new: an earlier approval no longer counts, and the grace period starts again from that day.
        </Callout>
      )}
      {c.status === 'done' && c.removal_confirmed === false && (
        <Callout tone="info" title="Not confirmed yet.">
          {c.client_name} accepted the removal, but its list could not be read afterwards. The next scan checks it.
        </Callout>
      )}
    </>
  )
}

/** SPEC 6.4 possible linked copies, worded from the API fields and the hardlinks setting (lib/dataNotes). */
export function LinkedCopies({ c, hardlinks }: { c: NoteInput & Pick<Candidate, 'client_name'>; hardlinks: boolean | null }) {
  const note = linkedCopyNote(c, hardlinks)
  if (!note) return null
  return (
    <Callout tone={note.tone} title={note.title}>
      {plural(note.hashes.length, 'other torrent')} in {c.client_name}{' '}
      {note.hashes.map((h, i) => (
        <span key={h}>
          {i > 0 && ', '}
          <code title={h}>{shortHash(h)}</code>
        </span>
      ))}{' '}
      {note.text}
      {note.rulesLink && (
        <>
          {' '}
          <Link to="/rules">Rules → Global safety</Link>.
        </>
      )}
    </Callout>
  )
}

/** SPEC 5.6 X2/X5: the arr-grabbed torrents ("originals") whose files prove this cross-seed superseded. */
export function CrossSeedParents({ c }: { c: Pick<Candidate, 'cross_seed_parents'> }) {
  const ps = c.cross_seed_parents
  const blocking = ps.filter((p) => !p.superseded)
  return (
    <>
      <h3 className="section-title">Cross-seed of</h3>
      <p className="small">
        Sonarr/Radarr did not grab this torrent. Its files match {plural(ps.length, 'torrent')} they did grab;{' '}
        {blocking.length
          ? `it can become a candidate only when every one of them is superseded (${blocking.length} ${blocking.length === 1 ? 'is' : 'are'} not).`
          : ps.length === 1
            ? "it is superseded. This torrent follows its own tracker's rule; its grace started when that torrent was superseded."
            : "all of them are superseded. This torrent follows its own tracker's rule; its grace started when the last of them was superseded."}
      </p>
      <ul className="parent-list">
        {ps.map((p) => (
          <li key={`${p.client_id}-${p.hash}`}>
            <span className="name">{p.name}</span>
            <span className="small muted"> · {p.client_name}</span>{' '}
            <Badge tone={p.superseded ? 'accent' : 'warn'}>{p.superseded ? 'Superseded' : 'Not superseded'}</Badge>
            {!p.present && (
              <>
                {' '}
                <Badge tone="muted" title="No longer in the download client; ArrJanitor remembers it from earlier scans.">
                  Removed
                </Badge>
              </>
            )}
          </li>
        ))}
      </ul>
    </>
  )
}

/** SPEC 5.6 X9/X10: the torrents in `data_group` are removed together with this one, so the data is deleted once. */
export function DataGroup({ c }: { c: Pick<Candidate, 'name' | 'client_name' | 'status' | 'eligible_at' | 'reasons' | 'data_group'> }) {
  const members = c.data_group
  if (!members.length) return null
  const own = c.reasons.find((r) => r.code === 'group_waiting' || r.code === 'group_incomplete')
  const gate = groupGate(members)
  return (
    <>
      <h3 className="section-title">Removed together</h3>
      <p className="small">
        These torrents share the same data, so they are removed together in one run and the data is deleted once.{' '}
        {own?.code === 'group_waiting'
          ? waitSentence(members)
          : own?.code === 'group_incomplete'
            ? 'Not every member could run this time (for example one still needs approval), so none of them ran.'
            : c.status === 'waiting'
              ? 'They go together once each of them meets its own rule.'
              : ''}
      </p>
      <div className="table-wrap">
        <table className="table cards">
          <thead>
            <tr>
              <th scope="col">Torrent</th>
              <th scope="col">Status</th>
              <th scope="col">Eligible</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td className="primary-cell name">
                {c.name} <span className="small muted">(this torrent)</span>
                <span className="secondary">{c.client_name}</span>
              </td>
              <td data-label="Status">
                <Badge tone={STATUS_TONE[c.status]}>{STATUS_LABEL[c.status]}</Badge>
              </td>
              <td data-label="Eligible" className="small">{memberWhen(c)}</td>
            </tr>
            {members.map((m) => (
              <tr key={`${m.client_id}-${m.hash}`}>
                <td className="primary-cell name">
                  {m.candidate_id !== null ? <Link to={`/candidates?status=all&id=${m.candidate_id}`}>{m.name}</Link> : m.name}
                  {m.waits_for && <span className="small text-warn"> ({gate && gate.hash === m.hash ? 'the group waits for this one' : 'the group waits for it'})</span>}
                  <span className="secondary">
                    {m.client_name}
                    {!m.present && ' · no longer in the client'}
                  </span>
                </td>
                <td data-label="Status">{m.status ? <Badge tone={STATUS_TONE[m.status]}>{STATUS_LABEL[m.status]}</Badge> : <span className="small muted">Not a candidate</span>}</td>
                <td data-label="Eligible" className="small">{memberWhen(m)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

/** SPEC 6.4b: a disabled or recently removed client may hold the same files, so the data is kept. */
export function UnreadClients({ c }: { c: Pick<Candidate, 'decision' | 'reasons' | 'shares_data_with_unread_clients'> }) {
  const note = unreadNote(c)
  if (!note) return null
  return (
    <Callout tone="warn" title={note.title}>
      <ul className="parent-list mt">
        {note.lines.map((l) => (
          <li key={l}>{l}</li>
        ))}
      </ul>
      {note.text}
      {note.hint && <div className="small muted mt">{note.hint}</div>}
    </Callout>
  )
}
