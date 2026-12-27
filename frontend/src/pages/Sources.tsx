// Instances (Sonarr/Radarr) and Download clients share one screen pattern.
import { useState } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { ArrKind, Client, ClientKind, Instance, MediaServer, MediaServerKind, PathMapping, TestResult } from '../api/types'
import { MASK } from '../api/types'
import { CheckField, NumberField, SecretField, SelectField, TextField } from '../components/fields'
import { useFeedback } from '../lib/ctx'
import { Icon, type IconName } from '../components/Icon'
import { Modal } from '../components/Modal'
import { Badge, Callout, Empty, PageHead, Panel, QueryView, Spinner, StatusDot } from '../components/ui'
import { useApp } from '../lib/ctx'
import { formatCount, formatDate, formatRelative } from '../lib/format'
import { ARR_LABEL, CLIENT_LABEL, INDEXING_MULTI_CLIENT_NOTE, MEDIA_SERVER_LABEL, indexingText } from '../lib/labels'
import { buildPatch, needsSecretAgain } from '../lib/secrets'
import { PathMappingsField } from '../components/PathMappings'
import { cleanMappings, validateMappings } from '../lib/pathMappings'
import { useApi } from '../lib/useApi'

type Kind = ArrKind | ClientKind | MediaServerKind
type Source = Instance | Client | MediaServer

interface Config {
  noun: string
  title: string
  intro: string
  secretKey: 'api_key' | 'password' | 'token'
  timeoutDefault: number
  timeoutMax: number
  pathMappings?: boolean
  icon: IconName
  secretLabel: string
  secretRequired: boolean
  kinds: { value: Kind; label: string; url: string }[]
  hasUsername: (k: Kind) => boolean
  list: () => Promise<Source[]>
  create: (b: Record<string, unknown>) => Promise<Source>
  update: (id: number, b: Record<string, unknown>) => Promise<Source>
  remove: (id: number) => Promise<unknown>
  test: (b: Record<string, unknown>) => Promise<TestResult>
  testSaved: (id: number) => Promise<TestResult>
}

const INSTANCES: Config = {
  noun: 'instance',
  title: 'Instances',
  intro: 'Sonarr and Radarr instances whose history decides what is superseded. Add as many as you run (for example a separate 4K or anime instance).',
  secretKey: 'api_key',
  timeoutDefault: 30,
  timeoutMax: 300,
  icon: 'server',
  secretLabel: 'API key',
  secretRequired: true,
  kinds: [
    { value: 'sonarr', label: ARR_LABEL.sonarr, url: 'http://sonarr:8989' },
    { value: 'radarr', label: ARR_LABEL.radarr, url: 'http://radarr:7878' },
  ],
  hasUsername: () => false,
  list: () => api.instances.list(),
  create: (b) => api.instances.create(b as never),
  update: (id, b) => api.instances.update(id, b as never),
  remove: (id) => api.instances.remove(id),
  test: (b) => api.instances.test(b as never),
  testSaved: (id) => api.instances.testSaved(id),
}

const CLIENTS: Config = {
  noun: 'download client',
  title: 'Download clients',
  intro: 'Torrent clients ArrJanitor reads and, outside report-only mode, removes superseded torrents from.',
  secretKey: 'password',
  timeoutDefault: 30,
  timeoutMax: 300,
  icon: 'download',
  secretLabel: 'Password',
  secretRequired: false,
  kinds: [
    { value: 'deluge', label: CLIENT_LABEL.deluge, url: 'http://deluge:8112' },
    { value: 'qbittorrent', label: CLIENT_LABEL.qbittorrent, url: 'http://qbittorrent:8080' },
    { value: 'transmission', label: CLIENT_LABEL.transmission, url: 'http://transmission:9091' },
  ],
  hasUsername: (k) => k !== 'deluge',
  list: () => api.clients.list(),
  create: (b) => api.clients.create(b as never),
  update: (id, b) => api.clients.update(id, b as never),
  remove: (id) => api.clients.remove(id),
  test: (b) => api.clients.test(b as never),
  testSaved: (id) => api.clients.testSaved(id),
}

