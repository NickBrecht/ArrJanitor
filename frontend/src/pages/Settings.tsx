import { useState } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Mode, Settings } from '../api/types'
import { CheckField, NumberField, TextField } from '../components/fields'
import { copyText } from '../lib/copy'
import { FILE_FETCH, type FileFetchKey, type FileFetchValues, torrentsPerScan, validateFileFetch } from '../lib/fileFetch'
import { useFeedback, useSearchParam } from '../lib/ctx'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { DailyCheckPanel } from './DailyCheck'
import { LoggingSettings } from './Logging'
import { ProwlarrSettings } from './Prowlarr'
import { Badge, Callout, PageHead, Panel, QueryView, Spinner } from '../components/ui'
import { useApp } from '../lib/ctx'
import { formatDate } from '../lib/format'
import { MODE_HELP, MODE_LABEL, MODE_TONE, replanSummary } from '../lib/labels'
import { Link } from '../lib/router'
import { useApi } from '../lib/useApi'

export function SettingsPage() {
  const q = useApi(() => api.settings.get(), [])
  const [tab, setTab] = useSearchParam('tab')
  const current = tab === 'prowlarr' || tab === 'logging' ? tab : 'general'
  return (
    <>
      <PageHead title="Settings" />
      <div className="tabs" role="tablist" aria-label="Settings">
        {([['general', 'General'], ['prowlarr', 'Prowlarr'], ['logging', 'Logging']] as const).map(([k, label]) => (
          <button key={k} type="button" role="tab" aria-selected={current === k} onClick={() => setTab(k === 'general' ? null : k)}>
            {label}
          </button>
        ))}
      </div>
      {current === 'prowlarr' && <ProwlarrSettings />}
      {current === 'logging' && <LoggingSettings />}
      {current === 'general' && <QueryView q={q} loadingLabel="Loading settings…">
        {(s) => (
          <>
            <ModePanel s={s} onSaved={q.reload} />
            <div className="grid-2">
              <SchedulePanel s={s} onSaved={q.reload} />
              <DailyCheckPanel s={s} onSaved={q.reload} />
            </div>
            <div className="grid-2">
              <ApiKeyPanel s={s} />
              <PasswordPanel />
            </div>
            <AboutPanel s={s} onSaved={q.reload} />
            <AdvancedPanel s={s} onSaved={q.reload} />
          </>
        )}
      </QueryView>}
    </>
  )
}

const MODES: Mode[] = ['report', 'manual', 'auto']

function ModePanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { confirm, toast } = useFeedback()
  const { refreshDashboard } = useApp()
  const [mode, setMode] = useState<Mode>(s.mode)
  const [busy, setBusy] = useState(false)
  const [replan, setReplan] = useState<{ mode: Mode; text: string } | null>(null)

  const save = async () => {
    if (mode === s.mode) return
    if (mode === 'auto') {
      const ok = await confirm({
        title: 'Switch to automatic mode?',
        body: (
          <>
            <Callout tone="danger" title="ArrJanitor will remove torrents without asking.">
              On every scheduled run, every candidate that passes its rule is acted on immediately: torrents are removed and, for "remove with data" rules, <strong>their files are deleted from disk</strong>, up to {s.max_actions_per_run} per run.
            </Callout>
            <p>Before switching, review the Candidates screen in report-only or manual mode and check that every tracker has the right rule. Automatic mode never acts in a run where any instance or client failed to load.</p>
          </>
        ),
        confirmLabel: 'Switch to automatic',
        danger: true,
        acknowledge: 'I understand that torrents and their data will be deleted automatically.',
      })
      if (!ok) return
    } else if (mode === 'manual' && s.mode === 'report') {
      const ok = await confirm({
        title: 'Leave report-only mode?',
        body: (
          <Callout tone="warn" title="Approvals will act on real torrents.">
            In manual approval mode, approving a candidate starts a run that removes, pauses or tags it, and can <strong>delete its data from disk</strong>. Nothing happens without your approval.
          </Callout>
        ),
        confirmLabel: 'Switch to manual approval',
        danger: true,
      })
      if (!ok) return
    }
    setBusy(true)
    try {
      const before = Date.now()
      await api.settings.update({ mode })
      // The server re-plans the queue at once (SPEC 6.6) and writes one summary audit entry; show what moved.
      const note = await api.audit
        .list({ event: ['candidate_status'], page_size: 1 })
        .then((r) => {
          const a = r.items[0]
          const d = a?.details as { mode?: string; moved?: Record<string, number> } | undefined
          return a && d?.mode === mode && d.moved && new Date(a.ts).getTime() >= before - 60_000 ? replanSummary(d.moved) : replanSummary({})
        })
        .catch(() => null)
      setReplan(note ? { mode, text: note } : null)
      toast(`Mode set to ${MODE_LABEL[mode]}. ${note ?? ''}`.trim())
      onSaved()
      refreshDashboard()
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title={<h2>Mode <Badge tone={MODE_TONE[s.mode]}>{MODE_LABEL[s.mode]}</Badge></h2>}>
      {replan && replan.mode === s.mode && (
        <Callout tone="ok" title={`Now in ${MODE_LABEL[replan.mode]} mode.`}>
          {replan.text} <Link to="/candidates">Open the queue</Link>
        </Callout>
      )}
      <form onSubmit={(e) => { e.preventDefault(); void save() }}>
        <fieldset style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="sr-only">Mode</legend>
          <div className="radio-cards">
            {MODES.map((m) => (
              <label key={m} className="radio-card">
                <input type="radio" name="mode" value={m} checked={mode === m} onChange={() => setMode(m)} />
                <span>
                  <span className="title">
                    {MODE_LABEL[m]} {m === 'report' && <Badge tone="info">Safe default</Badge>}
                    {m === 'auto' && <Badge tone="danger">Deletes without asking</Badge>}
                    {m === s.mode && <span className="small muted">(current)</span>}
                  </span>
                  <span className="help">{MODE_HELP[m]}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="mt row">
          <button type="submit" className={`btn ${mode !== 'report' && mode !== s.mode ? 'danger' : 'primary'}`} disabled={busy || mode === s.mode}>
            {busy && <Spinner small />} Save mode
          </button>
          {mode !== s.mode && <span className="small muted">Unsaved change</span>}
        </div>
      </form>
    </Panel>
  )
}

function SchedulePanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { toast } = useFeedback()
  const { refreshDashboard } = useApp()
  const [enabled, setEnabled] = useState(s.scheduler_enabled)
  const [interval, setIntervalV] = useState<number | null>(s.scan_interval_minutes)
  const [err, setErr] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const dirty = enabled !== s.scheduler_enabled || interval !== s.scan_interval_minutes
  const save = async () => {
    if (interval === null || !Number.isInteger(interval) || interval < 5 || interval > 10080) return setErr('A whole number of minutes from 5 to 10080 (7 days).')
    setErr(undefined)
    setBusy(true)
    try {
      await api.settings.update({ scheduler_enabled: enabled, scan_interval_minutes: interval })
      toast('Schedule saved')
      onSaved()
      refreshDashboard()
    } catch (e) {
      const ae = e as ApiError
      setErr(ae.fieldErrors().scan_interval_minutes ?? ae.message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel title="Schedule">
      <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }} noValidate>
        <CheckField label="Scan on a schedule" help="When off, scans run only from “Scan now”." checked={enabled} onChange={setEnabled} />
        <NumberField label="Scan every (minutes)" value={interval} onValue={setIntervalV} error={err} min={5} max={10080} step={5} disabled={!enabled} help="Measured from the start of the previous run." />
        <div>
          <button type="submit" className="btn primary" disabled={!dirty || busy}>
            {busy && <Spinner small />} Save
          </button>
        </div>
      </form>
    </Panel>
  )
}

function ApiKeyPanel({ s }: { s: Settings }) {
  const { confirm, toast } = useFeedback()
  const [newKey, setNewKey] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const regen = async () => {
    const ok = await confirm({
      title: 'Regenerate the API key?',
      body: <p>The current key stops working immediately. Scripts and apps using it must be updated with the new key, which is shown only once.</p>,
      confirmLabel: 'Regenerate',
      danger: true,
    })
    if (!ok) return
    setBusy(true)
    try {
      const r = await api.settings.regenerateApiKey()
      setNewKey(r.api_key)
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(false)
    }
  }
  const copy = () =>
    void copyText(newKey ?? '').then((ok) => {
      if (!ok) return
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    })
  return (
    <Panel title="API key">
      <p className="small muted">
        For scripts and other apps: send it in the <code>X-Api-Key</code> header. API docs are at <a href="/api/v1/docs">/api/v1/docs</a>.
      </p>
      <div className="secret-box" aria-label="Current API key (hidden)">
        <code>{s.api_key}</code>
        <Icon name="key" size={16} />
      </div>
      <p className="small muted mt">The key is stored on the server and never shown again after it is created.</p>
      <button type="button" className="btn" onClick={() => void regen()} disabled={busy}>
        {busy ? <Spinner small /> : <Icon name="refresh" size={16} />} Regenerate API key
      </button>
      {newKey && (
        <Modal
          title="New API key"
          onClose={() => setNewKey(null)}
          footer={
            <button type="button" className="btn primary" onClick={() => setNewKey(null)}>
              I have saved it
            </button>
          }
        >
          <Callout tone="warn" title="Copy it now.">
            This is the only time the key is shown.
          </Callout>
          <div className="secret-box">
            <code aria-label="New API key">{newKey}</code>
            <button type="button" className="btn sm" onClick={copy} data-autofocus>
              <Icon name={copied ? 'check' : 'copy'} size={14} /> {copied ? 'Copied' : 'Copy'}
            </button>
          </div>
        </Modal>
      )}
    </Panel>
  )
}

function PasswordPanel() {
  const { toast } = useFeedback()
  const [cur, setCur] = useState('')
  const [next, setNext] = useState('')
  const [again, setAgain] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const save = async () => {
    const e: Record<string, string> = {}
    if (!cur) e.current_password = 'Enter your current password.'
    if (next.length < 8) e.new_password = 'Use at least 8 characters.'
    if (next !== again) e.again = 'The passwords do not match.'
    setErrors(e)
    if (Object.keys(e).length) return
    setBusy(true)
    try {
      await api.auth.changePassword(cur, next)
      setCur('')
      setNext('')
      setAgain('')
      toast('Password changed. Other sessions were logged out.')
    } catch (err) {
      const ae = err as ApiError
      if (ae.status === 401 || ae.status === 403) setErrors({ current_password: ae.code === 'forbidden' ? ae.message : 'The current password is wrong.' })
      else if (ae.code === 'validation_error') setErrors(ae.fieldErrors())
      else toast(ae.message, 'danger')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel title="Change password">
      <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }} noValidate>
        <input type="text" name="username" autoComplete="username" hidden readOnly />
        <TextField label="Current password" type="password" value={cur} onChange={(e) => setCur(e.target.value)} error={errors.current_password} autoComplete="current-password" />
        <div className="form-row">
          <TextField label="New password" type="password" value={next} onChange={(e) => setNext(e.target.value)} error={errors.new_password} autoComplete="new-password" help="At least 8 characters." maxLength={256} />
          <TextField label="Confirm new password" type="password" value={again} onChange={(e) => setAgain(e.target.value)} error={errors.again} autoComplete="new-password" maxLength={256} />
        </div>
        <div>
          <button type="submit" className="btn primary" disabled={busy}>
            {busy && <Spinner small />} Change password
          </button>
        </div>
      </form>
    </Panel>
  )
}

function AboutPanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const status = useApi(() => api.systemStatus(), [])
  const { toast } = useFeedback()
  const [ttl, setTtl] = useState<number | null>(s.session_ttl_hours)
  const [err, setErr] = useState<string | undefined>()
  const save = async () => {
    if (ttl === null || !Number.isInteger(ttl) || ttl < 1 || ttl > 8760) return setErr('A whole number of hours from 1 to 8760.')
    setErr(undefined)
    try {
      await api.settings.update({ session_ttl_hours: ttl })
      toast('Session lifetime saved')
      onSaved()
    } catch (e) {
      toast((e as Error).message, 'danger')
    }
  }
  return (
    <Panel title="Sessions and system">
      <form className="filters" onSubmit={(e) => { e.preventDefault(); void save() }} noValidate>
        <div className="grow">
          <NumberField label="Stay logged in for (hours)" value={ttl} onValue={setTtl} error={err} min={1} max={8760} help="Applies to new logins. 720 h = 30 days." />
        </div>
        <button type="submit" className="btn" disabled={ttl === s.session_ttl_hours} style={{ marginBottom: 24 }}>
          Save
        </button>
      </form>
      <dl className="kv small">
        <dt>Version</dt>
        <dd>{status.data?.version ?? (status.error ? 'unavailable' : '…')}</dd>
        <dt>Database</dt>
        <dd>{status.data?.db_revision ?? '-'}</dd>
        <dt>Python</dt>
        <dd>{status.data?.python_version ?? '-'}</dd>
        <dt>Started</dt>
        <dd>{formatDate(status.data?.started_at)}</dd>
      </dl>
    </Panel>
  )
}

