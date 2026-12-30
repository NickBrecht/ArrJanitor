// SPEC 5.9: Prowlarr as a second opinion on torrents that their tracker says it deleted.
import { useState } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import { MASK, type Indexer, type Pair, type PairTest, type Prowlarr, type ProwlarrIn, type TestResult } from '../api/types'
import { CannotCheckBadge, CannotCheckNote } from '../components/CannotCheck'
import { CheckField, NumberField, SecretField, TextField } from '../components/fields'
import { Icon } from '../components/Icon'
import { Badge, Callout, Empty, Panel, QueryView, Spinner } from '../components/ui'
import { useApp, useFeedback } from '../lib/ctx'
import { PAIR_HELP, PAIR_LABEL, PAIR_TONE } from '../lib/evidence'
import { endSentence, formatDate, formatRelative, plural } from '../lib/format'
import { needsSecretAgain } from '../lib/secrets'
import { useApi } from '../lib/useApi'

export function ProwlarrSettings() {
  const q = useApi(async () => ({ p: await api.prowlarr.get() }), [])
  const { refreshDashboard } = useApp()
  return (
    <QueryView q={q} loadingLabel="Loading Prowlarr…">
      {({ p }) => (
        <>
          <ProwlarrForm
            key={p?.updated_at ?? 'new'}
            p={p}
            onSaved={() => {
              q.reload()
              refreshDashboard()
            }}
          />
          {p && <Pairs key={`${p.url}|${p.enabled}`} p={p} />}
        </>
      )}
    </QueryView>
  )
}

