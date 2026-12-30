import { useState } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { CrossSeedPolicy, Exclusion, Rule, RuleAction, SeedRequirement, Settings } from '../api/types'
import { CheckField, DurationField, NumberField, SelectField, TagListField, TextField } from '../components/fields'
import { useFeedback } from '../lib/ctx'
import { Icon } from '../components/Icon'
import { Modal } from '../components/Modal'
import { Badge, Callout, Empty, PageHead, Panel, QueryView, Spinner } from '../components/ui'
import { formatHours } from '../lib/format'
import { ACTION_LABEL, ACTION_TONE, CLEAN_CROSS_SEEDS_HELP, CLEAN_CROSS_SEEDS_LABEL, HARDLINKS_LABEL, HARDLINKS_WARNING, seedSummary } from '../lib/labels'
import { useApi } from '../lib/useApi'
import { UnregisteredSettings } from './Unregistered'


export function RulesPage() {
  const q = useApi(() => api.rules.list(), [])
  const { confirm, toast } = useFeedback()
  const [editing, setEditing] = useState<Rule | 'new' | null>(null)

  const remove = async (r: Rule) => {
    const ok = await confirm({
      title: `Delete rule "${r.name}"?`,
      body: <p>Torrents on {r.tracker_patterns.join(', ') || 'these trackers'} will fall back to the next matching rule or the default rule on the next run.</p>,
      confirmLabel: 'Delete rule',
      danger: true,
    })
    if (!ok) return
    try {
      await api.rules.remove(r.id)
      toast(`Rule "${r.name}" deleted`)
      q.reload()
    } catch (e) {
      toast((e as Error).message, 'danger')
    }
  }

  const toggle = async (r: Rule) => {
    try {
      await api.rules.update(r.id, { enabled: !r.enabled })
      q.reload()
    } catch (e) {
      toast((e as Error).message, 'danger')
    }
  }

  return (
    <>
      <PageHead title="Rules" sub="Safety rules are matched by tracker host, in priority order (lowest first). Torrents on no matching tracker use the default rule.">
        <button type="button" className="btn primary" onClick={() => setEditing('new')}>
          <Icon name="plus" size={16} /> Add rule
        </button>
      </PageHead>
      <QueryView q={q}>
        {(rules) => (
          <Panel bodyless title="Tracker rules">
            {rules.length === 0 ? (
              <Empty icon="rules" title="No rules">The server returned no rules; the default rule should always exist.</Empty>
            ) : (
              <div className="table-wrap">
                <table className="table cards">
                  <thead>
                    <tr>
                      <th scope="col" className="num">Priority</th>
                      <th scope="col">Rule</th>
                      <th scope="col">Seed requirement</th>
                      <th scope="col">Grace</th>
                      <th scope="col">Action</th>
                      <th scope="col">Enabled</th>
                      <th scope="col" className="actions">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {rules.map((r) => (
                      <tr key={r.id} style={r.enabled ? undefined : { opacity: 0.65 }}>
                        <td data-label="Priority" className="num">
                          {r.is_default ? '-' : r.priority}
                        </td>
                        <td className="primary-cell name">
                          {r.name} {r.is_default && <Badge tone="info">Default</Badge>}
                          <span className="secondary mono">{r.is_default ? 'Every tracker not matched above' : r.tracker_patterns.join(', ')}</span>
                        </td>
                        <td data-label="Seed requirement">
                          {seedSummary(r)}
                          {r.rare_max_seeders != null && <div className="small muted">{r.rare_max_seeders === 0 ? 'Rare: never asks' : `Rare: ${r.rare_max_seeders} seeders or fewer`}</div>}
                        </td>
                        <td data-label="Grace" className="nowrap">
                          {formatHours(r.grace_hours)}
                        </td>
                        <td data-label="Action">
                          <Badge tone={ACTION_TONE[r.action]}>{ACTION_LABEL[r.action]}</Badge>
                          {r.action === 'tag' && r.action_tag && <span className="mono small"> {r.action_tag}</span>}
                        </td>
                        <td data-label="Enabled">
                          {r.is_default ? (
                            <span className="muted small">Always</span>
                          ) : (
                            <input type="checkbox" checked={r.enabled} onChange={() => void toggle(r)} aria-label={`${r.enabled ? 'Disable' : 'Enable'} rule ${r.name}`} />
                          )}
                        </td>
                        <td className="actions">
                          <div className="btn-row">
                            <button type="button" className="btn sm" onClick={() => setEditing(r)}>
                              <Icon name="edit" size={14} /> Edit
                            </button>
                            {!r.is_default && (
                              <button type="button" className="btn sm icon" onClick={() => void remove(r)} aria-label={`Delete rule ${r.name}`} title="Delete">
                                <Icon name="trash" size={14} />
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        )}
      </QueryView>
      <div className="grid-2">
        <GlobalSafety />
        <div>
          <UnregisteredSettings />
          <Exclusions />
        </div>
      </div>
      {editing && (
        <RuleForm
          rule={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(r) => {
            setEditing(null)
            toast(`Rule "${r.name}" saved`)
            q.reload()
          }}
        />
      )}
    </>
  )
}

interface RuleState {
  name: string
  priority: number | null
  tracker_patterns: string[]
  min_seed_time_hours: number | null
  min_ratio: number | null
  seed_requirement: SeedRequirement
  grace_hours: number | null
  action: RuleAction
  action_tag: string
  enabled: boolean
  rare: 'global' | 'own' | 'never'
  rareOwn: number | null
}

const HOST_RE = /^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/

function RuleForm({ rule, onClose, onSaved }: { rule: Rule | null; onClose: () => void; onSaved: (r: Rule) => void }) {
  const isDefault = rule?.is_default ?? false
  const [f, setF] = useState<RuleState>(() => ({
    name: rule?.name ?? '',
    priority: rule?.priority ?? 100,
    tracker_patterns: rule?.tracker_patterns ?? [],
    min_seed_time_hours: rule ? rule.min_seed_time_hours : 336,
    min_ratio: rule ? rule.min_ratio : 1,
    seed_requirement: rule?.seed_requirement ?? 'all',
    grace_hours: rule?.grace_hours ?? 96,
    action: rule?.action ?? 'remove_with_data',
    action_tag: rule?.action_tag ?? '',
    enabled: rule?.enabled ?? true,
    rare: rule?.rare_max_seeders == null ? 'global' : rule.rare_max_seeders === 0 ? 'never' : 'own',
    rareOwn: rule?.rare_max_seeders || 3,
  }))
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const set = <K extends keyof RuleState>(k: K, v: RuleState[K]) => setF((x) => ({ ...x, [k]: v }))

  const save = async () => {
    const e: Record<string, string> = {}
    if (!f.name.trim()) e.name = 'Enter a name.'
    if (!isDefault) {
      if (f.priority === null || f.priority < 0 || f.priority > 10000) e.priority = 'Between 0 and 10000.'
      if (!f.tracker_patterns.length) e.tracker_patterns = 'Add at least one tracker host (the default rule covers everything else).'
      const bad = f.tracker_patterns.find((p) => !HOST_RE.test(p))
      if (bad) e.tracker_patterns = `"${bad}" is not a host name. Use e.g. tracker.example.org or *.example.org`
      if (f.tracker_patterns.length > 50) e.tracker_patterns = 'At most 50 patterns.'
    }
    if (f.grace_hours === null || f.grace_hours < 0) e.grace_hours = 'Enter 0 or more.'
    if (f.min_seed_time_hours !== null && f.min_seed_time_hours < 0) e.min_seed_time_hours = 'Enter 0 or more, or leave empty.'
    if (f.min_ratio !== null && f.min_ratio < 0) e.min_ratio = 'Enter 0 or more, or leave empty.'
    if (f.action === 'tag' && !f.action_tag.trim()) e.action_tag = 'The label/tag to add is required for this action.'
    if (f.rare === 'own' && (f.rareOwn === null || !Number.isInteger(f.rareOwn) || f.rareOwn < 1 || f.rareOwn > 1000)) e.rare_max_seeders = 'A whole number from 1 to 1000.'
    setErrors(e)
    if (Object.keys(e).length) return
    const body = {
      name: f.name.trim(),
      min_seed_time_hours: f.min_seed_time_hours,
      min_ratio: f.min_ratio,
      seed_requirement: f.seed_requirement,
      grace_hours: f.grace_hours!,
      action: f.action,
      action_tag: f.action === 'tag' ? f.action_tag.trim() : null,
      rare_max_seeders: f.rare === 'global' ? null : f.rare === 'never' ? 0 : f.rareOwn,
      ...(isDefault ? {} : { priority: f.priority!, tracker_patterns: f.tracker_patterns, enabled: f.enabled }),
    }
    setBusy(true)
    setFormError(null)
    try {
      onSaved(rule ? await api.rules.update(rule.id, body) : await api.rules.create({ ...body, priority: f.priority!, tracker_patterns: f.tracker_patterns, enabled: f.enabled }))
    } catch (err) {
      const ae = err as ApiError
      const fe = ae instanceof ApiError ? ae.fieldErrors() : {}
      if (Object.keys(fe).length) setErrors(fe)
      else setFormError(ae.message)
    } finally {
      setBusy(false)
    }
  }

  const both = f.min_seed_time_hours !== null && f.min_ratio !== null
  return (
    <Modal title={rule ? `Edit rule "${rule.name}"` : 'Add rule'} onClose={onClose} onSubmit={() => void save()} busy={busy} wide footer={
      <>
        <button type="button" className="btn" onClick={onClose} disabled={busy}>Cancel</button>
        <button type="submit" className="btn primary" disabled={busy}>{busy && <Spinner small />} Save</button>
      </>
    }>
      <div className="form">
        {formError && <Callout tone="danger">{formError}</Callout>}
        {isDefault && <Callout tone="info">The default rule applies to every torrent whose trackers match no other rule. It cannot be disabled, deleted or given tracker patterns.</Callout>}
        <div className="form-row">
          <TextField label="Name" value={f.name} onChange={(e) => set('name', e.target.value)} error={errors.name} maxLength={64} required />
          {!isDefault && <NumberField label="Priority" value={f.priority} onValue={(v) => set('priority', v)} error={errors.priority} min={0} max={10000} step={1} help="Lower numbers are checked first." />}
        </div>
        {!isDefault && (
          <TagListField
            label="Tracker hosts"
            values={f.tracker_patterns}
            onValues={(v) => set('tracker_patterns', v)}
            normalize={(s) => s.trim().toLowerCase().replace(/^[a-z]+:\/\//, '').replace(/[:/].*$/, '')}
            error={errors.tracker_patterns}
            placeholder="tracker.example.org"
            help="Press Enter after each. example.org also matches its subdomains; *.example.org matches only subdomains. Pasted announce URLs are reduced to the host (passkeys are dropped)."
          />
        )}
        <h3 className="section-title">Seeding requirement</h3>
        <div className="form-row">
          <DurationField label="Minimum seed time" hours={f.min_seed_time_hours} onHours={(v) => set('min_seed_time_hours', v)} error={errors.min_seed_time_hours} allowEmpty help="Leave empty for no seed-time requirement." />
          <NumberField label="Minimum ratio" value={f.min_ratio} onValue={(v) => set('min_ratio', v)} error={errors.min_ratio} allowEmpty min={0} step={0.1} help="Leave empty for no ratio requirement." />
        </div>
        <fieldset className="field" style={{ border: 0, padding: 0, margin: 0 }} disabled={!both}>
          <legend className="field-label" style={{ marginBottom: 6 }}>When both are set</legend>
          <div className="radio-cards" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))' }}>
            <label className="radio-card">
              <input type="radio" name="req" checked={f.seed_requirement === 'all'} onChange={() => set('seed_requirement', 'all')} />
              <span>
                <span className="title">Both must be met</span>
                <span className="help">Seed time and ratio (safest for private trackers).</span>
              </span>
            </label>
            <label className="radio-card">
              <input type="radio" name="req" checked={f.seed_requirement === 'any'} onChange={() => set('seed_requirement', 'any')} />
              <span>
                <span className="title">Either is enough</span>
                <span className="help">Seed time or ratio, whichever comes first.</span>
              </span>
            </label>
          </div>
        </fieldset>
        <DurationField label="Grace period" hours={f.grace_hours} onHours={(v) => set('grace_hours', v)} error={errors.grace_hours} help="Counted from the moment the torrent was superseded (the replacement was imported), not from its grab date." />
        <h3 className="section-title">Action</h3>
        <div className="form-row">
          <SelectField label="When eligible" value={f.action} onValue={(v) => set('action', v)} options={(Object.keys(ACTION_LABEL) as RuleAction[]).map((a) => ({ value: a, label: ACTION_LABEL[a] }))} error={errors.action} />
          {f.action === 'tag' && <TextField label="Label / tag to add" value={f.action_tag} onChange={(e) => set('action_tag', e.target.value)} error={errors.action_tag} maxLength={64} placeholder="arrjanitor-superseded" />}
        </div>
        {f.action === 'remove_with_data' && (
          <Callout tone="warn">This action deletes the torrent's files from disk. If another torrent in the same client shares the data (cross-seed), the cross-seed policy below applies instead.</Callout>
        )}
        {(f.action === 'remove_with_data' || f.action === 'remove_keep_data') && (
          <>
            <h3 className="section-title">Rare torrents</h3>
            <div className="form-row">
              <SelectField
                label="Ask before removing a rare torrent"
                value={f.rare}
                onValue={(v) => set('rare', v)}
                options={[
                  { value: 'global', label: 'As set for all rules' },
                  { value: 'own', label: 'Own number for this rule' },
                  { value: 'never', label: 'Never ask' },
                ]}
              />
              {f.rare === 'own' && <NumberField label="Rare at this many seeders or fewer" value={f.rareOwn} onValue={(v) => set('rareOwn', v)} error={errors.rare_max_seeders} min={1} max={1000} step={1} help="Including you." />}
            </div>
          </>
        )}
        {!isDefault && <CheckField label="Enabled" checked={f.enabled} onChange={(v) => set('enabled', v)} />}
      </div>
    </Modal>
  )
}

function GlobalSafety() {
  const q = useApi(() => api.settings.get(), [])
  return (
    <Panel title="Global safety">
      <QueryView q={q}>{(s) => <GlobalSafetyForm s={s} onSaved={q.reload} />}</QueryView>
    </Panel>
  )
}

function GlobalSafetyForm({ s, onSaved }: { s: Settings; onSaved: () => void }) {
  const { toast, confirm } = useFeedback()
  const [cap, setCap] = useState<number | null>(s.max_actions_per_run)
  const [policy, setPolicy] = useState<CrossSeedPolicy>(s.cross_seed_policy)
  const [hard, setHard] = useState(s.cross_seeds_use_hardlinks)
  const [cleanX, setCleanX] = useState(s.clean_cross_seeds)
  const [rare, setRare] = useState(s.protect_rare)
  const [rareMax, setRareMax] = useState<number | null>(s.rare_max_seeders)
  const [rareErr, setRareErr] = useState<string | undefined>()
  const [err, setErr] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const dirty = rare !== s.protect_rare || rareMax !== s.rare_max_seeders || cap !== s.max_actions_per_run || policy !== s.cross_seed_policy || hard !== s.cross_seeds_use_hardlinks || cleanX !== s.clean_cross_seeds
  const toggleHard = async (v: boolean) => {
    if (v) {
      const ok = await confirm({
        title: 'Delete data of possible linked copies?',
        body: (
          <>
            <p>{HARDLINKS_WARNING}</p>
            <p>When on, a superseded torrent's data is deleted even if another torrent in the same client has the same files in another folder. If that other torrent is a hardlink, the space is not freed until it is removed too.</p>
            <p>Takes effect at the next scan. Approved candidates whose data would then be deleted go back to Pending approval; nothing is deleted until you approve them again.</p>
          </>
        ),
        confirmLabel: 'They are hardlinks or copies',
        danger: true,
      })
      if (!ok) return
    }
    setHard(v)
  }
  const save = async () => {
    if (cap === null || cap < 0 || cap > 1000 || !Number.isInteger(cap)) return setErr('A whole number from 0 to 1000.')
    setErr(undefined)
    if (rareMax === null || !Number.isInteger(rareMax) || rareMax < 1 || rareMax > 1000) return setRareErr('A whole number from 1 to 1000.')
    setRareErr(undefined)
    setBusy(true)
    try {
      await api.settings.update({ protect_rare: rare, rare_max_seeders: rareMax, max_actions_per_run: cap, cross_seed_policy: policy, cross_seeds_use_hardlinks: hard, clean_cross_seeds: cleanX })
      toast(
        hard && !s.cross_seeds_use_hardlinks
          ? 'Saved. From the next scan, approved candidates whose data would now be deleted need approval again.'
          : 'Safety settings saved',
      )
      onSaved()
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="form" onSubmit={(e) => { e.preventDefault(); void save() }} noValidate>
      <NumberField label="Maximum actions per run" value={cap} onValue={setCap} error={err} min={0} max={1000} step={1} help="Caps removals/pauses/tags in one run; the rest wait for the next run. 0 means no actions at all." />
      <SelectField
        label="Cross-seeded data"
        value={policy}
        onValue={setPolicy}
        options={[
          { value: 'remove_torrent_only', label: 'Remove the torrent only, keep the shared data' },
          { value: 'skip', label: 'Skip the torrent entirely' },
        ]}
        help="Applies when another torrent in the same client uses the same files. Data is never deleted out from under it."
      />
      <CheckField
        label={HARDLINKS_LABEL}
        checked={hard}
        onChange={(v) => void toggleHard(v)}
        help={
          hard
            ? 'On: if another torrent in the same client has the same files in another folder, the data is deleted. Space may not be freed while that torrent still holds the files (hardlink).'
            : 'Off (safer): if another torrent in the same client has the same files in another folder, the data is kept in case it is a symlinked copy. Only the torrent is removed.'
        }
      />
      {hard && <Callout tone="warn">{HARDLINKS_WARNING}</Callout>}
      <CheckField label={CLEAN_CROSS_SEEDS_LABEL} checked={cleanX} onChange={setCleanX} help={CLEAN_CROSS_SEEDS_HELP} />
      <CheckField label="Protect rare torrents" checked={rare} onChange={setRare} help="Asks you before it removes a superseded torrent that hardly anyone seeds, in automatic mode, too. The number comes from the tracker and includes you. Torrents with an unknown number count as rare. A rule can have its own number." />
      {rare && <NumberField label="Rare at this many seeders or fewer" value={rareMax} onValue={setRareMax} error={rareErr} min={1} max={1000} step={1} help="Including you: 1 means that you are the only one." />}
      <div>
        <button type="submit" className="btn primary" disabled={!dirty || busy}>
          {busy && <Spinner small />} Save
        </button>
      </div>
    </form>
  )
}

function Exclusions() {
  const q = useApi(() => api.exclusions.list(), [])
  const { confirm, toast } = useFeedback()
  const [value, setValue] = useState('')
  const [note, setNote] = useState('')
  const [err, setErr] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)

  const add = async () => {
    const v = value.trim()
    if (!v) return setErr('Enter a label, category or tag.')
    setErr(undefined)
    setBusy(true)
    try {
      await api.exclusions.create({ kind: 'label', value: v, note: note.trim() || null })
      setValue('')
      setNote('')
      q.reload()
    } catch (e) {
      const ae = e as ApiError
      setErr(ae.code === 'conflict' ? 'That label is already excluded.' : ae.message)
    } finally {
      setBusy(false)
    }
  }
  const remove = async (x: Exclusion) => {
    const ok = await confirm({
      title: 'Remove exclusion?',
      body: <p>Torrents with {x.kind === 'label' ? `label "${x.value}"` : `hash ${x.value}`} can become candidates again on the next run.</p>,
      confirmLabel: 'Remove exclusion',
      danger: true,
    })
    if (!ok) return
    try {
      await api.exclusions.remove(x.id)
      toast('Exclusion removed')
      q.reload()
    } catch (e) {
      toast((e as Error).message, 'danger')
    }
  }

  return (
    <Panel title="Exclusions">
      <p className="muted small">Torrents with an excluded label, category or tag are never acted on. Hash exclusions are added from the Candidates screen.</p>
      <form className="filters" onSubmit={(e) => { e.preventDefault(); void add() }} noValidate>
        <div className="grow">
          <TextField label="Label / category / tag" value={value} onChange={(e) => setValue(e.target.value)} error={err} maxLength={255} placeholder="keep" autoCapitalize="none" />
        </div>
        <div className="grow">
          <TextField label="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} maxLength={255} />
        </div>
        <button type="submit" className="btn" disabled={busy} style={{ marginBottom: err ? 22 : 0 }}>
          <Icon name="plus" size={16} /> Add
        </button>
      </form>
      <QueryView q={q}>
        {(items) =>
          items.length === 0 ? (
            <p className="muted small">No exclusions.</p>
          ) : (
            <table className="table">
              <tbody>
                {items.map((x) => (
                  <tr key={x.id}>
                    <td style={{ width: 70 }}>
                      <Badge tone={x.kind === 'hash' ? 'muted' : 'info'}>{x.kind}</Badge>
                    </td>
                    <td className="mono" style={{ overflowWrap: 'anywhere' }}>
                      {x.value}
                      {x.note && <div className="muted small" style={{ fontFamily: 'inherit' }}>{x.note}</div>}
                    </td>
                    <td className="actions">
                      <button type="button" className="btn sm icon" onClick={() => void remove(x)} aria-label={`Remove exclusion ${x.value}`} title="Remove">
                        <Icon name="trash" size={14} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        }
      </QueryView>
    </Panel>
  )
}
