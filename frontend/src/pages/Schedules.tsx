// SPEC 7.1: two schedules. The check looks at known torrents every few hours; the full scan reads everything once a day.
import { useState } from 'react'
import type { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Dashboard, Run, Settings } from '../api/types'
import { CheckField, NumberField, SelectField, TextField } from '../components/fields'
import { RunStatusBadge } from '../components/RunProgress'
import { Callout, Panel, Spinner } from '../components/ui'
import { dailyCheckOff } from '../lib/advance'
import { useApp, useFeedback } from '../lib/ctx'
import { formatDate, formatRelative } from '../lib/format'
import { runSummary } from '../lib/labels'
import { Link } from '../lib/router'
import { FULL_SCAN_HELP, intervalText, LATER_HELP, RECHECK_HELP } from '../lib/schedules'
import { DailyCheckStatus } from './DailyCheck'

/** When it runs next and how the last one ended. */
export function ScheduleStatus({ on, next, last, brief }: { on: boolean; next: string | null; last: Run | null; brief?: boolean }) {
  return (
    <div className="schedule-status">
      <div>
        {!on ? (
          'Switched off.'
        ) : next ? (
          <>
            Next: <strong>{formatDate(next)}</strong> <span className="muted">({formatRelative(next)})</span>
          </>
        ) : (
          'No next one: scheduled work is switched off on this server.'
        )}
      </div>
      {last ? (
        <div className="small">
          Last: <RunStatusBadge run={last} />{' '}
          <span className="muted">
            <span title={formatDate(last.started_at)}>{formatRelative(last.started_at)}</span>
            {!brief && ` · ${runSummary(last)}`}
          </span>
        </div>
      ) : (
        <div className="small muted">None has run yet.</div>
      )}
    </div>
  )
}

const OFFER_KEY = 'arrjanitor.schedules-offer'
/** After an upgrade both schedules are off; say once that they exist. Kept per browser. */
function Offer() {
  const [hidden, setHidden] = useState(() => {
    try {
      return localStorage.getItem(OFFER_KEY) === 'no'
    } catch {
      return false
    }
  })
  if (hidden) return null
  const hide = () => {
    setHidden(true)
    try {
      localStorage.setItem(OFFER_KEY, 'no')
    } catch {
      // private window: it comes back next time
    }
  }
  return (
    <Callout tone="info" title="New: two schedules.">
      ArrJanitor can check the torrents on the list every few hours, and scan everything only once a day. Both are off until you turn them on.
      <div className="row mt">
        <Link to="/settings" className="btn sm">
          Settings
        </Link>
        <button type="button" className="btn sm" onClick={hide}>
          Not now
        </button>
      </div>
    </Callout>
  )
}

/** Both schedules on the dashboard. `s` is null until the settings are loaded. */
export function SchedulesOverview({ d, s }: { d: Dashboard; s: Settings | null }) {
  if (!s) return null
  const joined = s.full_scan_daily && s.scheduler_enabled
  return (
    <>
      {!s.recheck_enabled && !s.full_scan_daily && <Offer />}
      <h3 className="section-title">Check torrents on the list</h3>
      <p className="small muted schedule-what">{s.recheck_enabled ? `Every ${intervalText(s.recheck_interval_minutes)}. ` : ''}Removes nothing.</p>
      <ScheduleStatus on={s.recheck_enabled} next={d.next_recheck_at ?? null} last={d.last_recheck ?? null} brief={d.last_run?.id === d.last_recheck?.id} />
      <h3 className="section-title">Full scan</h3>
      <p className="small muted schedule-what">
        {!s.scheduler_enabled ? '' : joined ? `Once a day at ${s.daily_check_time}. ` : `Every ${intervalText(s.scan_interval_minutes)}. `}Of the two, only this one can remove anything.
      </p>
      <ScheduleStatus on={s.scheduler_enabled} next={d.next_run_at} last={d.last_full_scan ?? null} brief={d.last_run?.id === d.last_full_scan?.id} />
      {d.daily_check && (
        <>
          {!joined && <h3 className="section-title">Daily check</h3>}
          <DailyCheckStatus d={d.daily_check} joined={joined} />
        </>
      )}
    </>
  )
}