export function ProwlarrForm({ p, onSaved }: { p: Prowlarr | null; onSaved: () => void }) {
  const { confirm, toast } = useFeedback()
  const [url, setUrl] = useState(p?.url ?? '')
  const [key, setKey] = useState<string>(p ? MASK : '')
  const [enabled, setEnabled] = useState(p?.enabled ?? true)
  const [verify, setVerify] = useState(p?.verify_tls ?? true)
  const [timeout, setTimeoutS] = useState<number | null>(p?.timeout_s ?? 30)
  const [searches, setSearches] = useState<number | null>(p?.searches_per_day ?? 10)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [test, setTest] = useState<TestResult | null>(null)
  const [busy, setBusy] = useState<'test' | 'save' | null>(null)

  const body = (): ProwlarrIn | null => {
    const e: Record<string, string> = {}
    const u = url.trim().replace(/\/+$/, '')
    if (!/^https?:\/\/.+/.test(u)) e.url = 'Enter a URL starting with http:// or https://'
    if (!key) e.api_key = 'Enter the API key.'
    else if (p && needsSecretAgain(p.url, u, key, true)) e.api_key = 'The URL now points somewhere else: enter the API key again.'
    if (searches === null || !Number.isInteger(searches) || searches < 2 || searches > 500) e.searches_per_day = 'A whole number from 2 to 500.'
    if (timeout === null || timeout < 1 || timeout > 300) e.timeout_s = 'Between 1 and 300 seconds.'
    setErrors(e)
    setFormError(null)
    return Object.keys(e).length ? null : { url: u, api_key: key, enabled, verify_tls: verify, timeout_s: timeout!, searches_per_day: searches! }
  }
  const fail = (e: unknown) => {
    const fe = e instanceof ApiError ? e.fieldErrors() : {}
    if (Object.keys(fe).length) setErrors(fe)
    else setFormError((e as Error).message)
  }
  const doTest = async () => {
    const b = body()
    if (!b) return
    setBusy('test')
    try {
      setTest(await api.prowlarr.test(b))
    } catch (e) {
      fail(e)
    } finally {
      setBusy(null)
    }
  }
  const save = async () => {
    const b = body()
    if (!b) return
    setBusy('save')
    try {
      await api.prowlarr.save(b)
      toast('Prowlarr saved')
      onSaved()
    } catch (e) {
      fail(e)
    } finally {
      setBusy(null)
    }
  }
  const remove = async () => {
    const ok = await confirm({
      title: 'Remove Prowlarr?',
      body: <p>ArrJanitor forgets the connection, the pairs below and everything it looked up. Your torrents and Prowlarr itself do not change.</p>,
      confirmLabel: 'Remove',
      danger: true,
    })
    if (!ok) return
    try {
      await api.prowlarr.remove()
      toast('Prowlarr removed')
      onSaved()
    } catch (e) {
      toast((e as Error).message, 'danger')
    }
  }
  return (
    <Panel title="Prowlarr">
      <p>
        A second opinion on torrents that their tracker says it deleted: ArrJanitor looks through Prowlarr whether the tracker's own site still shows them. It only searches for titles, on sites you already use. It never removes anything by itself, and nothing changes when Prowlarr does not answer.
      </p>
      {p?.last_error && (
        <Callout tone="warn" title="Prowlarr could not be asked.">
          {endSentence(p.last_error)} Scans go on without it.
        </Callout>
      )}
      <form className="form" noValidate onSubmit={(e) => { e.preventDefault(); void save() }}>
        {formError && <Callout tone="danger">{formError}</Callout>}
        {test && (
          <Callout tone={test.ok ? 'ok' : 'danger'} title={test.ok ? 'Connection OK.' : 'Connection failed.'}>
            {test.message}
          </Callout>
        )}
        <div className="form-row">
          <TextField label="URL" type="url" value={url} onChange={(e) => setUrl(e.target.value)} error={errors.url} maxLength={512} placeholder="http://prowlarr:9696" spellCheck={false} autoCapitalize="none" required />
          <SecretField label="API key" value={key} onValue={setKey} isSet={p !== null} error={errors.api_key} help={p ? undefined : 'In Prowlarr: Settings, General, Security.'} />
        </div>
        <div className="form-row">
          <NumberField label="Searches per day and site, at most" value={searches} onValue={setSearches} error={errors.searches_per_day} min={2} max={500} step={1} help="Trackers may dislike many searches. Tests count, too." />
          <NumberField label="Timeout (seconds)" value={timeout} onValue={setTimeoutS} error={errors.timeout_s} min={1} max={300} step={1} />
        </div>
        <CheckField label="Use it" checked={enabled} onChange={setEnabled} />
        <CheckField label="Verify TLS certificate" checked={verify} onChange={setVerify} />
        <div className="row">
          <button type="submit" className="btn primary" disabled={busy !== null}>
            {busy === 'save' && <Spinner small />} Save
          </button>
          <button type="button" className="btn" disabled={busy !== null} onClick={() => void doTest()}>
            {busy === 'test' ? <Spinner small /> : <Icon name="plug" size={16} />} Test
          </button>
          {p && (
            <button type="button" className="btn" disabled={busy !== null} onClick={() => void remove()}>
              Remove
            </button>
          )}
          {p?.last_ok_at && !p.last_error && (
            <span className="small muted" title={formatDate(p.last_ok_at)}>
              Last answer {formatRelative(p.last_ok_at)}
            </span>
          )}
        </div>
      </form>
    </Panel>
  )
}

function Pairs({ p }: { p: Prowlarr }) {
  const q = useApi(async () => {
    // The pairs are stored here; only the list of indexers needs Prowlarr to answer.
    const [pairs, indexers] = await Promise.all([api.prowlarr.pairs(), api.prowlarr.indexers().catch((e: Error) => e)])
    return { pairs, indexers: indexers instanceof Error ? [] : indexers, problem: indexers instanceof Error ? indexers.message : null }
  }, [])
  return (
    <Panel title="Which site belongs to which tracker">
      <p className="small muted">ArrJanitor looks something up only for trackers you confirmed here. A test searches for one of your working torrents; if it finds exactly that one, the pair is proven.</p>
      <QueryView q={q} loadingLabel="Asking Prowlarr…">
        {(d) => (
          <>
            {d.problem && <Callout tone="warn" title="The list of indexers could not be loaded.">{d.problem}</Callout>}
            <PairList pairs={d.pairs} indexers={d.indexers} known={!d.problem} limit={p.searches_per_day} onChanged={q.reload} />
          </>
        )}
      </QueryView>
    </Panel>
  )
}

