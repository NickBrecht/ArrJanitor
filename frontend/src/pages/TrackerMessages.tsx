// SPEC 5.7 U3: what the trackers say, and what the owner decided each message means.
import { useState } from 'react'
import type { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { MessageMark, MessageMeaning, TrackerMessage } from '../api/types'
import { Modal } from '../components/Modal'
import { Badge, Callout, Empty, Panel, QueryView, Spinner } from '../components/ui'
import { useFeedback } from '../lib/ctx'
import { formatDate, plural } from '../lib/format'
import { affected, CLASS_LABEL, groupMessages, undecided, type MessageGroup } from '../lib/unregistered'
import { useUncheckable } from '../lib/uncheckable'
import { useApi } from '../lib/useApi'
import { TrackerHolds, TrackerTable } from './Unregistered'

const MEANING_LABEL: Record<MessageMeaning, string> = { removed: 'Means removed', ignore: 'Ignore' }
const hostLabel = (h: string | null) => h ?? 'unknown tracker'

export function TrackersView() {
  const blind = useUncheckable(true)
  const settings = useApi(() => api.settings.get(), [])
  const q = useApi(async () => {
    const [trackers, messages, marks] = await Promise.all([api.unregistered.trackers(), api.unregistered.messages(), api.unregistered.marks()])
    return { trackers, messages, marks }
  }, [])
  return <QueryView q={q} loadingLabel="Loading trackers…">{(d) => (
        <>
          <TrackerHolds trackers={d.trackers} onChanged={q.reload} />
          <TrackerTable trackers={d.trackers} blind={blind} settings={settings.data ?? null} />
          <MessageLists messages={d.messages} marks={d.marks} onChanged={q.reload} />
        </>
      )}</QueryView>
}

export function MessageLists({ messages, marks, onChanged }: { messages: TrackerMessage[]; marks: MessageMark[]; onChanged: () => void }) {
  const { toast } = useFeedback()
  const [editing, setEditing] = useState<{ g: MessageGroup; meaning: MessageMeaning } | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const groups = groupMessages(messages)
  const open = groups.filter((g) => undecided(g).length > 0)
  const known = groups.filter((g) => undecided(g).length === 0 && g.hosts.some((h) => h.mark_id === null) && g.builtin !== 'ok')
  const markedCount = (id: number) => messages.filter((m) => m.mark_id === id).reduce((s, m) => s + m.torrents, 0)

  const undo = async (m: MessageMark) => {
    setBusy(m.id)
    try {
      await api.unregistered.unmark(m.id)
      toast('Choice undone. It counts from the next scan.')
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(null)
      onChanged()
    }
  }

  return (
    <>
      <Panel title={`Messages to decide (${open.length})`}>
        <p className="small muted">
          Your trackers sent these messages and ArrJanitor does not know what they mean. Until you decide, they change nothing. Choose "{MEANING_LABEL.removed}" only if the message says that the tracker deleted the torrent.
        </p>
        {open.length === 0 ? (
          <Empty icon="check_circle" title="Nothing to decide" />
        ) : (
          <ul className="message-list">
            {open.map((g) => (
              <MessageRow key={g.key} g={g} onPick={(meaning) => setEditing({ g, meaning })} />
            ))}
          </ul>
        )}
      </Panel>

      {marks.length > 0 && (
        <Panel title="Your choices">
          <ul className="message-list">
            {marks.map((m) => (
              <li key={m.id}>
                <div className="message-text">
                  “{m.message}”
                  <div className="small muted" title={`Chosen ${formatDate(m.created_at)}`}>
                    {m.tracker_host ? `Only ${m.tracker_host}` : 'All trackers'} · {plural(markedCount(m.id), 'torrent')} in the last scan
                  </div>
                </div>
                <div className="message-actions">
                  <Badge tone={m.meaning === 'removed' ? 'warn' : 'muted'}>{MEANING_LABEL[m.meaning]}</Badge>
                  <button type="button" className="btn sm" disabled={busy !== null} onClick={() => void undo(m)}>
                    {busy === m.id && <Spinner small />} Undo
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {known.length > 0 && (
        <Panel title="Messages ArrJanitor knows">
          <ul className="message-list">
            {known.map((g) => (
              <MessageRow key={g.key} g={g} onPick={(meaning) => setEditing({ g, meaning })} />
            ))}
          </ul>
        </Panel>
      )}
      {editing && (
        <MarkDialog
          g={editing.g}
          meaning={editing.meaning}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null)
            onChanged()
          }}
        />
      )}
    </>
  )
}

function MessageRow({ g, onPick }: { g: MessageGroup; onPick: (m: MessageMeaning) => void }) {
  const unknown = g.builtin === 'unknown_error'
  return (
    <li>
      <div className="message-text">
        “{g.message}”
        <div className="small muted">
          {plural(g.torrents, 'torrent')} · {g.hosts.map((h) => (g.hosts.length > 1 ? `${hostLabel(h.host)} (${h.torrents})` : hostLabel(h.host))).join(', ')}
        </div>
      </div>
      <div className="message-actions">
        {!unknown && <Badge tone={g.builtin === 'unregistered' ? 'warn' : 'muted'}>{CLASS_LABEL[g.builtin]}</Badge>}
        {unknown && g.canMarkRemoved && (
          <button type="button" className="btn sm" onClick={() => onPick('removed')}>
            {MEANING_LABEL.removed}
          </button>
        )}
        {(unknown || g.builtin === 'unregistered') && (
          <button type="button" className="btn sm" onClick={() => onPick('ignore')}>
            {MEANING_LABEL.ignore}
          </button>
        )}
      </div>
    </li>
  )
}

/** Choose the scope and see how many torrents it affects before saving. */
export function MarkDialog({ g, meaning, onClose, onSaved }: { g: MessageGroup; meaning: MessageMeaning; onClose: () => void; onSaved: () => void }) {
  const { toast } = useFeedback()
  const named = g.hosts.filter((h): h is typeof h & { host: string } => h.host !== null)
  const [host, setHost] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const n = affected(g, host)
  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.unregistered.mark({ message: g.message, meaning, tracker_host: host })
      toast('Saved. It counts from the next scan.')
      onSaved()
    } catch (e) {
      setError((e as ApiError).message)
      setBusy(false)
    }
  }
  return (
    <Modal
      title={meaning === 'removed' ? 'This message means that the torrent was deleted' : 'Ignore this message'}
      onClose={onClose}
      onSubmit={() => void save()}
      busy={busy}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={busy}>
            {busy && <Spinner small />} Save for {plural(n, 'torrent')}
          </button>
        </>
      }
    >
      <div className="stack">
        {error && <Callout tone="danger">{error}</Callout>}
        <blockquote className="tracker-says">“{g.message}”</blockquote>
        <fieldset className="radio-cards plain-fieldset">
          <legend className="field-label">Where</legend>
          <label className="radio-card">
            <input type="radio" name="scope" checked={host === null} onChange={() => setHost(null)} data-autofocus />
            <span>
              <span className="title">All trackers</span>
              <span className="help">{plural(g.torrents, 'torrent')} now</span>
            </span>
          </label>
          {named.map((h) => (
            <label key={h.host} className="radio-card">
              <input type="radio" name="scope" checked={host === h.host} onChange={() => setHost(h.host)} />
              <span>
                <span className="title">Only {h.host}</span>
                <span className="help">{plural(h.torrents, 'torrent')} now</span>
              </span>
            </label>
          ))}
        </fieldset>
        <p className="m0" aria-live="polite">
          <strong>This affects {plural(n, 'torrent')}.</strong>{' '}
          {meaning === 'removed'
            ? `${n === 1 ? 'It' : 'They'} can appear under Unregistered after the next scan. Nothing is removed without your approval.`
            : `ArrJanitor treats ${n === 1 ? 'it' : 'them'} as if the tracker had said nothing.`}{' '}
          You can undo this choice later, but torrents removed until then stay removed.
        </p>
      </div>
    </Modal>
  )
}
