import { useEffect, useRef, type ReactNode } from 'react'
import { Icon } from './Icon'

/** Native disclosure as a small menu: closes on Escape, on a click outside and after a choice. */
export function MoreMenu({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const close = (e: Event) => {
      const d = ref.current
      if (!d?.open) return
      if (e instanceof KeyboardEvent ? e.key === 'Escape' : !d.contains(e.target as Node)) d.open = false
    }
    document.addEventListener('click', close)
    document.addEventListener('keydown', close)
    return () => {
      document.removeEventListener('click', close)
      document.removeEventListener('keydown', close)
    }
  }, [])
  return (
    <details className="more-menu" ref={ref}>
      <summary className="btn sm">
        More <Icon name="chevronDown" size={14} />
      </summary>
      <div className="more-panel" onClick={(e) => (e.target as Element).closest('button') && ref.current && (ref.current.open = false)}>
        {children}
      </div>
    </details>
  )
}
