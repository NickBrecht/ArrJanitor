import { useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, CandidateVerb, MediaServer, Mode, Rule } from '../api/types'
import { useFeedback } from '../lib/ctx'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { Badge, Breakable, Callout, CrossSeedBadge, ErrorState, Loading, PlexHelpLinks, Spinner } from '../components/ui'
import { formatBytes, formatDate, formatHours, formatRatio, formatRelative, formatSeconds, plural, shortHash } from '../lib/format'
import { ACTION_LABEL, ACTION_TONE, MEDIA_STATUS_LABEL, MEDIA_STATUS_TONE, REASON_LABEL, statusHelp, STATUS_LABEL, STATUS_TONE, VERB_LABEL, INDEXING_MULTI_CLIENT_NOTE, MAY_NOT_FREE_HELP, allowedVerbs, humanizeMessage, mediaServerHeadline, reasonTone } from '../lib/labels'
import { pendingRevocation, revocationText } from '../lib/approvalScope'
import { Link } from '../lib/router'
import { useApi } from '../lib/useApi'
import { runVerb } from './candidateActions'
import { eligibility } from '../lib/eligibility'
import { groupGate, memberWhen, waitSentence } from '../lib/dataGroup'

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

  const act = async (verb: CandidateVerb) => {
    if (!c) return
    setBusy(verb)
    const runId = await runVerb(verb, [c], fb)
    setBusy(null)
    if (runId === undefined) return
    q.reload()
    onChanged(runId)
  }

  const verbs = c ? allowedVerbs(c.status, mode) : []
  return (
    <Modal
      title={c ? <Breakable text={c.name} /> : 'Candidate'}
      onClose={onClose}
      wide
      busy={busy !== null}
      footer={
        c && (
          <>
            <div className="left">
              {mode !== 'manual' && c.status === 'eligible' && <span className="small muted">Approval is only available in manual approval mode.</span>}
            </div>
            {verbs.map((v) => (
              <button key={v} type="button" className={`btn${v === 'approve' ? ' danger' : ''}`} disabled={busy !== null} onClick={() => void act(v)}>
                {busy === v ? <Spinner small /> : <Icon name={v === 'approve' ? 'check' : v === 'skip' ? 'skip' : v === 'exclude' ? 'ban' : 'undo'} size={16} />} {VERB_LABEL[v]}
              </button>
            ))}
            <button type="button" className="btn" onClick={onClose}>
              Close
            </button>
          </>
        )
      }
    >
      {!c ? q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : <Loading /> : <Body c={c} mode={mode} extra={extra.data} extraLoading={extra.loading} />}
    </Modal>
  )
}

