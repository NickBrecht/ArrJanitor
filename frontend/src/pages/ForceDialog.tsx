// SPEC 6.8: remove named torrents ahead of time. Everything shown comes from the server's preview, and only its token
// confirms it. When the fresh scan finds something worse, the server refuses and the owner is asked again.
import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Force, ForceItem, ForceItemIn, ForcePreview } from '../api/types'
import { Modal } from '../components/Modal'
import { Badge, Callout, ErrorState, Loading, Spinner } from '../components/ui'
import { unmetText, whatIsKept, withoutBlocked, worseThan } from '../lib/advance'
import { seedersText } from '../lib/evidence'
import { formatBytes, formatDate, plural } from '../lib/format'
import { resultLabel, resultTone } from '../lib/labels'
import { useLatest } from '../lib/useApi'

type Target = { id: number; name: string }
const POLL_MS = 1500

export function ForceDialog({ targets, onClose, onDone }: { targets: Target[]; onClose: () => void; onDone: () => void }) {
  // The server refuses a torrent that is named twice.
  const [items, setItems] = useState<ForceItemIn[]>(() => [...new Set(targets.map((t) => t.id))].map((id) => ({ id, whole_group: false })))
  const [pv, setPv] = useState<ForcePreview | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  /** set when the server came back with a worse situation than the owner confirmed */
  const [worse, setWorse] = useState<{ message: string; lines: string[] } | null>(null)
  const [expired, setExpired] = useState(false)
  const [ack, setAck] = useState(false)
  const [sending, setSending] = useState(false)
  const [force, setForce] = useState<Force | null>(null)
  const doneRef = useLatest(onDone)
  const confirmed = useRef<ForcePreview | null>(null)

  const show = (p: ForcePreview) => {
    setPv(p)
    setAck(false)
    setExpired(false)
  }
  const load = (next: ForceItemIn[]) => {
    setItems(next)
    setPv(null)
    setError(null)
    setWorse(null)
    setForce(null)
    setExpired(false)
    setAck(false)
    api.candidates.forcePreview(next).then(show, (e: ApiError) => setError(e))
  }
  const first = useRef(false)
  const loadRef = useLatest(load)
  useEffect(() => {
    if (first.current) return
    first.current = true
    loadRef.current(items)
  }, [items, loadRef])

  const expiresAt = pv?.token ? pv.expires_at : null
  useEffect(() => {
    if (!expiresAt) return
    const t = window.setTimeout(() => setExpired(true), Math.max(0, new Date(expiresAt).getTime() - Date.now()))
    return () => window.clearTimeout(t)
  }, [expiresAt])

  const refuse = (message: string, next: ForcePreview | null) => {
    setForce(null)
    const text = message.replace(/^Nothing was removed\. /, '')
    setWorse({ message: text.charAt(0).toUpperCase() + text.slice(1), lines: next && confirmed.current ? worseThan(confirmed.current, next) : [] })
    if (next) show(next)
    else setExpired(true)
  }
  const refuseRef = useLatest(refuse)

  const confirm = async () => {
    if (!pv?.token || !ack || expired) return
    confirmed.current = pv
    setSending(true)
    setWorse(null)
    try {
      setForce(await api.candidates.force(pv.token))
    } catch (e) {
      const ae = e as ApiError
      const next = (ae.details as { preview?: ForcePreview } | null)?.preview ?? null
      // Never sent again by itself: the owner decides on what is shown now.
      if (ae.status === 409) refuse(ae.message, next)
      else setError(ae)
    } finally {
      setSending(false)
    }
  }

  const running = force !== null && (force.status === 'queued' || force.status === 'running')
  useEffect(() => {
    if (!force || !running) return
    const t = window.setTimeout(() => {
      api.candidates.forceStatus(force.id).then(
        (f) => {
          if (f.status === 'refused') refuseRef.current(f.message, f.preview ?? null)
          else setForce(f)
          if (f.status === 'done' || f.status === 'failed') doneRef.current()
        },
        () => setForce({ ...force }), // a missed answer: ask again
      )
    }, POLL_MS)
    return () => window.clearTimeout(t)
  }, [force, running, doneRef, refuseRef])

  const n = pv?.items.length ?? targets.length
  const blocked = pv?.items.filter((x) => x.blockers.length > 0) ?? []
  const free = pv ? withoutBlocked(items, pv) : []
  const tooMany = pv !== null && pv.items.length > pv.max_items
  const finished = force !== null && !running
  const again = (
    <p className="m0 mt">
      <button type="button" className="btn sm" onClick={() => load(items)}>
        Check again
      </button>
    </p>
  )
  return (
    <Modal
      title={finished ? 'Removal finished' : running ? 'Removing…' : `Remove ${n === 1 ? 'this torrent' : `${n} torrents`} now?`}
      onClose={onClose}
      onSubmit={() => void confirm()}
      busy={sending}
      wide
      footer={
        force ? (
          <button type="button" className="btn" onClick={onClose}>
            {running ? 'Close, it goes on' : 'Close'}
          </button>
        ) : (
          <>
            <button type="button" className="btn" onClick={onClose} disabled={sending}>
              Cancel
            </button>
            {pv?.token && !expired && (
              <button type="submit" className="btn danger" disabled={!ack || sending}>
                {sending && <Spinner small />} Remove {n} now
              </button>
            )}
          </>
        )
      }
    >
      {force ? (
        <ForceProgress f={force} running={running} />
      ) : error ? (
        <ErrorState error={error} title="Could not check this" onRetry={() => load(items)} />
      ) : !pv ? (
        <Loading label="Checking what would be skipped…" />
      ) : tooMany ? (
        <Callout tone="warn" title={`At most ${pv.max_items} at once.`}>
          These are {pv.items.length}{pv.items.length > items.length && ', with the torrents that share files'}. Select fewer, so that you can check each one.
        </Callout>
      ) : (
        <div className="stack force">
          {worse && (
            <Callout tone="danger" title="Nothing was removed.">
              {worse.message}
              {worse.lines.length > 0 && (
                <>
                  <p className="m0 mt">Worse than what you confirmed:</p>
                  <ul>
                    {worse.lines.map((l) => (
                      <li key={l}>{l}</li>
                    ))}
                  </ul>
                </>
              )}
              {expired && again}
              {pv.token && !expired && <p className="m0 mt">The list below is the situation now. Check it and confirm again, or cancel.</p>}
            </Callout>
          )}
          {expired && !worse && (
            <Callout tone="warn" title="These numbers are too old.">
              A check is valid for 10 minutes and for one confirmation.
              {again}
            </Callout>
          )}
          {pv.refused && (
            <Callout tone="danger" title="This cannot be done.">
              {pv.refused}
              {blocked.length > 0 && free.length > 0 && (
                <p className="m0 mt">
                  <button type="button" className="btn sm" onClick={() => load(free)}>
                    Go on without {blocked.length === 1 ? 'it' : `these ${blocked.length}`}
                  </button>
                </p>
              )}
            </Callout>
          )}
          {!pv.refused && !expired && <p className="m0">This skips the rules listed below. {pv.evaluated_at && <span className="muted">Numbers from the scan of {formatDate(pv.evaluated_at)}; everything is checked again before the removal.</span>}</p>}
          <ul className="force-items">
            {pv.items.map((x) => (
              <Item key={x.candidate_id} x={x} onWhole={() => load(items.map((i) => (i.id === x.candidate_id ? { ...i, whole_group: true } : i)))} />
            ))}
          </ul>
          {pv.token && (
            <>
              <dl className="approve-totals">
                <div>
                  <dt>Remove the torrent only, files stay</dt>
                  <dd>
                    {pv.torrent_only.count} <span className="muted">({formatBytes(pv.torrent_only.bytes)})</span>
                  </dd>
                </div>
                <div className={pv.with_data.count ? 'text-danger' : undefined}>
                  <dt>Remove the torrent and delete its files</dt>
                  <dd>
                    {pv.with_data.count} <span className="muted">({pv.with_data.count > 0 && 'up to '}{formatBytes(pv.with_data.bytes)})</span>
                  </dd>
                </div>
              </dl>
              {pv.with_data.count > 0 && !expired && (
                <div>
                  <button type="button" className="btn sm" onClick={() => load(items.map((i) => ({ ...i, delete_data: false })))}>
                    Keep all files instead
                  </button>
                </div>
              )}
              {pv.warnings.map((w) => (
                <Callout key={w} tone="warn">
                  {w}
                </Callout>
              ))}
              {!expired && (
                <label className="check-field force-ack">
                  <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                  <span>
                    I checked the list. Remove {n === 1 ? 'this torrent' : `these ${n} torrents`} now
                    {pv.with_data.count > 0 && ` and delete up to ${formatBytes(pv.with_data.bytes)} of files`}. This cannot be undone.
                  </span>
                </label>
              )}
            </>
          )}
        </div>
      )}
    </Modal>
  )
}

