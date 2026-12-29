// SPEC 6.7: the daily check removes what was approved in advance.
import { useState } from 'react'
import type { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { DailyCheck, Settings } from '../api/types'
import { CheckField, TextField } from '../components/fields'
import { Callout, Panel, Spinner } from '../components/ui'
import { useApp, useFeedback } from '../lib/ctx'
import { dailyCheckOff, dueLines, otherZone } from '../lib/advance'
import { formatDate, formatRelative } from '../lib/format'
import { Link } from '../lib/router'

/** Next check, what it will remove and what follows later. */
export function DailyCheckStatus({ d, link = true }: { d: DailyCheck; link?: boolean }) {
  const total = d.approved_ready + d.approved_waiting
  if (!d.enabled) return <Callout tone="warn">{dailyCheckOff(d)}</Callout>
  return (
    <div className="daily-check">
      <div>
        {d.next_at ? (
          <>
            Next: <strong>{formatDate(d.next_at)}</strong> <span className="muted">({formatRelative(d.next_at)})</span>
            {otherZone(d.next_at, d.timezone) && <div className="muted small">That is your time. On the server it is {d.time} ({d.timezone}).</div>}
          </>
        ) : (
          'No next check: scheduled work is switched off on this server.'
        )}
      </div>
      {total === 0 ? (
        <div className="muted">Nothing is approved in advance, so it has nothing to do.</div>
      ) : (
        dueLines(d).map((t) => <div key={t}>{t}</div>)
      )}
      {d.due_next > d.runs_next && (
        <div className="muted small">
          The limit protects you from removing too much at once. Change it under <Link to="/rules">Rules, Global safety</Link>.
        </div>
      )}
      {link && total > 0 && (
        <div>
          <Link to="/candidates?advance=1">Show what is approved in advance</Link>
        </div>
      )}
      {d.last_at && (
        <div className="muted small" title={formatDate(d.last_at)}>
          Last check {formatRelative(d.last_at)}: {d.last_result}
        </div>
      )}
    </div>
  )
}

export function DailyCheckPanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { toast, confirm } = useFeedback()
  const { dashboard, refreshDashboard } = useApp()
  const d = dashboard?.daily_check ?? null
  const [on, setOn] = useState(s.daily_check_enabled)
  const [time, setTime] = useState(s.daily_check_time)
  const [err, setErr] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const dirty = on !== s.daily_check_enabled || time !== s.daily_check_time
  const approved = d ? d.approved_ready + d.approved_waiting : 0
  const save = async () => {
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) return setErr('Enter a time, for example 04:00.')
    setErr(undefined)
    if (!on && s.daily_check_enabled && approved > 0) {
      const ok = await confirm({
        title: 'Switch off the daily check?',
        body: <p>{approved} approved in advance {approved === 1 ? 'is' : 'are'} not removed while it is off, and nothing new can be approved in advance.</p>,
        confirmLabel: 'Switch off',
      })
      if (!ok) return
    }
    setBusy(true)
    try {
      await api.settings.update({ daily_check_enabled: on, daily_check_time: time })
      toast('Daily check saved')
      onSaved()
      refreshDashboard()
    } catch (e) {
      const ae = e as ApiError
      setErr(ae.fieldErrors().daily_check_time ?? ae.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel title="Daily check">
      <form className="form" noValidate onSubmit={(e) => { e.preventDefault(); void save() }}>
        <CheckField label="Remove what you approved in advance, once a day" checked={on} onChange={setOn} help="You can approve a torrent before it is ready. This check removes it as soon as all its rules are met, and never before. Without such approvals it does nothing." />
        <TextField label="Time" type="time" value={time} onChange={(e) => setTime(e.target.value)} error={err} disabled={!on} help={`Time zone of the server: ${d?.timezone ?? 'UTC'}. Change it with the TZ setting of the container. A later time today means a second check today, with its own limit.`} />
        {d && !dirty && <DailyCheckStatus d={d} />}
        <div>
          <button type="submit" className="btn primary" disabled={!dirty || busy}>
            {busy && <Spinner small />} Save
          </button>
        </div>
      </form>
    </Panel>
  )
}