function Body({ c, mode, extra, extraLoading }: { c: Candidate; mode: Mode; extra: Extra | undefined; extraLoading: boolean }) {
  const [copied, setCopied] = useState(false)
  const revocation = pendingRevocation(c)
  const replaced = c.media.filter((m) => m.status === 'replaced').length
  const copy = () => {
    void navigator.clipboard?.writeText(c.hash).then(() => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    })
  }
  return (
    <div className="stack" style={{ gap: 4 }}>
      <div className="row">
        <Badge tone={STATUS_TONE[c.status]}>{STATUS_LABEL[c.status]}</Badge>
        {c.is_cross_seed && <CrossSeedBadge />}
        <span className="small muted">{statusHelp(c.status, mode)}</span>
      </div>
      {revocation && (
        <Callout tone="warn">
          <strong>{revocationText(revocation)}</strong> An approval covers only the action shown when you approved it. Nothing runs until you approve again
          {' '}(revoked {formatRelative(revocation.at)}).
        </Callout>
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
        <dt>Size</dt>
        <dd>
          {formatBytes(c.size_bytes)}
          {c.reclaimable_bytes !== c.size_bytes && <span className="muted"> · {formatBytes(c.reclaimable_bytes)} would be freed</span>}
          {c.reclaimable_uncertain && (
            <>
              {' '}
              <Badge tone="warn" title={MAY_NOT_FREE_HELP}>May not free space</Badge>
            </>
          )}
        </dd>
        <dt>Planned action</dt>
        <dd>
          {c.planned_action ? <Badge tone={ACTION_TONE[c.planned_action]}>{ACTION_LABEL[c.planned_action]}</Badge> : <span className="muted">None (kept)</span>}
          {c.planned_action === 'tag' && c.action_tag && <code> {c.action_tag}</code>}
          {c.delete_data && <span className="text-danger small"> · deletes data from disk</span>}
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

      <h3 className="section-title">{c.status === 'not_superseded' ? 'Sonarr/Radarr history' : 'Why it is superseded'}</h3>
      <p className="small">
        Superseded <strong title={formatDate(c.superseded_at)}>{formatRelative(c.superseded_at)}</strong> ({formatDate(c.superseded_at)}): {replaced} of {plural(c.media.length, 'library item')} now use a file from a later import.
      </p>
      <div className="table-wrap">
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
      </div>

      <MediaServerSection c={c} servers={extra?.servers ?? null} />

      <h3 className="section-title">
        Safety checks
        {c.rule_name && (
          <>
            {' '}
            · rule <Link to="/rules">{c.rule_name}</Link>
          </>
        )}
      </h3>
      {extraLoading && !extra ? <Loading label="Loading rule…" /> : <Requirements c={c} extra={extra} />}
      <ul className="reason-list mt">
        {c.reasons.map((r, i) => (
          <li key={i}>
            <Badge tone={reasonTone(r.code)}>{REASON_LABEL[r.code] ?? r.code}</Badge>
            <span className="small">{humanizeMessage(r.message)}</span>
          </li>
        ))}
      </ul>
      {(c.shares_data_with.length > 0 || c.shares_data_with_other_clients.length > 0) && (
        <Callout tone="warn" title="Cross-seed.">
          Shares data with{' '}
          {[
            c.shares_data_with.length ? `${plural(c.shares_data_with.length, 'torrent')} in ${c.client_name} (${c.shares_data_with.map(shortHash).join(', ')})` : '',
            ...c.shares_data_with_other_clients.map((s) => `${shortHash(s.hash)} in ${s.client_name}`),
          ]
            .filter(Boolean)
            .join('; ')}
          {c.delete_data ? '. They are removed together in one run, so the data is deleted once.' : '. The data is kept or the torrent is skipped, per the cross-seed policy.'}
        </Callout>
      )}
      {c.possible_linked_copies.length > 0 && <LinkedCopies c={c} />}
      <DataGroup c={c} />
    </div>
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
  const sinceH = (now - new Date(c.superseded_at).getTime()) / 3_600_000
  const mark = (ok: boolean | null) => (ok === null ? <span className="text-muted">unknown</span> : ok ? <span className="text-ok">met</span> : <span className="text-warn">not met</span>)
  const seedOk = rule?.min_seed_time_hours == null ? null : seedH === null ? false : seedH >= rule.min_seed_time_hours
  const ratioOk = rule?.min_ratio == null ? null : c.ratio == null ? false : c.ratio >= rule.min_ratio
  const elig = eligibility({ decision: c.decision, eligibleAt: c.eligible_at, supersededAt: c.superseded_at, rule: rule ?? null, seedH, ratio: c.ratio, now, groupWaiting: c.reasons.some((r) => r.code === 'group_waiting') })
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
          <div className="label">Grace since superseded</div>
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

/** SPEC 6.4: same files in another folder of the same client; link type (symlink/hardlink/copy) is not visible. */
function LinkedCopies({ c }: { c: Candidate }) {
  const n = c.possible_linked_copies.length
  const list = (
    <>
      {plural(n, 'other torrent')} in {c.client_name}{' '}
      {c.possible_linked_copies.map((h, i) => (
        <span key={h}>
          {i > 0 && ', '}
          <code title={h}>{shortHash(h)}</code>
        </span>
      ))}
    </>
  )
  const kept = c.reasons.some((r) => r.code === 'possible_linked_copy')
  if (c.delete_data)
    return (
      <Callout tone="warn" title="May not free space.">
        {list} {n === 1 ? 'has' : 'have'} the same files in another folder. You declared that your cross-seeds use hardlinks or copies, so the data is deleted; if{' '}
        {n === 1 ? 'it is a hardlink' : 'they are hardlinks'}, the space is freed only when {n === 1 ? 'that torrent is' : 'those torrents are'} removed too.
      </Callout>
    )
  return (
    <Callout tone="info" title="Possible linked copy.">
      {list} {n === 1 ? 'has' : 'have'} the same files in another folder.{' '}
      {kept
        ? 'It may be a symlinked cross-seed, so the data is kept and only this torrent is removed (or it is skipped, per the cross-seed policy). '
        : 'This action does not delete data. '}
      If your cross-seed tool uses hardlinks or copies, change this in <Link to="/rules">Rules → Global safety</Link>.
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

interface Member {
  hash: string
  client_id: number
  client_name: string
}

/** Torrents that share this torrent's data (same files by path, in another client, or a possible linked copy). */
function groupMembers(c: Candidate): Member[] {
  const all: Member[] = [
    ...c.shares_data_with.map((hash) => ({ hash, client_id: c.client_id, client_name: c.client_name })),
    ...c.shares_data_with_other_clients,
    ...c.possible_linked_copies.map((hash) => ({ hash, client_id: c.client_id, client_name: c.client_name })),
  ]
  const seen = new Set<string>()
  return all.filter((m) => !seen.has(`${m.client_id}:${m.hash}`) && !!seen.add(`${m.client_id}:${m.hash}`)).slice(0, 10)
}

/** SPEC 5.6 X9/X10: members of one data group are removed together in one run, so the data is deleted once. */
function DataGroup({ c }: { c: Candidate }) {
  const members = groupMembers(c)
  const q = useApi(
    () =>
      Promise.all(
        members.map((m) =>
          api.candidates.list({ q: m.hash, client_id: m.client_id, page_size: 5 }).then((p) => ({ m, cand: p.items.find((x) => x.hash === m.hash) ?? null })),
        ),
      ),
    [c.id, c.updated_at],
    { enabled: members.length > 0 },
  )
  const own = c.reasons.find((r) => r.code === 'group_waiting' || r.code === 'group_incomplete')
  const rows = q.data ?? []
  const waitingOnMe = rows.filter((r) => r.cand?.reasons.some((x) => x.code === 'group_waiting'))
  if (!own && waitingOnMe.length === 0) return null
  const gate = groupGate(rows.map((r) => r.cand))
  return (
    <>
      <h3 className="section-title">Removed together</h3>
      <p className="small">
        These torrents share the same data, so they are removed together in one run and the data is deleted once.{' '}
        {own?.code === 'group_waiting'
          ? waitSentence(gate)
          : own?.code === 'group_incomplete'
              ? 'Not every member could run this time (for example one still needs approval), so none of them ran.'
              : `${plural(waitingOnMe.length, 'torrent')} with the same data ${waitingOnMe.length === 1 ? 'is' : 'are'} ready and ${waitingOnMe.length === 1 ? 'waits' : 'wait'} for this one.`}
      </p>
      {q.loading && !q.data ? (
        <Loading label="Loading the group…" />
      ) : (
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
              {rows.map(({ m, cand }) => (
                <tr key={`${m.client_id}-${m.hash}`}>
                  <td className="primary-cell name">
                    {cand ? cand.name : <code title={m.hash}>{shortHash(m.hash)}</code>}
                    {cand?.is_cross_seed && <CrossSeedBadge />}
                    {gate && cand && cand.id === gate.id && <span className="small text-warn"> (everyone waits for this one)</span>}
                    <span className="secondary">{m.client_name}</span>
                  </td>
                  <td data-label="Status">{cand ? <Badge tone={STATUS_TONE[cand.status]}>{STATUS_LABEL[cand.status]}</Badge> : <span className="small muted">Not a candidate</span>}</td>
                  <td data-label="Eligible" className="small">{cand ? memberWhen(cand) : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}
