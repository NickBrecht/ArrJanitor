// Parts of the UI that exist only for unregistered torrents (SPEC 5.7).
import { useState } from 'react'
import { api } from '../api/endpoints'
import type { Candidate, Settings, TrackerHealth, Torrent, UnregisteredAuto, Pair } from '../api/types'
import { CannotCheckBadge, CannotCheckNote } from '../components/CannotCheck'
import { CheckField, NumberField, SelectField } from '../components/fields'
import { Badge, Callout, Empty, Panel, QueryView, Spinner } from '../components/ui'
import { useFeedback } from '../lib/ctx'
import { AUTO_HELP, AUTO_LABEL } from '../lib/evidence'
import { formatCount, formatDate, formatRelative, plural } from '../lib/format'
import { Link } from '../lib/router'
import { CLASS_LABEL, CLEAN_UNREGISTERED_HELP, CLEAN_UNREGISTERED_LABEL, filesPlan, HOLD_LABEL, HOLD_RELEASED, NO_SEEDING_RULES, persistence, releaseHelp, trackerHoldText, TRACKERS_HELP, trackerState, unaccountedText } from '../lib/unregistered'
import { useApi } from '../lib/useApi'

type Cand = Pick<Candidate, 'unregistered' | 'delete_data' | 'reasons'>

const MAX_NOTES = 3

/** One note per tracker whose reported torrents wait (U5, U5b), with a release button where the hold can be released. */
export function TrackerHolds({ trackers, onChanged }: { trackers: TrackerHealth[]; onChanged: () => void }) {
  const { confirm, toast } = useFeedback()
  const [busy, setBusy] = useState<string | null>(null)
  const release = async (h: TrackerHealth) => {
    const ok = await confirm({
      title: `Release the hold on ${h.tracker_host}?`,
      body: (
        <>
          <p>Do this only if you know that {h.tracker_host} really deleted {h.held === 1 ? 'this torrent' : 'these torrents'}, for example because you saw it on its website.</p>
          <p>{releaseHelp(h.held)} Torrents that are reported later are held again.</p>
        </>
      ),
      confirmLabel: 'Release hold',
    })
    if (!ok) return
    setBusy(h.tracker_host)
    try {
      const r = await api.unregistered.releaseHold(h.tracker_host)
      toast(`Hold released for ${plural(r.released, 'torrent')}. It counts from the next scan.`)
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(null)
      onChanged()
    }
  }
  const note = (h: TrackerHealth) => (
    <Callout key={h.tracker_host} tone={h.released ? 'info' : 'warn'} title={`${HOLD_LABEL[h.hold!] ?? 'On hold'}: ${h.tracker_host}.`}>
      {(h.released ? [HOLD_RELEASED] : trackerHoldText(h)).map((t) => (
        <p key={t}>{t}</p>
      ))}
      {h.can_release && !h.released && (
        <>
          <p>{releaseHelp(h.held)}</p>
          <button type="button" className="btn sm" disabled={busy !== null} onClick={() => void release(h)}>
            {busy === h.tracker_host && <Spinner small />} Release hold
          </button>
        </>
      )}
    </Callout>
  )
  const holds = trackers.filter((h) => h.hold !== null && h.held > 0)
  // A few notes are readable; a long row of them would push the torrents off the page.
  const shown = holds.length > MAX_NOTES ? holds.slice(0, MAX_NOTES - 1) : holds
  const rest = holds.slice(shown.length)
  return (
    <>
      {shown.map(note)}
      {rest.length > 0 && (
        <details className="more-holds">
          <summary>
            {rest.length} more trackers on hold: {rest.slice(0, 3).map((h) => h.tracker_host).join(', ')}
            {rest.length > 3 && ' …'}
          </summary>
          {rest.map(note)}
        </details>
      )}
    </>
  )
}

