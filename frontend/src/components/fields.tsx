import { useId, useState, type InputHTMLAttributes, type KeyboardEvent, type ReactNode } from 'react'
import { MASK } from '../api/types'
import { secretInputValue } from '../lib/secrets'
import { Icon } from './Icon'

interface FieldProps {
  label: ReactNode
  help?: ReactNode
  error?: string
}

function describedBy(id: string, help?: ReactNode, error?: string) {
  return [help ? `${id}-help` : '', error ? `${id}-err` : ''].filter(Boolean).join(' ') || undefined
}

function FieldShell({ id, label, help, error, children }: FieldProps & { id: string; children: ReactNode }) {
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children}
      {help && (
        <span className="help" id={`${id}-help`}>
          {help}
        </span>
      )}
      {error && (
        <span className="error" id={`${id}-err`}>
          {error}
        </span>
      )}
    </div>
  )
}

export function TextField({ label, help, error, ...input }: FieldProps & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  return (
    <FieldShell id={id} label={label} help={help} error={error}>
      <input id={id} type="text" aria-invalid={error ? true : undefined} aria-describedby={describedBy(id, help, error)} {...input} />
    </FieldShell>
  )
}

export function NumberField({
  label,
  help,
  error,
  value,
  onValue,
  allowEmpty,
  ...input
}: FieldProps & Omit<InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange'> & { value: number | null; onValue: (v: number | null) => void; allowEmpty?: boolean }) {
  const id = useId()
  const [text, setText] = useState(value === null ? '' : String(value))
  const [lastValue, setLastValue] = useState(value)
  if (value !== lastValue) {
    setLastValue(value)
    if (Number(text) !== value) setText(value === null ? '' : String(value))
  }
  return (
    <FieldShell id={id} label={label} help={help} error={error}>
      <input
        id={id}
        type="number"
        inputMode="decimal"
        value={text}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(id, help, error)}
        placeholder={allowEmpty ? 'Not required' : undefined}
        onChange={(e) => {
          setText(e.target.value)
          const t = e.target.value.trim()
          if (t === '') onValue(null)
          else if (!Number.isNaN(Number(t))) onValue(Number(t))
        }}
        {...input}
      />
    </FieldShell>
  )
}

export function SelectField<V extends string>({
  label,
  help,
  error,
  value,
  onValue,
  options,
  disabled,
}: FieldProps & { value: V; onValue: (v: V) => void; options: { value: V; label: string }[]; disabled?: boolean }) {
  const id = useId()
  return (
    <FieldShell id={id} label={label} help={help} error={error}>
      <select id={id} value={value} disabled={disabled} aria-describedby={describedBy(id, help, error)} onChange={(e) => onValue(e.target.value as V)}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </FieldShell>
  )
}

export function CheckField({ label, help, checked, onChange, disabled }: { label: ReactNode; help?: ReactNode; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <label className="check-field">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>
        {label}
        {help && <span className="help muted small">{help}</span>}
      </span>
    </label>
  )
}

/**
 * Secret input. When editing a saved object the API returns MASK; the field starts empty with a
 * "saved, leave blank to keep" placeholder, and an untouched field is sent as MASK (= unchanged).
 */