function Item({ x, onWhole }: { x: ForceItem; onWhole: () => void }) {
  return (
    <li>
      <div className="name">{x.name}</div>
      <div className="small muted">
        {x.tracker_host ?? 'no tracker'}
        {x.rule_name && ` · rule ${x.rule_name}`} · {x.client_name} · {formatBytes(x.size_bytes)}
      </div>
      {!x.requested && <div className="small text-warn">Uses the same files as a torrent you selected, so it is removed, too.</div>}
      {x.blockers.length > 0 && (
        <div className="callout tone-danger">
          <div>
            <strong>Cannot be removed now.</strong>
            <ul>
              {x.blockers.map((b) => (
                <li key={b.code}>{b.message}</li>
              ))}
            </ul>
          </div>
        </div>
      )}
      {x.blockers.length > 0 ? null : x.overrides.length > 0 ? (
        <>
          <div className="small">Skipped:</div>
          <ul className="skipped-rules">
            {x.overrides.map((o) => (
              <li key={o.code}>{unmetText(o)}</li>
            ))}
          </ul>
        </>
      ) : (
        <div className="small muted">No rule is skipped: it is ready anyway.</div>
      )}
      {x.hit_and_run && x.blockers.length === 0 && (
        <div className="hit-run">
          <strong>Hit and run:</strong> the seeding rule for {x.tracker_host ?? 'its tracker'} is not met, so the tracker may count this against you.
        </div>
      )}
      {x.rare && (
        <div className="hit-run">
          <strong>Rare:</strong> {seedersText(x.seeders)}. Others lose one of the few copies.
        </div>
      )}
      {x.unaccounted_files > 0 && (
        <div className="hit-run">
          <strong>{plural(x.unaccounted_files, 'video file')} never imported.</strong> {x.delete_data ? `${x.unaccounted_files === 1 ? 'It would be deleted and' : 'They would be deleted and'} may be your only copy.` : 'The files stay on disk.'}
        </div>
      )}
      {x.blockers.length === 0 && (
        <div className="row">
          <Badge tone={x.delete_data ? 'danger' : 'muted'}>{whatIsKept(x)}</Badge>
          <span className="small muted">{x.data_message}</span>
        </div>
      )}
      {x.not_included.length > 0 && (
        <div className="small group-choice">
          {plural(x.not_included.length, 'other torrent')} {x.not_included.length === 1 ? 'uses' : 'use'} the same files and {x.not_included.length === 1 ? 'stays' : 'stay'}, so the files stay, too: {x.not_included.map((m) => `${m.name} (${m.client_name})`).join(', ')}{' '}
          <button type="button" className="btn sm" onClick={onWhole}>
            Remove all {x.not_included.length + 1} together
          </button>
        </div>
      )}
    </li>
  )
}

function ForceProgress({ f, running }: { f: Force; running: boolean }) {
  if (running)
    return (
      <div className="stack" role="status" aria-live="polite">
        <p className="m0">{f.status === 'queued' ? 'Waits for the current run to finish.' : 'Everything is checked once more, then the torrents are removed. This can take a minute.'}</p>
        <div className="progress" aria-hidden="true" />
      </div>
    )
  const failed = f.status === 'failed' || f.results.some((r) => r.result === 'failed' || r.result === 'aborted')
  return (
    <div className="stack">
      <Callout tone={f.status === 'failed' ? 'danger' : failed ? 'warn' : 'ok'} title={f.status === 'failed' ? 'Nothing was removed.' : undefined}>
        {f.message}
      </Callout>
      {f.results.length > 0 && (
        <ul className="force-items">
          {f.results.map((r) => (
            <li key={r.candidate_id}>
              <div className="name">{r.name}</div>
              <div className="row">
                <Badge tone={resultTone(r.result)}>{resultLabel(r.result)}</Badge>
                <span className="small muted">{r.error ?? (r.bytes_freed ? `${formatBytes(r.bytes_freed)} freed` : 'files stayed')}</span>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
