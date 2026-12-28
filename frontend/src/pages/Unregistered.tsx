// Parts of the UI that exist only for unregistered torrents (SPEC 5.7).
import { useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, Settings, TrackerHold, Torrent } from '../api/types'
import { CheckField, NumberField } from '../components/fields'
import { Badge, Callout, Panel, QueryView, Spinner } from '../components/ui'
import { useFeedback } from '../lib/ctx'
import { formatCount, formatDate, formatRelative, plural } from '../lib/format'
import { Link } from '../lib/router'
import { CLASS_LABEL, CLEAN_UNREGISTERED_HELP, CLEAN_UNREGISTERED_LABEL, filesPlan, NO_SEEDING_RULES, persistence, trackerHoldText } from '../lib/unregistered'
import { useApi } from '../lib/useApi'

type Cand = Pick<Candidate, 'unregistered' | 'delete_data' | 'reasons'>

/** Trackers whose torrents wait because too many were reported as deleted at once (U5), each with a release button. */
export function TrackerHolds({ holds, onChanged }: { holds: TrackerHold[]; onChanged: () => void }) {
  const { confirm, toast } = useFeedback()
  const [busy, setBusy] = useState<string | null>(null)
  const release = async (h: TrackerHold) => {
    const ok = await confirm({
      title: `Release ${plural(h.held, 'torrent')} of ${h.tracker_host}?`,
      body: (
        <>
          <p>Do this only if you know that {h.tracker_host} really deleted {h.held === 1 ? 'this torrent' : 'these torrents'}, for example because you saw it on its website.</p>
          <p>Nothing is removed now. {h.held === 1 ? 'It still needs' : 'Each one still needs'} your approval. Torrents that turn up later are held again.</p>
        </>
      ),
      confirmLabel: `Release ${plural(h.held, 'torrent')}`,
    })
    if (!ok) return
    setBusy(h.tracker_host)
    try {
      const r = await api.unregistered.releaseHold(h.tracker_host)
      toast(`${plural(r.released, 'torrent')} released. The next scan checks ${r.released === 1 ? 'it' : 'them'} again.`)
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(null)
      onChanged()
    }
  }
  return (
    <>
      {holds.map((h) => (
        <Callout key={h.tracker_host} tone="warn" title={`On hold: ${h.tracker_host}.`}>
          <p>{trackerHoldText(h)}</p>
          <button type="button" className="btn sm" disabled={busy !== null} onClick={() => void release(h)}>
            {busy === h.tracker_host && <Spinner small />} Release {formatCount(h.held)}
          </button>
        </Callout>
      ))}
    </>
  )
}

