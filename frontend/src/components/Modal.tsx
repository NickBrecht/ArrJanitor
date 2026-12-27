import { useEffect, useRef, type FormEvent, type ReactNode } from 'react'
import { useLatest } from '../lib/useApi'
import { Icon } from './Icon'

/**
 * Native <dialog> opened with showModal(): focus is trapped, the page behind is inert, Escape closes.
 * Render it only while open (the parent controls mounting).
 */
export function Modal({
  title,
  onClose,
  children,
  footer,
  wide,
  onSubmit,
  busy,
}: {
  title: ReactNode
  onClose: () => void
  children: ReactNode
  footer?: ReactNode
  wide?: boolean
  onSubmit?: (e: FormEvent) => void
  busy?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useLatest(onClose)
  const busyRef = useLatest(busy)

  useEffect(() => {
    const d = ref.current
    if (!d) return
    const opener = document.activeElement as HTMLElement | null
    if (!d.open) d.showModal()
    // showModal() focuses the first focusable element (the close button); prefer an explicit target.
    d.querySelector<HTMLElement>('[data-autofocus]')?.focus()
    const onCancel = (e: Event) => {
      e.preventDefault()
      if (!busyRef.current) closeRef.current()
    }
    d.addEventListener('cancel', onCancel)
    return () => {
      d.removeEventListener('cancel', onCancel)
      if (d.open) d.close()
      opener?.focus?.()
    }
  }, [closeRef, busyRef])

  const inner = (
    <>
      <div className="modal-head">
        <h2 id="modal-title">{title}</h2>
        <button type="button" className="btn ghost icon" onClick={onClose} disabled={busy} aria-label="Close dialog">
          <Icon name="close" />
        </button>
      </div>
      <div className="modal-body">{children}</div>
      {footer && <div className="modal-foot">{footer}</div>}
    </>
  )

  return (
    <dialog ref={ref} className={`modal${wide ? ' wide' : ''}`} aria-labelledby="modal-title">
      {onSubmit ? (
        <form
          className="modal-inner"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            onSubmit(e)
          }}
        >
          {inner}
        </form>
      ) : (
        <div className="modal-inner">{inner}</div>
      )}
    </dialog>
  )
}
