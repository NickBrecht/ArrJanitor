import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../api/client'

export interface Query<T> {
  data: T | undefined
  error: ApiError | null
  loading: boolean
  reload: () => void
}

interface State<T> {
  data: T | undefined
  error: ApiError | null
  key: string | null
}

/** Fetch on mount and whenever `deps` change; optional polling. Keeps stale data while reloading. */
export function useApi<T>(fn: () => Promise<T>, deps: unknown[], opts: { pollMs?: number; enabled?: boolean } = {}): Query<T> {
  const [state, setState] = useState<State<T>>({ data: undefined, error: null, key: null })
  const [tick, setTick] = useState(0)
  const fnRef = useRef(fn)
  useLayoutEffect(() => {
    fnRef.current = fn
  })
  const enabled = opts.enabled ?? true
  const key = JSON.stringify([deps, tick])

  useEffect(() => {
    if (!enabled) return
    let alive = true
    fnRef.current().then(
      (d) => alive && setState({ data: d, error: null, key }),
      (e: unknown) => alive && setState((s) => ({ data: s.data, error: e instanceof ApiError ? e : new ApiError(0, 'internal_error', String(e)), key })),
    )
    return () => {
      alive = false
    }
  }, [key, enabled])

  useEffect(() => {
    if (!opts.pollMs || !enabled) return
    const id = window.setInterval(() => setTick((t) => t + 1), opts.pollMs)
    return () => window.clearInterval(id)
  }, [opts.pollMs, enabled])

  const reload = useCallback(() => setTick((t) => t + 1), [])
  return { data: state.data, error: state.error, loading: enabled && state.key !== key, reload }
}

/** Keep a ref pointing at the latest value without touching it during render. */
export function useLatest<T>(value: T) {
  const ref = useRef(value)
  useLayoutEffect(() => {
    ref.current = value
  })
  return ref
}