const MEDIA_SERVERS: Config = {
  noun: 'media server',
  title: 'Media servers',
  intro: 'Plex servers that must no longer list a file before its torrent can be removed. Optional, but recommended: a torrent whose file is still in Plex is always kept.',
  secretKey: 'token',
  secretLabel: 'Plex token',
  secretRequired: true,
  timeoutDefault: 60,
  timeoutMax: 600,
  pathMappings: true,
  icon: 'tv',
  kinds: [{ value: 'plex', label: MEDIA_SERVER_LABEL.plex, url: 'http://plex:32400' }],
  hasUsername: () => false,
  list: () => api.mediaServers.list(),
  create: (b) => api.mediaServers.create(b as never),
  update: (id, b) => api.mediaServers.update(id, b as never),
  remove: (id) => api.mediaServers.remove(id),
  test: (b) => api.mediaServers.test(b as never),
  testSaved: (id) => api.mediaServers.testSaved(id),
}

const SECRET_HELP: Partial<Record<Config['secretKey'], (kind: string) => string>> = {
  api_key: (kind) => `${kind}: Settings → General → API Key.`,
  token: () => 'In Plex Web open any movie or episode, choose ⋯ → Get Info → View XML; the address bar then shows X-Plex-Token=…',
}

export const InstancesPage = () => <SourcesPage cfg={INSTANCES} />
export const MediaServersPage = () => <SourcesPage cfg={MEDIA_SERVERS} />
export const ClientsPage = () => <SourcesPage cfg={CLIENTS} />

const secretNoun = (cfg: Config) => (cfg.secretKey === 'api_key' ? 'API key' : cfg.secretKey === 'token' ? 'token' : 'password')

const kindLabel = (k: Kind) => (k in ARR_LABEL ? ARR_LABEL[k as ArrKind] : k in MEDIA_SERVER_LABEL ? MEDIA_SERVER_LABEL[k as MediaServerKind] : CLIENT_LABEL[k as ClientKind])