export function PairList({ pairs, indexers, known = true, limit, onChanged }: { pairs: Pair[]; indexers: Indexer[]; /** false: Prowlarr gave no list, so a missing indexer says nothing */ known?: boolean; limit: number; onChanged: () => void }) {
  const { toast } = useFeedback()
  const [busy, setBusy] = useState<string | null>(null)
  const [tests, setTests] = useState<Record<string, PairTest>>({})
  const set = async (host: string, id: number | null) => {
    setBusy(host)
    try {
      await api.prowlarr.pair(host, id)
      setTests((t) => Object.fromEntries(Object.entries(t).filter(([h]) => h !== host)))
      onChanged()
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(null)
    }
  }
  const test = async (host: string, indexerId: number) => {
    setBusy(host)
    try {
      const r = await api.prowlarr.testPair(host, indexerId)
      setTests((t) => ({ ...t, [host]: r }))
      onChanged()
    } catch (e) {
      setTests((t) => ({ ...t, [host]: { ok: false, by_hash: false, message: (e as Error).message } }))
    } finally {
      setBusy(null)
    }
  }
  if (!pairs.length) return <Empty icon="info" title="No trackers yet">They appear here after the first scan.</Empty>
  return (
    <ul className="pair-list">
      {pairs.map((x) => {
        const ix = indexers.find((i) => i.id === x.indexer_id)
        const t = tests[x.tracker_host]
        const off = busy !== null
        return (
          <li key={x.tracker_host}>
            <div className="pair-head">
              <span className="name">{x.tracker_host}</span>
              {x.cannot_check ? <CannotCheckBadge /> : <Badge tone={PAIR_TONE[x.state]}>{PAIR_LABEL[x.state]}</Badge>}
            </div>
            <div className="small muted">
              {plural(x.torrents, 'torrent')} · {x.cannot_check ? 'Looked up, but only “still listed” counts.' : PAIR_HELP[x.state]}
              {ix && ` ${ix.searches_24h} of ${limit} searches in the last 24 hours.`}
            </div>
            {x.cannot_check ? <CannotCheckNote p={x} settings={false} /> : (x.problem || ix?.problem) && <div className="small text-warn">{x.problem ?? ix?.problem}</div>}
            {t && (
              <div className={`small ${t.ok ? 'text-ok' : 'text-warn'}`} role="status">
                {t.message}
              </div>
            )}
            <div className="pair-actions">
              {x.state === 'suggested' ? (
                <>
                  <span>
                    Is it <strong>{x.indexer_name}</strong>?
                  </span>
                  <button type="button" className="btn sm primary" disabled={off} onClick={() => void set(x.tracker_host, x.indexer_id)}>
                    {busy === x.tracker_host && <Spinner small />} Yes
                  </button>
                  <button type="button" className="btn sm" disabled={off} onClick={() => void set(x.tracker_host, null)}>
                    No
                  </button>
                </>
              ) : (
                <>
                  <select aria-label={`Site of ${x.tracker_host}`} value={x.indexer_id ?? ''} disabled={off} onChange={(e) => void set(x.tracker_host, e.target.value ? Number(e.target.value) : null)}>
                    <option value="">None: look nothing up</option>
                    {x.indexer_id !== null && !ix && <option value={x.indexer_id}>{x.indexer_name ?? 'unknown'} {known && '(gone from Prowlarr)'}</option>}
                    {indexers.map((i) => (
                      <option key={i.id} value={i.id}>
                        {i.name}
                        {!i.enabled ? ' (switched off in Prowlarr)' : !i.healthy ? ' (has a problem)' : ''}
                      </option>
                    ))}
                  </select>
                  {x.indexer_id !== null && (
                    <button type="button" className="btn sm" disabled={off} onClick={() => void test(x.tracker_host, x.indexer_id!)}>
                      {busy === x.tracker_host ? <Spinner small /> : <Icon name="search" size={14} />} Test
                    </button>
                  )}
                </>
              )}
            </div>
          </li>
        )
      })}
    </ul>
  )
}