function AdvancedPanel({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { toast } = useFeedback()
  const initial: FileFetchValues = { file_fetch_batch_size: s.file_fetch_batch_size, file_fetch_pause_ms: s.file_fetch_pause_ms, file_fetch_max_batches: s.file_fetch_max_batches }
  const [v, setV] = useState<FileFetchValues>(initial)
  const [errs, setErrs] = useState<Partial<Record<FileFetchKey, string>>>({})
  const [busy, setBusy] = useState(false)
  const set = (k: FileFetchKey) => (n: number | null) => setV((x) => ({ ...x, [k]: n }))
  const dirty = (Object.keys(FILE_FETCH) as FileFetchKey[]).some((k) => v[k] !== initial[k])
  const isDefault = (Object.keys(FILE_FETCH) as FileFetchKey[]).every((k) => v[k] === FILE_FETCH[k].def)
  const perScan = torrentsPerScan(v)
  const save = async () => {
    const e = validateFileFetch(v)
    setErrs(e)
    if (Object.keys(e).length) return
    setBusy(true)
    try {
      await api.settings.update({ file_fetch_batch_size: v.file_fetch_batch_size, file_fetch_pause_ms: v.file_fetch_pause_ms, file_fetch_max_batches: v.file_fetch_max_batches })
      toast('Advanced settings saved')
      onSaved()
    } catch (err) {
      const ae = err as ApiError
      const fe = ae.fieldErrors()
      if (Object.keys(fe).length) setErrs(fe)
      else toast(ae.message, 'danger')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Panel title="Advanced: file-list indexing">
      <p className="small muted">
        Before it deletes any data, ArrJanitor reads the file list of every torrent in your download clients, a batch at a time, spread over a few scans. Lower these if your download client struggles during scans: it is gentler on the client, but indexing takes more scans.
      </p>
      <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }} noValidate>
        <div className="grid-3">
          <NumberField label="File lists per request" value={v.file_fetch_batch_size} onValue={set('file_fetch_batch_size')} error={errs.file_fetch_batch_size} min={1} max={100} help="Torrents asked about in one request (1–100, default 100)." />
          <NumberField label="Pause between requests (ms)" value={v.file_fetch_pause_ms} onValue={set('file_fetch_pause_ms')} error={errs.file_fetch_pause_ms} min={0} max={10000} step={50} help="Rest time for the client between requests (0–10000, default 250)." />
          <NumberField label="Requests per scan while indexing" value={v.file_fetch_max_batches} onValue={set('file_fetch_max_batches')} error={errs.file_fetch_max_batches} min={1} max={1000} help="Caps the work per scan until indexing is done (1–1000, default 10)." />
        </div>
        {perScan !== null && <p className="small muted">With these values one scan indexes up to {perScan.toLocaleString()} torrents per client.</p>}
        <div className="row">
          <button type="submit" className="btn primary" disabled={!dirty || busy}>
            {busy && <Spinner small />} Save
          </button>
          <button type="button" className="btn ghost" disabled={isDefault} onClick={() => setV({ file_fetch_batch_size: FILE_FETCH.file_fetch_batch_size.def, file_fetch_pause_ms: FILE_FETCH.file_fetch_pause_ms.def, file_fetch_max_batches: FILE_FETCH.file_fetch_max_batches.def })}>
            Restore defaults
          </button>
        </div>
      </form>
    </Panel>
  )
}