/** Every tracker in the last scan: how many torrents work, fail or are reported as deleted (U5b). */
export function TrackerTable({ trackers, blind }: { trackers: TrackerHealth[]; blind?: Map<string, Pair> }) {
  return (
    <>
    {trackers.map((h) => blind?.get(h.tracker_host)).filter((p) => p !== undefined).map((p) => <CannotCheckNote key={p.tracker_host} p={p} named />)}
    <Panel title="Trackers in the last scan" bodyless>
      <p className="small muted panel-text">{TRACKERS_HELP}</p>
      {trackers.length === 0 ? (
        <Empty icon="info" title="No tracker checked yet">
          The next scan fills this list.
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="table cards">
            <thead>
              <tr>
                <th scope="col">Tracker</th>
                <th scope="col">State</th>
                <th scope="col" className="num">Work</th>
                <th scope="col" className="num">Problems</th>
                <th scope="col" className="num">Reported deleted</th>
                <th scope="col" className="num">No answer</th>
                <th scope="col" className="num">On hold</th>
              </tr>
            </thead>
            <tbody>
              {trackers.map((h) => {
                const st = trackerState(h)
                const no = blind?.get(h.tracker_host)
                return (
                  <tr key={h.tracker_host}>
                    <td className="primary-cell name">
                      {h.tracker_host}
                      <span className="secondary">{plural(h.torrents, 'torrent')}</span>
                    </td>
                    <td data-label="State">
                      <Badge tone={st.tone}>{st.label}</Badge>
                      {no && (
                        <>
                          {' '}
                          <CannotCheckBadge />
                        </>
                      )}
                    </td>
                    <td data-label="Work" className="num">{formatCount(h.working)}</td>
                    <td data-label="Problems" className={`num${h.problems && h.healthy === false ? ' text-danger' : ''}`}>{formatCount(h.problems)}</td>
                    <td data-label="Reported deleted" className="num">{formatCount(h.unregistered)}</td>
                    <td data-label="No answer" className="num">{formatCount(h.silent)}</td>
                    <td data-label="On hold" className={`num${h.held ? ' text-warn' : ''}`}>
                      {formatCount(h.held)}
                      {h.until && !h.released && <div className="small muted">until {formatDate(h.until)}</div>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
    </>
  )
}

/** SPEC 5.8: approving may delete the only copy of these videos. */
export function NeverImported({ c }: { c: Pick<Candidate, 'unaccounted_files' | 'reasons' | 'delete_data' | 'status'> }) {
  const text = unaccountedText(c)
  if (!text || c.status === 'done' || c.status === 'gone') return null
  return (
    <Callout tone="danger" title={text}>
      {c.unaccounted_files === 1 ? 'It' : 'They'} may be your only copy. {c.delete_data ? `Approving deletes ${c.unaccounted_files === 1 ? 'it' : 'them'} with everything else in the torrent.` : 'The files stay on disk with the action planned now.'} Look at the files in your download client before you decide.
    </Callout>
  )
}

/** Candidate detail: what the tracker says, how long, and what happens to the files. */
export function UnregisteredDetail({ c, now, torrent }: { c: Cand; now: number; torrent?: Pick<Torrent, 'tracker_status' | 'tracker_count'> }) {
  const u = c.unregistered
  if (!u) return null
  const p = persistence(u, now)
  const files = filesPlan(c)
  const trackers = torrent?.tracker_status ?? []
  const paused = c.reasons.some((r) => r.code === 'unregistered_tracker_unhealthy')
  return (
    <>
      <h3 className="section-title">What the tracker says</h3>
      <blockquote className="tracker-says">
        “{u.message}”<footer>{u.tracker_host ?? 'one of its trackers (the client does not say which)'}</footer>
      </blockquote>
      <div className="req-grid">
        <div className="req">
          <div className="label">Reported since</div>
          <div className="value">{formatRelative(u.since, now)}</div>
          <div className="vs">{formatDate(u.since)}</div>
        </div>
        <div className="req">
          <div className="label">Seen in</div>
          <div className="value">{plural(u.scans, 'scan')}</div>
          <div className="vs">
            {paused ? <span className="text-warn">paused</span> : <>needs {u.required_scans} · {p.scansLeft ? <span className="text-warn">{p.scansLeft} to go</span> : <span className="text-ok">met</span>}</>}
          </div>
        </div>
        <div className="req">
          <div className="label">To rule out an outage</div>
          <div className="value">{paused ? 'Starts again' : p.hoursLeft ? formatRelative(u.confirmed_from, now) : 'Over'}</div>
          <div className="vs">{paused ? 'when the tracker works again' : p.hoursLeft ? `until ${formatDate(u.confirmed_from)}` : <span className="text-ok">met</span>}</div>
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
      <QueryView q={q}>{(s) => <UnregisteredForm key={`${s.unregistered_auto}|${s.clean_unregistered}|${s.unregistered_min_scans}|${s.unregistered_min_hours}`} s={s} onSaved={q.reload} />}</QueryView>
    </Panel>
  )
}

export function UnregisteredForm({ s, onSaved }: { s: Pick<Settings, 'clean_unregistered' | 'unregistered_min_scans' | 'unregistered_min_hours' | 'unregistered_auto'>; onSaved: () => void }) {
  const { toast } = useFeedback()
  const [on, setOn] = useState(s.clean_unregistered)
  const [scans, setScans] = useState<number | null>(s.unregistered_min_scans)
  const [hours, setHours] = useState<number | null>(s.unregistered_min_hours)
  const [auto, setAuto] = useState<UnregisteredAuto>(s.unregistered_auto)
  const [errors, setErrors] = useState<{ scans?: string; hours?: string }>({})
  const [busy, setBusy] = useState(false)
  const dirty = auto !== s.unregistered_auto || on !== s.clean_unregistered || scans !== s.unregistered_min_scans || hours !== s.unregistered_min_hours
  const whole = (v: number | null, lo: number, hi: number) => (v === null || !Number.isInteger(v) || v < lo || v > hi ? `A whole number from ${lo} to ${hi}.` : undefined)
  const save = async () => {
    const e = { scans: whole(scans, 2, 100), hours: whole(hours, 1, 720) }
    setErrors(e)
    if (e.scans || e.hours) return
    setBusy(true)
    try {
      await api.settings.update({ clean_unregistered: on, unregistered_min_scans: scans, unregistered_min_hours: hours, unregistered_auto: auto })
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
            Trackers sometimes give a wrong answer for a while. A torrent counts only when both numbers are reached. {s.clean_unregistered && <Link to="/candidates?view=trackers">See what your trackers say</Link>}
          </p>
        </>
      )}
      {on && (
        <>
          <SelectField label="Remove by itself" value={auto} onValue={setAuto} options={[{ value: 'off', label: AUTO_LABEL.off }, { value: 'show_only', label: AUTO_LABEL.show_only }]} help={AUTO_HELP[auto]} />
          {auto === 'show_only' && (
            <p className="small muted m0">
              It needs <Link to="/settings?tab=prowlarr">Prowlarr</Link> and a confirmed site for the tracker. {s.unregistered_auto === 'show_only' && <Link to="/automatic">Open the list</Link>}
            </p>
          )}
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