export function RecheckPanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { toast } = useFeedback()
  const { dashboard, refreshDashboard } = useApp()
  const [on, setOn] = useState(s.recheck_enabled)
  const [hours, setHours] = useState<number | null>(s.recheck_interval_minutes / 60)
  const [err, setErr] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const minutes = hours === null ? null : Math.round(hours * 60)
  const dirty = on !== s.recheck_enabled || minutes !== s.recheck_interval_minutes
  const save = async () => {
    if (minutes === null || Number.isNaN(minutes) || minutes < 30 || minutes > 1440) return setErr('From 0.5 to 24 hours.')
    setErr(undefined)
    setBusy(true)
    try {
      await api.settings.update({ recheck_enabled: on, recheck_interval_minutes: minutes })
      toast('Schedule saved')
      onSaved()
      refreshDashboard()
    } catch (e) {
      const ae = e as ApiError
      setErr(ae.fieldErrors().recheck_interval_minutes ?? ae.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel title="Check torrents on the list">
      <form className="form" noValidate onSubmit={(e) => { e.preventDefault(); void save() }}>
        <p>{RECHECK_HELP}</p>
        <CheckField label="Check by itself" checked={on} onChange={setOn} />
        <NumberField label="Every (hours)" value={hours} onValue={setHours} error={err} min={0.5} max={24} step={0.5} disabled={!on} />
        {dashboard && !dirty && <ScheduleStatus on={on} next={dashboard.next_recheck_at ?? null} last={dashboard.last_recheck ?? null} />}
        <div>
          <button type="submit" className="btn primary" disabled={!dirty || busy}>
            {busy && <Spinner small />} Save
          </button>
        </div>
      </form>
    </Panel>
  )
}

export function FullScanPanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { toast, confirm } = useFeedback()
  const { dashboard, refreshDashboard } = useApp()
  const d = dashboard?.daily_check ?? null
  const [f, setF] = useState({ scheduler_enabled: s.scheduler_enabled, full_scan_daily: s.full_scan_daily, daily_check_enabled: s.daily_check_enabled, daily_check_time: s.daily_check_time })
  const [every, setEvery] = useState<number | null>(s.scan_interval_minutes)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((x) => ({ ...x, [k]: v }))
  const dirty = every !== s.scan_interval_minutes || (Object.keys(f) as (keyof typeof f)[]).some((k) => f[k] !== s[k])
  const approved = d ? d.approved_ready + d.approved_waiting : 0
  const save = async () => {
    const e: Record<string, string> = {}
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(f.daily_check_time)) e.daily_check_time = 'Enter a time, for example 04:00.'
    if (every === null || !Number.isInteger(every) || every < 5 || every > 10080) e.scan_interval_minutes = 'A whole number of minutes from 5 to 10080 (7 days).'
    setErrors(e)
    setFormError(null)
    if (Object.keys(e).length) return
    if (!f.daily_check_enabled && s.daily_check_enabled && approved > 0) {
      const ok = await confirm({
        title: 'Stop removing what you approved in advance?',
        body: <p>{approved} approved in advance {approved === 1 ? 'is' : 'are'} not removed while it is off, and nothing new can be approved in advance.</p>,
        confirmLabel: 'Switch off',
      })
      if (!ok) return
    }
    setBusy(true)
    try {
      await api.settings.update({ ...f, scan_interval_minutes: every })
      toast('Schedule saved')
      onSaved()
      refreshDashboard()
    } catch (x) {
      const ae = x as ApiError
      const fe = ae.fieldErrors?.() ?? {}
      if (Object.keys(fe).length) setErrors(fe)
      else setFormError(ae.message)
    } finally {
      setBusy(false)
    }
  }
  const joined = f.scheduler_enabled && f.full_scan_daily
  return (
    <Panel title="Full scan">
      <form className="form" noValidate onSubmit={(e) => { e.preventDefault(); void save() }}>
        <p>{FULL_SCAN_HELP}</p>
        {formError && <Callout tone="danger">{formError}</Callout>}
        <CheckField label="Scan by itself" help="When off, full scans run only from “Scan now”." checked={f.scheduler_enabled} onChange={(v) => set('scheduler_enabled', v)} />
        <SelectField
          label="How often"
          value={f.full_scan_daily ? 'daily' : 'interval'}
          onValue={(v) => set('full_scan_daily', v === 'daily')}
          disabled={!f.scheduler_enabled}
          options={[{ value: 'daily', label: 'Once a day' }, { value: 'interval', label: 'Every so many minutes' }]}
          help={LATER_HELP}
        />
        {!f.full_scan_daily && <NumberField label="Scan every (minutes)" value={every} onValue={setEvery} error={errors.scan_interval_minutes} min={5} max={10080} step={5} disabled={!f.scheduler_enabled} help="Measured from the start of the previous full scan." />}
        <CheckField label="Daily check: remove what you approved in advance" checked={f.daily_check_enabled} onChange={(v) => set('daily_check_enabled', v)} help={`${joined ? 'Part of the full scan. ' : ''}You can approve a torrent before it is ready. It is removed as soon as all its rules are met, and never before.`} />
        <TextField label={joined ? 'Time of the full scan' : 'Time of the daily check'} type="time" value={f.daily_check_time} onChange={(e) => set('daily_check_time', e.target.value)} error={errors.daily_check_time} disabled={!joined && !f.daily_check_enabled} help={`Time zone of the server: ${d?.timezone ?? 'UTC'}. Change it with the TZ setting of the container. A later time today means a second one today, with its own limit.`} />
        {dashboard && !dirty && (
          <>
            <ScheduleStatus on={f.scheduler_enabled} next={dashboard.next_run_at} last={dashboard.last_full_scan ?? null} />
            {d && (f.daily_check_enabled ? <DailyCheckStatus d={d} joined={joined} /> : <Callout tone="warn">{dailyCheckOff(d)}</Callout>)}
          </>
        )}
        <div>
          <button type="submit" className="btn primary" disabled={!dirty || busy}>
            {busy && <Spinner small />} Save
          </button>
        </div>
      </form>
    </Panel>
  )
}
