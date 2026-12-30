// SPEC 11.1: log events for tools outside. The complete record stays the Activity page.
import { useState } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Logging, LoggingPatch, LogLevel, LogProtocol, LogTest } from '../api/types'
import { CheckField, NumberField, SelectField, TextField } from '../components/fields'
import { Icon } from '../components/Icon'
import { Callout, Panel, QueryView, Spinner } from '../components/ui'
import { useApp, useFeedback } from '../lib/ctx'
import { isTcp, logStatusText, PROTOCOLS, whatIsSent } from '../lib/evidence'
import { formatDate, formatRelative } from '../lib/format'
import { useApi } from '../lib/useApi'

const LEVELS: { value: LogLevel; label: string }[] = [
  { value: 'error', label: 'Only errors' },
  { value: 'warning', label: 'Warnings and errors' },
  { value: 'info', label: 'Normal: removals, runs, your decisions' },
  { value: 'debug', label: 'Everything, for finding problems' },
]

export function LoggingSettings() {
  const q = useApi(() => api.logging.get(), [], { pollMs: 15_000 })
  const { refreshDashboard } = useApp()
  return (
    <QueryView q={q} loadingLabel="Loading logging…">
      {(l) => (
        <>
          <Panel title="Log on this machine">
            <dl className="kv">
              <dt>Format</dt>
              <dd>{l.local_format === 'json' ? 'JSON, one object per line' : 'Text, for people'}</dd>
              <dt>Level</dt>
              <dd>{l.local_level}</dd>
            </dl>
            <p className="small muted mt">
              Written to the container's output and to /config/logs. Set with the container variables <code>ARRJANITOR_LOG_FORMAT</code> (text or json) and <code>ARRJANITOR_LOG_LEVEL</code>.
            </p>
          </Panel>
          <LogTargetForm
            l={l}
            onSaved={() => {
              q.reload()
              refreshDashboard()
            }}
          />
        </>
      )}
    </QueryView>
  )
}

export function LogTargetForm({ l, onSaved }: { l: Logging; onSaved: () => void }) {
  const { toast } = useFeedback()
  const [f, setF] = useState(l.remote)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [test, setTest] = useState<LogTest | null>(null)
  const [busy, setBusy] = useState<'test' | 'save' | null>(null)
  const [port, setPort] = useState<number | null>(l.remote.port)
  const tcp = isTcp(f.protocol)
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => {
    setF((x) => ({ ...x, [k]: v }))
    setTest(null)
  }
  const pickProtocol = (p: LogProtocol) => {
    // Follow the usual port unless the owner typed his own.
    if (port === PROTOCOLS.find((x) => x.value === f.protocol)!.port) setPort(PROTOCOLS.find((x) => x.value === p)!.port)
    setF((x) => ({ ...x, protocol: p, tls: isTcp(p) && x.tls }))
    setTest(null)
  }
  const body = (needHost: boolean): LoggingPatch | null => {
    const e: Record<string, string> = {}
    if (needHost && !f.host.trim()) e.host = 'Enter the name or address of your log server.'
    if (port === null || !Number.isInteger(port) || port < 1 || port > 65535) e.port = 'A port from 1 to 65535.'
    setErrors(e)
    setFormError(null)
    return Object.keys(e).length ? null : { ...f, host: f.host.trim(), port, tls: tcp && f.tls }
  }
  const run = async (what: 'test' | 'save') => {
    const b = body(what === 'test' || f.enabled)
    if (!b) return
    setBusy(what)
    try {
      if (what === 'test') setTest(await api.logging.test(b))
      else {
        await api.logging.update(b)
        toast(f.enabled ? 'Saved. Events are sent from now on.' : 'Saved')
        onSaved()
      }
    } catch (e) {
      const fe = e instanceof ApiError ? e.fieldErrors() : {}
      if (Object.keys(fe).length) setErrors(fe)
      else setFormError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }
  return (
    <Panel title="Send events to a log server">
      <p>For a log server such as Graylog. This does not replace Activity, where everything stays recorded. A log server that does not answer never holds up a scan.</p>
      <form className="form" noValidate onSubmit={(e) => { e.preventDefault(); void run('save') }}>
        {formError && <Callout tone="danger">{formError}</Callout>}
        <CheckField label="Send events" checked={f.enabled} onChange={(v) => set('enabled', v)} />
        <div className="form-row">
          <SelectField label="Format" value={f.protocol} onValue={pickProtocol} options={PROTOCOLS.map(({ value, label }) => ({ value, label }))} help={tcp ? undefined : 'UDP does not notice when nothing arrives.'} />
          <SelectField label="How much" value={f.min_level} onValue={(v) => set('min_level', v)} options={LEVELS} />
        </div>
        <div className="form-row">
          <TextField label="Server" value={f.host} onChange={(e) => set('host', e.target.value)} error={errors.host} maxLength={255} placeholder="logs.example.org" spellCheck={false} autoCapitalize="none" />
          <NumberField label="Port" value={port} onValue={setPort} error={errors.port} min={1} max={65535} step={1} />
        </div>
        {tcp && (
          <>
            <CheckField label="Encrypt (TLS)" checked={f.tls} onChange={(v) => set('tls', v)} />
            {f.tls && <CheckField label="Verify TLS certificate" checked={f.verify_tls} onChange={(v) => set('verify_tls', v)} />}
          </>
        )}
        <CheckField label="Include torrent names" checked={f.include_names} onChange={(v) => set('include_names', v)} />
        <p className="what-is-sent" aria-live="polite">
          {whatIsSent(f.include_names)}
        </p>
        {test && (
          <Callout tone={test.ok ? 'ok' : 'danger'} title={test.ok ? undefined : 'It did not work.'}>
            {test.message}
            {test.code && (
              <div className="test-code">
                Code <code>{test.code}</code>
              </div>
            )}
          </Callout>
        )}
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy !== null}>
            {busy === 'save' && <Spinner small />} Save
          </button>
          <button type="button" className="btn" disabled={busy !== null} onClick={() => void run('test')}>
            {busy === 'test' ? <Spinner small /> : <Icon name="plug" size={16} />} Send a test event
          </button>
        </div>
      </form>
      {l.status && (
        <div className="log-status">
          <h3 className="section-title">Now</h3>
          {l.status.last_error && (
            <Callout tone="warn" title="Events are not getting through.">
              {l.status.last_error}
              {l.status.last_error_at && ` (${formatRelative(l.status.last_error_at)})`}
            </Callout>
          )}
          <div>{logStatusText(l.status)}</div>
          {l.status.dropped > 0 && <div className="small muted">Lost events are only missing on the log server. Activity has all of them.</div>}
          {l.status.last_sent_at && (
            <div className="small muted" title={formatDate(l.status.last_sent_at)}>
              Last one sent {formatRelative(l.status.last_sent_at)}
            </div>
          )}
        </div>
      )}
    </Panel>
  )
}