export function SecretField({
  label,
  help,
  error,
  value,
  onValue,
  isSet,
  allowClear,
  autoComplete = 'off',
}: FieldProps & { value: string; onValue: (v: string) => void; isSet: boolean; allowClear?: boolean; autoComplete?: string }) {
  const id = useId()
  const [show, setShow] = useState(false)
  const keeping = isSet && value === MASK
  const helpText = isSet && value === '' ? 'The saved value will be removed when you save.' : (help ?? (isSet ? 'Saved. Leave blank to keep the current value.' : undefined))
  return (
    <FieldShell id={id} label={label} help={helpText} error={error}>
      <div className="input-group">
        <input
          id={id}
          type={show ? 'text' : 'password'}
          value={keeping ? '' : value}
          placeholder={keeping ? '•••••••• (saved)' : ''}
          autoComplete={autoComplete}
          spellCheck={false}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(id, helpText, error)}
          onChange={(e) => onValue(secretInputValue(e.target.value, isSet))}
        />
        <button type="button" className="btn icon" onClick={() => setShow((s) => !s)} aria-label={show ? 'Hide value' : 'Show value'} aria-pressed={show}>
          <Icon name={show ? 'eyeOff' : 'eye'} size={16} />
        </button>
        {allowClear && isSet && (
          <button type="button" className="btn" onClick={() => onValue('')} title="Remove the saved value">
            Clear
          </button>
        )}
      </div>
    </FieldShell>
  )
}

/** List of short strings (tracker host patterns). Enter or comma adds; Backspace on empty removes last. */
export function TagListField({ label, help, error, values, onValues, placeholder, normalize = (s) => s }: FieldProps & { values: string[]; onValues: (v: string[]) => void; placeholder?: string; normalize?: (s: string) => string }) {
  const id = useId()
  const [draft, setDraft] = useState('')
  const add = (raw: string) => {
    const parts = raw.split(/[\s,]+/).map(normalize).filter(Boolean)
    if (!parts.length) return
    onValues([...values, ...parts.filter((p) => !values.includes(p))])
    setDraft('')
  }
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault()
      add(draft)
    } else if (e.key === 'Backspace' && !draft && values.length) {
      onValues(values.slice(0, -1))
    }
  }
  return (
    <FieldShell id={id} label={label} help={help} error={error}>
      <div className="tag-input">
        {values.map((v) => (
          <span key={v} className="tag">
            {v}
            <button type="button" aria-label={`Remove ${v}`} onClick={() => onValues(values.filter((x) => x !== v))}>
              ×
            </button>
          </span>
        ))}
        <input
          id={id}
          type="text"
          value={draft}
          placeholder={values.length ? '' : placeholder}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(id, help, error)}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKey}
          onBlur={() => add(draft)}
          spellCheck={false}
          autoCapitalize="none"
        />
      </div>
    </FieldShell>
  )
}

/** Duration stored in hours, edited as hours or days. */
export function DurationField({ label, help, error, hours, onHours, allowEmpty }: FieldProps & { hours: number | null; onHours: (h: number | null) => void; allowEmpty?: boolean }) {
  const id = useId()
  const [unit, setUnit] = useState<'h' | 'd'>(() => (hours !== null && hours >= 24 && hours % 24 === 0 ? 'd' : 'h'))
  const shown = hours === null ? null : unit === 'd' ? +(hours / 24).toFixed(3) : hours
  const [text, setText] = useState(shown === null ? '' : String(shown))
  const [lastShown, setLastShown] = useState(shown)
  if (shown !== lastShown) {
    setLastShown(shown)
    if (Number(text) !== shown || text === '') setText(shown === null ? '' : String(shown))
  }
  return (
    <FieldShell id={id} label={label} help={help} error={error}>
      <div className="input-group">
        <input
          id={id}
          type="number"
          inputMode="decimal"
          min={0}
          step="any"
          value={text}
          placeholder={allowEmpty ? 'Not required' : undefined}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(id, help, error)}
          onChange={(e) => {
            setText(e.target.value)
            const t = e.target.value.trim()
            if (t === '') onHours(null)
            else if (!Number.isNaN(Number(t))) onHours(unit === 'd' ? Number(t) * 24 : Number(t))
          }}
        />
        <select aria-label={`${typeof label === 'string' ? label : 'Duration'} unit`} value={unit} onChange={(e) => setUnit(e.target.value as 'h' | 'd')} style={{ width: 'auto' }}>
          <option value="h">hours</option>
          <option value="d">days</option>
        </select>
      </div>
    </FieldShell>
  )
}
