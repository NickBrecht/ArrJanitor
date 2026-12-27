// App-wide confirmation dialog and toasts.
import { useCallback, useRef, useState, type ReactNode } from 'react'
import { FeedbackContext, type ConfirmOptions, type FeedbackCtx, type ToastTone } from '../lib/ctx'
import { Icon } from './Icon'
import { Modal } from './Modal'

type ConfirmFn = FeedbackCtx['confirm']
interface ToastItem {
  id: number
  tone: ToastTone
  text: string
}

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState<(ConfirmOptions & { resolve: (v: boolean) => void }) | null>(null)
  const [ack, setAck] = useState(false)
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const nextId = useRef(1)

  const confirm = useCallback<ConfirmFn>(
    (o) =>
      new Promise<boolean>((resolve) => {
        setAck(false)
        setPending({ ...o, resolve })
      }),
    [],
  )
  const finish = (v: boolean) => {
    pending?.resolve(v)
    setPending(null)
  }
  const toast = useCallback((text: string, tone: ToastTone = 'ok') => {
    const id = nextId.current++
    setToasts((t) => [...t, { id, tone, text }])
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), tone === 'danger' ? 9000 : 5000)
  }, [])

  return (
    <FeedbackContext.Provider value={{ confirm, toast }}>
      {children}
      {pending && (
        <Modal
          title={pending.title}
          onClose={() => finish(false)}
          onSubmit={() => (!pending.acknowledge || ack) && finish(true)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => finish(false)} data-autofocus={pending.danger && !pending.acknowledge ? true : undefined}>
                Cancel
              </button>
              <button type="submit" className={`btn ${pending.danger ? 'danger' : 'primary'}`} disabled={!!pending.acknowledge && !ack} data-autofocus={!pending.acknowledge && !pending.danger ? true : undefined}>
                {pending.confirmLabel ?? 'Confirm'}
              </button>
            </>
          }
        >
          <div className="stack">
            {pending.body}
            {pending.acknowledge && (
              <label className="check-field">
                <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} data-autofocus />
                <span>{pending.acknowledge}</span>
              </label>
            )}
          </div>
        </Modal>
      )}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.tone}`}>
            <span className="msg">{t.text}</span>
            <button type="button" className="btn ghost sm icon" aria-label="Dismiss" onClick={() => setToasts((x) => x.filter((y) => y.id !== t.id))}>
              <Icon name="close" size={14} />
            </button>
          </div>
        ))}
      </div>
    </FeedbackContext.Provider>
  )
}