/** Candidate detail: what the tracker says, how long, and what happens to the files. */
export function UnregisteredDetail({ c, now, torrent }: { c: Cand; now: number; torrent?: Pick<Torrent, 'tracker_status' | 'tracker_count'> }) {
  const u = c.unregistered
  if (!u) return null
  const p = persistence(u, now)
  const files = filesPlan(c)
  const trackers = torrent?.tracker_status ?? []
  return (
    <>
      <h3 className="section-title">What the tracker says</h3>
      <blockquote className="tracker-says">
        “{u.message}”<footer>{u.tracker_host ?? 'one of its trackers (the client does not say which)'}</footer>
      </blockquote>
      <div className="req-grid">
        <div className="req">
          <div className="label">First seen</div>
          <div className="value">{formatRelative(u.since, now)}</div>
          <div className="vs">{formatDate(u.since)}</div>
        </div>
        <div className="req">
          <div className="label">Seen in</div>
          <div className="value">{plural(u.scans, 'scan')}</div>
          <div className="vs">
            needs {u.required_scans} · {p.scansLeft ? <span className="text-warn">{p.scansLeft} to go</span> : <span className="text-ok">met</span>}
          </div>
        </div>
        <div className="req">
          <div className="label">Waiting time</div>
          <div className="value">{p.hoursLeft ? formatRelative(u.confirmed_from, now) : 'Over'}</div>
          <div className="vs">{p.hoursLeft ? `until ${formatDate(u.confirmed_from)}` : <span className="text-ok">met</span>}</div>
        </div>
        <div className="req">
          <div className="label">If you approve</div>
          <div className={`value${files.deleted ? ' text-danger' : ''}`}>{files.label}</div>
          <div className="vs">{files.why}</div>
        </div>
      </div>
      <p className="small muted mt">{NO_SEEDING_RULES}</p>
      {trackers.length > 1 && (
        <ul className="parent-list" aria-label="Trackers of this torrent">
          {trackers.map((t, i) => (
            <li key={i}>
              <span className="mono small">{t.host ?? 'unknown tracker'}</span> <Badge tone={t.tracker_class === 'unregistered' ? 'warn' : t.tracker_class === 'ok' ? 'ok' : 'muted'}>{CLASS_LABEL[t.tracker_class]}</Badge>
              {t.message && <span className="small muted"> “{t.message}”</span>}
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

export function UnregisteredSettings() {
  const q = useApi(() => api.settings.get(), [])
  return (
    <Panel title="Unregistered torrents">
      <QueryView q={q}>{(s) => <UnregisteredForm key={`${s.clean_unregistered}|${s.unregistered_min_scans}|${s.unregistered_min_hours}`} s={s} onSaved={q.reload} />}</QueryView>
    </Panel>
  )
}

export function UnregisteredForm({ s, onSaved }: { s: Pick<Settings, 'clean_unregistered' | 'unregistered_min_scans' | 'unregistered_min_hours'>; onSaved: () => void }) {
  const { toast } = useFeedback()
  const [on, setOn] = useState(s.clean_unregistered)
  const [scans, setScans] = useState<number | null>(s.unregistered_min_scans)
  const [hours, setHours] = useState<number | null>(s.unregistered_min_hours)
  const [errors, setErrors] = useState<{ scans?: string; hours?: string }>({})
  const [busy, setBusy] = useState(false)
  const dirty = on !== s.clean_unregistered || scans !== s.unregistered_min_scans || hours !== s.unregistered_min_hours
  const whole = (v: number | null, lo: number, hi: number) => (v === null || !Number.isInteger(v) || v < lo || v > hi ? `A whole number from ${lo} to ${hi}.` : undefined)
  const save = async () => {
    const e = { scans: whole(scans, 2, 100), hours: whole(hours, 1, 720) }
    setErrors(e)
    if (e.scans || e.hours) return
    setBusy(true)
    try {
      await api.settings.update({ clean_unregistered: on, unregistered_min_scans: scans, unregistered_min_hours: hours })
      toast(on && !s.clean_unregistered ? 'Saved. The next scan starts checking what the trackers say.' : 'Saved')
      onSaved()
    } catch (err) {
      toast((err as Error).message, 'danger')
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="form" noValidate onSubmit={(e) => { e.preventDefault(); void save() }}>
      <CheckField label={CLEAN_UNREGISTERED_LABEL} checked={on} onChange={setOn} help={`${CLEAN_UNREGISTERED_HELP} ${NO_SEEDING_RULES}`} />
      {on && (
        <>
          <div className="form-row">
            <NumberField label="Seen in at least this many scans" value={scans} onValue={setScans} error={errors.scans} min={2} max={100} step={1} />
            <NumberField label="And for at least this many hours" value={hours} onValue={setHours} error={errors.hours} min={1} max={720} step={1} />
          </div>
          <p className="small muted m0">
            Trackers sometimes give a wrong answer for a while. A torrent counts only when both numbers are reached. {s.clean_unregistered && <Link to="/candidates?view=messages">See what your trackers say</Link>}
          </p>
        </>
      )}
      <div>
        <button type="submit" className="btn primary" disabled={!dirty || busy}>
          {busy && <Spinner small />} Save
        </button>
      </div>
    </form>
  )
}