function SourcesPage({ cfg }: { cfg: Config }) {
  const q = useApi(() => cfg.list(), [cfg])
  const { confirm, toast } = useFeedback()
  const { refreshDashboard } = useApp()
  const [editing, setEditing] = useState<Source | 'new' | null>(null)
  const [tests, setTests] = useState<Record<number, TestResult | 'busy'>>({})
  const [toggling, setToggling] = useState<number | null>(null)

  const runTest = async (s: Source) => {
    setTests((t) => ({ ...t, [s.id]: 'busy' }))
    try {
      const r = await cfg.testSaved(s.id)
      setTests((t) => ({ ...t, [s.id]: r }))
      toast(`${s.name}: ${r.message}`, r.ok ? 'ok' : 'danger')
    } catch (e) {
      setTests((t) => ({ ...t, [s.id]: { ok: false, message: (e as Error).message } }))
    }
  }

  const toggle = async (s: Source) => {
    setToggling(s.id)
    try {
      await cfg.update(s.id, { enabled: !s.enabled })
      toast(`${s.name} ${s.enabled ? 'disabled' : 'enabled'}`)
      q.reload()
      refreshDashboard()
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setToggling(null)
    }
  }

  const remove = async (s: Source) => {
    const ok = await confirm({
      title: `Delete ${cfg.noun} "${s.name}"?`,
      body: (
        <p>
          ArrJanitor stops reading {s.name}. Torrents and history in {s.name} itself are not touched; past audit entries are kept.
        </p>
      ),
      confirmLabel: 'Delete',
      danger: true,
    })
    if (!ok) return
    try {
      await cfg.remove(s.id)
      toast(`${s.name} deleted`)
      q.reload()
      refreshDashboard()
    } catch (e) {
      toast((e as Error).message, 'danger')
    }
  }

  return (
    <>
      <PageHead title={cfg.title} sub={cfg.intro}>
        <button type="button" className="btn primary" onClick={() => setEditing('new')}>
          <Icon name="plus" size={16} /> Add {cfg.noun}
        </button>
      </PageHead>
      <QueryView q={q}>
        {(items) =>
          items.length === 0 ? (
            <Panel>
              <Empty icon={cfg.icon} title={`No ${cfg.noun}s yet`} action={<button type="button" className="btn primary" onClick={() => setEditing('new')}><Icon name="plus" size={16} /> Add {cfg.noun}</button>}>
                {cfg.intro}
              </Empty>
            </Panel>
          ) : (
            <Panel bodyless>
              <IndexingNotice items={items} />
              <div className="table-wrap">
                <table className="table cards">
                  <thead>
                    <tr>
                      <th scope="col">Name</th>
                      <th scope="col">Type</th>
                      <th scope="col">Status</th>
                      <th scope="col">Last sync</th>
                      <th scope="col">Enabled</th>
                      <th scope="col" className="actions">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((s) => {
                      const t = tests[s.id]
                      return (
                        <tr key={s.id}>
                          <td className="primary-cell name">
                            {s.name}
                            <span className="secondary mono">{s.url}</span>
                          </td>
                          <td data-label="Type">
                            <Badge tone="muted">{kindLabel(s.kind)}</Badge>
                          </td>
                          <td data-label="Status">
                            <div className="status-cell">
                              {t === 'busy' ? (
                                <span className="row">
                                  <Spinner small /> Testing…
                                </span>
                              ) : t ? (
                                <span className={t.ok ? 'text-ok' : 'text-danger'}>
                                  <StatusDot tone={t.ok ? 'ok' : 'danger'} label={t.message} />
                                </span>
                              ) : !s.enabled ? (
                                <StatusDot tone="muted" label="Disabled" />
                              ) : s.last_error ? (
                                <span className="text-danger" title={s.last_error}>
                                  <StatusDot tone="danger" label={s.last_error} />
                                </span>
                              ) : s.last_sync_at ? (
                                <StatusDot tone="ok" label={'last_file_count' in s && s.last_file_count != null ? `OK · ${s.last_file_count.toLocaleString()} files` : 'OK'} />
                              ) : (
                                <StatusDot tone="muted" label="Not synced yet" />
                              )}
                              {'file_lists_total' in s && s.enabled && <IndexingLine c={s} />}
                            </div>
                          </td>
                          <td data-label="Last sync" className="nowrap" title={formatDate(s.last_sync_at)}>
                            {s.last_sync_at ? formatRelative(s.last_sync_at) : 'Never'}
                          </td>
                          <td data-label="Enabled">
                            <input type="checkbox" checked={s.enabled} disabled={toggling === s.id} onChange={() => void toggle(s)} aria-label={`${s.enabled ? 'Disable' : 'Enable'} ${s.name}`} />
                          </td>
                          <td className="actions">
                            <div className="btn-row">
                              <button type="button" className="btn sm" onClick={() => void runTest(s)} disabled={t === 'busy'}>
                                <Icon name="plug" size={14} /> Test
                              </button>
                              <button type="button" className="btn sm" onClick={() => setEditing(s)}>
                                <Icon name="edit" size={14} /> Edit
                              </button>
                              <button type="button" className="btn sm icon" onClick={() => void remove(s)} aria-label={`Delete ${s.name}`} title="Delete">
                                <Icon name="trash" size={14} />
                              </button>
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </Panel>
          )
        }
      </QueryView>
      {editing && (
        <SourceForm
          cfg={cfg}
          source={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(s) => {
            setEditing(null)
            setTests((t) => {
              const n = { ...t }
              delete n[s.id]
              return n
            })
            toast(`${s.name} saved`)
            q.reload()
            refreshDashboard()
          }}
        />
      )}
    </>
  )
}

interface FormState {
  kind: Kind
  name: string
  url: string
  secret: string
  username: string
  verify_tls: boolean
  timeout_s: number | null
  path_mappings: PathMapping[]
  enabled: boolean
}

function SourceForm({ cfg, source, onClose, onSaved }: { cfg: Config; source: Source | null; onClose: () => void; onSaved: (s: Source) => void }) {
  const secretSaved = source ? (source as unknown as Record<string, string | null>)[cfg.secretKey] === MASK : false
  const [f, setF] = useState<FormState>(() => ({
    kind: source?.kind ?? cfg.kinds[0].value,
    name: source?.name ?? '',
    url: source?.url ?? '',
    secret: secretSaved ? MASK : '',
    username: (source as Client | null)?.username ?? '',
    verify_tls: source?.verify_tls ?? true,
    timeout_s: source?.timeout_s ?? cfg.timeoutDefault,
    path_mappings: (source as MediaServer | null)?.path_mappings?.map((m) => ({ server_prefix: m.server_prefix, arr_prefix: m.arr_prefix })) ?? [],
    enabled: source?.enabled ?? true,
  }))
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState<'save' | 'test' | null>(null)
  const [test, setTest] = useState<TestResult | null>(null)
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => {
    setF((x) => ({ ...x, [k]: v }))
    setTest(null)
  }
  const kindInfo = cfg.kinds.find((k) => k.value === f.kind)!
  const withUser = cfg.hasUsername(f.kind)

  const validate = (): boolean => {
    const e: Record<string, string> = {}
    if (!f.name.trim()) e.name = 'Enter a name.'
    if (!/^https?:\/\/.+/.test(f.url.trim())) e.url = 'Enter a URL starting with http:// or https://'
    if (cfg.secretRequired && !f.secret) e[cfg.secretKey] = `Enter the ${secretNoun(cfg)}.`
    // The server refuses to reuse a saved secret for a different scheme/host/port (secret_required).
    if (source && needsSecretAgain(source.url, f.url, f.secret, secretSaved))
      e[cfg.secretKey] = `The URL now points somewhere else: enter the ${secretNoun(cfg)} again.`
    if (f.timeout_s === null || f.timeout_s < 1 || f.timeout_s > cfg.timeoutMax) e.timeout_s = `Between 1 and ${cfg.timeoutMax} seconds.`
    if (cfg.pathMappings) {
      const pm = validateMappings(f.path_mappings)
      if (pm) e.path_mappings = pm
    }
    setErrors(e)
    return Object.keys(e).length === 0
  }

  const full = () => {
    const b: Record<string, unknown> = {
      kind: f.kind,
      name: f.name.trim(),
      url: f.url.trim().replace(/\/+$/, ''),
      verify_tls: f.verify_tls,
      timeout_s: f.timeout_s,
      enabled: f.enabled,
      [cfg.secretKey]: f.secret === '' && !cfg.secretRequired ? null : f.secret,
    }
    if (cfg.pathMappings) b.path_mappings = cleanMappings(f.path_mappings)
    if (withUser) b.username = f.username.trim() || null
    return b
  }

  const handleErr = (e: unknown) => {
    const ae = e as ApiError
    const fe = ae instanceof ApiError ? ae.fieldErrors() : {}
    if (Object.keys(fe).length) setErrors(fe)
    else setFormError(ae.code === 'conflict' ? `Another ${cfg.noun} already uses this name.` : ae.message)
  }

  const doTest = async () => {
    setFormError(null)
    if (!validate()) return
    setBusy('test')
    try {
      setTest(await cfg.test({ ...full(), id: source?.id ?? null }))
    } catch (e) {
      handleErr(e)
    } finally {
      setBusy(null)
    }
  }

  const save = async () => {
    setFormError(null)
    if (!validate()) return
    setBusy('save')
    try {
      if (!source) {
        onSaved(await cfg.create(full()))
      } else {
        // PATCH only changed fields; an untouched secret is omitted (= unchanged).
        const patch = buildPatch(source as unknown as Record<string, unknown>, full(), cfg.secretKey, secretSaved)
        onSaved(Object.keys(patch).length ? await cfg.update(source.id, patch) : source)
      }
    } catch (e) {
      handleErr(e)
    } finally {
      setBusy(null)
    }
  }

  return (
    <Modal
      title={source ? `Edit ${source.name}` : `Add ${cfg.noun}`}
      onClose={onClose}
      onSubmit={() => void save()}
      busy={busy !== null}
      footer={
        <>
          <div className="left">
            <button type="button" className="btn" onClick={() => void doTest()} disabled={busy !== null}>
              {busy === 'test' ? <Spinner small /> : <Icon name="plug" size={16} />} Test
            </button>
          </div>
          <button type="button" className="btn" onClick={onClose} disabled={busy !== null}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={busy !== null}>
            {busy === 'save' && <Spinner small />} Save
          </button>
        </>
      }
    >
      <div className="form">
        {formError && <Callout tone="danger">{formError}</Callout>}
        {test && (
          <Callout tone={test.ok ? 'ok' : 'danger'} title={test.ok ? 'Connection OK.' : 'Connection failed.'}>
            {test.message}
            {test.version && !test.message.includes(test.version) ? ` (version ${test.version})` : ''}
          </Callout>
        )}
        <div className="form-row">
          <SelectField label="Type" value={f.kind} onValue={(v) => set('kind', v)} options={cfg.kinds.map((k) => ({ value: k.value, label: k.label }))} disabled={!!source} help={source ? 'The type cannot be changed after saving.' : undefined} />
          <TextField label="Name" value={f.name} onChange={(e) => set('name', e.target.value)} error={errors.name} maxLength={64} placeholder={kindInfo.label} required />
        </div>
        <TextField label="URL" type="url" value={f.url} onChange={(e) => set('url', e.target.value)} error={errors.url} maxLength={512} placeholder={kindInfo.url} help="Base URL as you open it in a browser, including any URL base." spellCheck={false} autoCapitalize="none" required />
        <div className={withUser ? 'form-row' : undefined}>
          {withUser && <TextField label="Username" value={f.username} onChange={(e) => set('username', e.target.value)} error={errors.username} maxLength={255} autoComplete="off" autoCapitalize="none" />}
          <SecretField
            label={cfg.secretLabel}
            value={f.secret}
            onValue={(v) => set('secret', v)}
            isSet={secretSaved}
            allowClear={!cfg.secretRequired}
            error={errors[cfg.secretKey]}
            help={!secretSaved ? SECRET_HELP[cfg.secretKey]?.(kindInfo.label) : undefined}
          />
        </div>
        <div className="form-row">
          <NumberField label="Timeout (seconds)" value={f.timeout_s} onValue={(v) => set('timeout_s', v)} error={errors.timeout_s} min={1} max={cfg.timeoutMax} step={1} help={cfg.pathMappings ? 'Large libraries take a while to list.' : undefined} />
          <div className="field">
            <span className="field-label">Options</span>
            <CheckField label="Verify TLS certificate" checked={f.verify_tls} onChange={(v) => set('verify_tls', v)} />
            {!f.verify_tls && f.url.trim().toLowerCase().startsWith('https://') && (
              <span className="small text-warn" role="note">
                Without certificate checks, the {secretNoun(cfg)} is sent to whoever answers at this address. Only turn this off for a self-signed certificate on your own network.
              </span>
            )}
            <CheckField label="Enabled" help="Disabled sources are ignored by scans." checked={f.enabled} onChange={(v) => set('enabled', v)} />
          </div>
        </div>
        {cfg.pathMappings && <PathMappingsField rows={f.path_mappings} onRows={(r) => set('path_mappings', r)} error={errors.path_mappings} />}
      </div>
    </Modal>
  )
}

/** Download clients only: file-list indexing progress (SPEC 4.4). */
function IndexingNotice({ items }: { items: Source[] }) {
  const clients = items.filter((s): s is Client => 'file_lists_total' in s && s.enabled)
  const pending = clients.filter((c) => c.file_lists_total > 0 && c.file_lists_indexed < c.file_lists_total)
  if (pending.length === 0) return null
  return (
    <div className="panel-callout">
      <Callout tone="info" title="Indexing file lists.">
        {pending.map((c) => (
          <div key={c.id}>{indexingText(c.name, c.file_lists_indexed, c.file_lists_total)}</div>
        ))}
        {clients.length > 1 && <div className="small muted mt">{INDEXING_MULTI_CLIENT_NOTE}</div>}
      </Callout>
    </div>
  )
}

function IndexingLine({ c }: { c: Client }) {
  if (c.file_lists_total === 0) return null
  if (c.file_lists_indexed >= c.file_lists_total) return <div className="small muted">File lists indexed</div>
  return (
    <div className="small text-info indexing">
      <progress max={c.file_lists_total} value={c.file_lists_indexed} aria-label={`File lists indexed for ${c.name}`} />
      Indexing file lists: {formatCount(c.file_lists_indexed)} of {formatCount(c.file_lists_total)}
    </div>
  )
}
