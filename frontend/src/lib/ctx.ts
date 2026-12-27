// React contexts and their hooks (kept apart from provider components for fast refresh).
import { createContext, useCallback, useContext, type ReactNode } from 'react'
import type { ApiError } from '../api/client'
import type { Dashboard, Mode } from '../api/types'

export interface RouterCtx {
  path: string
  search: URLSearchParams
  navigate: (to: string, opts?: { replace?: boolean }) => void
}
export const RouterContext = createContext<RouterCtx | null>(null)

export function useRouter(): RouterCtx {
  const c = useContext(RouterContext)
  if (!c) throw new Error('useRouter outside RouterProvider')
  return c
}

/** Read/write one URL query parameter (keeps filters bookmarkable). */
export function useSearchParam(name: string): [string | null, (v: string | null) => void] {
  const { search, path, navigate } = useRouter()
  const set = useCallback(
    (v: string | null) => {
      const p = new URLSearchParams(window.location.search)
      if (v === null || v === '') p.delete(name)
      else p.set(name, v)
      const qs = p.toString()
      navigate(`${path}${qs ? `?${qs}` : ''}`, { replace: true })
    },
    [name, path, navigate],
  )
  return [search.get(name), set]
}

export type AuthStatus = 'loading' | 'setup' | 'login' | 'in' | 'error'
export interface AppCtx {
  status: AuthStatus
  username: string | null
  authError: ApiError | null
  recheck: () => void
  signedIn: (username: string, csrf: string) => void
  logout: () => Promise<void>
  mode: Mode | null
  dashboard: Dashboard | null
  refreshDashboard: () => void
}
export const AppContext = createContext<AppCtx | null>(null)

export function useApp(): AppCtx {
  const c = useContext(AppContext)
  if (!c) throw new Error('useApp outside AppProvider')
  return c
}

export interface ConfirmOptions {
  title: string
  body: ReactNode
  confirmLabel?: string
  danger?: boolean
  /** When set, the user must tick this checkbox before confirming. */
  acknowledge?: string
}
export type ToastTone = 'ok' | 'danger' | 'info' | 'warn'
export interface FeedbackCtx {
  confirm: (o: ConfirmOptions) => Promise<boolean>
  toast: (text: string, tone?: ToastTone) => void
}
export const FeedbackContext = createContext<FeedbackCtx | null>(null)

export function useFeedback(): FeedbackCtx {
  const c = useContext(FeedbackContext)
  if (!c) throw new Error('useFeedback outside FeedbackProvider')
  return c
}
